"""Outputs that aren't Mycodo's own: in a process of their own, which can end at any moment."""

import asyncio
import contextlib
import json
import logging
import os
import random
import shutil
import signal
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mycodo import boards
from mycodo.daemon import apart, outputs
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.outputs import UNKNOWN, NotKnown, Refused
from mycodo.daemon.runner import ERROR, RUNNING
from mycodo.hardware.gpio import Pins
from mycodo.module import About, ModuleError
from mycodo.services import DeviceService

from ..hardware.test_gpio import PlayedChips
from ..helpers import eventually
from .test_apart import Service, is_there
from .test_daemon import FAR_AHEAD, LONG_AGO
from .test_outputs import never_together

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform == "win32", reason="A process copies itself on Linux only"),
]

# Writes each call to a file, and does what another file says when it's called
VALVES = """
import asyncio, os, time
from pathlib import Path
from mycodo.module import ModuleError, Output

MODULE = {
    "kind": "output", "id": "apart_valves", "name": "Valves",
    "channels": [
        {"channel": 0, "type": "on_off", "name": "Inlet"},
        {"channel": 1, "type": "on_off", "name": "Drain"},
        {"channel": 2, "type": "pwm", "name": "Dimmer"},
        {"channel": 3, "type": "amount", "name": "Pump"},
    ],
    "options": [
        {"id": "folder", "type": "text", "label": "Folder"},
        {"id": "pin", "type": "gpio_pin", "label": "Pin"},
        {"id": "second_pin", "type": "gpio_pin", "label": "Second pin"},
        {"id": "note", "type": "text", "label": "Note"},
    ],
    "commands": [{"id": "pid", "label": "Pid"}],
}

class Valves(Output):
    def _does(self, called, channel=None, state=None, amount=None):
        folder = Path(self.options.folder)
        with open(folder / "calls", "a") as calls:
            calls.write(" ".join(str(one) for one in (called, channel, state, amount) if one is not None) + "\\n")
        found = {}
        exec((folder / "does").read_text(), globals() | locals(), found)
        return found.get("said")
    def setup(self):
        if self.options.pin:
            self.relay = self.bus.output_pin()
        self._does("setup")
    def set(self, channel, state=None, amount=None, duration=None):
        self._does("set", channel, state, amount)
        if self.options.pin and channel == 0:
            self.relay.set(state == "on")
    def get(self, channel): return self._does("get", channel)
    def teardown(self): self._does("teardown")
    def pid(self): return os.getpid()
"""

# The same with a pump whose amount can be a level, as an option says
LEVELS = (
    VALVES.replace('"apart_valves"', '"apart_levels"')
    .replace('"name": "Pump"}', '"name": "Voltage", "level": "again"}')
    .replace('"options": [', '"options": [{"id": "again", "type": "boolean", "label": "Again", "default": False},')
)

PLUGS = """
import asyncio, os
from mycodo.module import Output

MODULE = {
    "kind": "output", "id": "apart_plugs", "name": "Plugs",
    "channels": [{"channel": 0, "type": "on_off", "name": "Heater"}, {"channel": 1, "type": "on_off", "name": "Fan"}],
}

class Plugs(Output):
    async def set(self, channel, state=None, amount=None, duration=None):
        if state == "on":
            await asyncio.sleep(0.5 if channel else 0.1)
            if channel:
                os._exit(3)
"""


class Hardware:
    """What the module was asked, and what it does when it's asked again."""

    def __init__(self, folder):
        self.folder = folder
        folder.mkdir()
        self.does("")

    def does(self, code):
        beside = self.folder / "beside"
        beside.write_text(code)
        beside.replace(self.folder / "does")

    def ends_once(self, when):
        """Its process ends the next time this is so, and only then."""
        done = self.folder / "ended"
        self.does(f"done = Path({str(done)!r})\nif {when} and not done.exists(): done.touch(); os._exit(3)")

    def calls(self, what="set "):
        try:
            lines = (self.folder / "calls").read_text().splitlines()
        except FileNotFoundError:
            return []
        return [line.removeprefix("set ") for line in lines if line.startswith(what)]

    def forget(self):
        (self.folder / "calls").unlink(missing_ok=True)


@pytest.fixture
def service():
    folder = Path(tempfile.mkdtemp(prefix="mycodo-"))
    service = Service(folder)
    yield service
    service.close()
    shutil.rmtree(folder)


@pytest.fixture
def hardware(tmp_path):
    return Hardware(tmp_path / "hardware")


@pytest.fixture
def chips():
    return PlayedChips()


@pytest.fixture
def a_daemon(database, registry, store, tmp_path, service, write_module, chips):
    for name, text in (("apart_valves", VALVES), ("apart_levels", LEVELS), ("apart_plugs", PLUGS)):
        registry.add_file(write_module(text, f"{name}.py"))
    assert registry.problems == {}

    def a_daemon():
        pins = Pins(boards.boards()["raspberry_pi_cm4"], chips, sys=tmp_path / "sys", root=tmp_path)
        daemon = Daemon(
            database,
            registry,
            store,
            write_interval=0.02,
            stop_timeout=1,
            pins=pins,
            modules_socket=service.path,
            running_file=tmp_path / "running",
        )
        daemon.devices = DeviceService(database, registry)
        return daemon

    return a_daemon


@pytest.fixture
async def daemon(a_daemon):
    daemon = a_daemon()
    await daemon.start()
    yield daemon
    if not daemon._stopped:
        await daemon.stop()


@pytest.fixture
def add(daemon, hardware):
    async def add(settings=None, module="apart_valves", name="Tank", waits=True, **options):
        if module != "apart_plugs":
            options["folder"] = str(hardware.folder)
        device = daemon.devices.add("output", module, name=name, options=options)
        for number, changes in (settings or {}).items():
            daemon.devices.update_channel(device.channels[number].id, settings=changes)
        daemon.devices.update(device.id, enabled=True)
        await daemon.reload(device.id)
        if waits:
            await eventually(lambda: daemon.status_of(device.id).state == RUNNING)
        return daemon.devices.get(device.id)

    return add


async def end(daemon, device):
    """End its process, as a crash does. Returns once the daemon knows."""
    runner = daemon._runners[device.id]
    os.kill(int(await daemon.command(device.id, "pid", {})), signal.SIGKILL)
    await eventually(lambda: runner._gone.is_set() or runner.starts > 1)


def state(daemon, device, number=0):
    return daemon._runners[device.id].channels[number]


async def test_its_channels_are_switched_in_its_process(daemon, add, hardware, store):
    tank = await add({0: {"shutdown": "off"}, 1: {"default": "on", "shutdown": "keep"}, 2: {"shutdown": 10}})
    assert hardware.calls() == ["0 off", "2 off 0.0", "3 off", "1 on"]
    pid = int(await daemon.command(tank.id, "pid", {}))
    assert pid != os.getpid() and is_there(pid)
    inlet = tank.channels[0].id
    await daemon.switch(inlet, "on", duration=0.2, by="kyle")
    assert state(daemon, tank).state == "on"
    await eventually(lambda: state(daemon, tank).state == "off")
    hardware.does("raise ModuleError('No water')")
    with pytest.raises(Exception, match="No water"):
        await daemon.switch(tank.channels[2].id, amount=30)
    assert is_there(pid)
    hardware.does("said = 1 if channel == 1 else 'off'")
    hardware.forget()
    await daemon.stop()
    assert hardware.calls() == ["0 off", "3 off", "2 on 10.0"] and hardware.calls("teardown") == ["teardown"]
    assert not is_there(pid)
    kept = await store.range(tank.measurements[1].id, LONG_AGO, FAR_AHEAD)
    assert [point.value for point in kept] == [1.0]


@pytest.mark.parametrize("said", ["float('nan')", "[1]", "{'on': 1}"])
async def test_an_answer_that_makes_no_sense_is_not_what_it_is_at(daemon, add, hardware, said, caplog):
    tank = await add()
    hardware.does(f"said = {said}")
    assert (await daemon.switch(tank.channels[0].id, "on")).reported is None
    assert "couldn't be asked what it's at" in caplog.text and daemon.status_of(tank.id).state == RUNNING


async def test_after_its_process_ended_each_channel_is_set_to_what_it_was_at(daemon, add, hardware, store):
    tank = await add({1: {"default": "on"}, 2: {"default": 40}})
    inlet, drain, dimmer, pump = (channel.id for channel in tank.channels)
    await daemon.switch(inlet, "on", duration=30, by="kyle")
    await daemon.hold(drain, "on", by="kyle")
    await daemon.switch(pump, amount=5)
    before = {number: state(daemon, tank, number).as_dict() for number in range(3)}
    hardware.forget()
    seen = []
    runner = daemon._runners[tank.id]
    listening, runner._on_channel = runner._on_channel, lambda channel: (seen.append(channel.state), listening(channel))
    await end(daemon, tank)
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING and runner.starts == 2)
    # All of them weren't known for a moment, and then as before: the same time on, the same hold
    assert seen[:4] == ["unknown"] * 4
    after = {number: state(daemon, tank, number).as_dict() for number in range(3)}
    left = [abs(time.mktime(time.strptime(one[0]["until"][:19], "%Y-%m-%dT%H:%M:%S"))) for one in (before, after)]
    assert abs(left[0] - left[1]) <= 1
    for one in (before, after):
        del one[0]["until"]
    different = {
        name: (before[one][name], after[one][name])
        for one in after
        for name in after[one]
        if before[one][name] != after[one][name]
    }
    assert different == {}
    # An amount was given once
    await asyncio.sleep(0.2)
    assert sorted(hardware.calls()) == ["0 on", "1 on", "2 on 40.0"]
    assert state(daemon, tank, 3).state == "unknown" and "ended" in state(daemon, tank, 3).problem
    recorded = [point.value for point in await store.range(tank.measurements[1].id, LONG_AGO, FAR_AHEAD)]
    await eventually(lambda: daemon.writer.pending == 0)
    recorded = [point.value for point in await store.range(tank.measurements[1].id, LONG_AGO, FAR_AHEAD)]
    assert recorded == [1.0, UNKNOWN, 1.0]


async def test_a_pump_that_should_be_off_after_its_process_ended_is_switched_off(daemon, add, hardware, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 60)
    tank = await add({3: {"max_on": 0.8, "after_max_on": "stay_off"}})
    pump = tank.channels[3].id

    async def goes_off():
        await eventually(lambda: state(daemon, tank, 3).state == "off" and not state(daemon, tank, 3).overdue)
        assert hardware.calls()[-1] == "3 off"
        # It's given only when it's asked for
        assert "3 on 5" not in hardware.calls()
        await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
        # Its next end counts as the first, and it can go on at once
        daemon._runners[tank.id]._calls._ends = daemon._runners[tank.id]._ons_at = 0

    async def given_and_gone():
        await daemon.hold(pump, None)
        hardware.does("")
        await daemon.switch(pump, amount=5)
        hardware.does("if called == 'setup': os._exit(3)")
        await end(daemon, tank)
        await eventually(lambda: "2 times in a row" in daemon.status_of(tank.id).message)
        hardware.does("")
        hardware.forget()

    # Switched off by hand, held off, and its longest time on over, all while there's no process
    await given_and_gone()
    with pytest.raises(NotKnown):
        await daemon.switch(pump, "off", by="kyle")
    await goes_off()
    await given_and_gone()
    with pytest.raises(NotKnown):
        await daemon.hold(pump, "off", by="kyle")
    await goes_off()
    assert state(daemon, tank, 3).hold == "off"
    await given_and_gone()
    await goes_off()
    # And its process ends in the switch off itself
    await daemon.switch(pump, amount=5)
    hardware.forget()
    hardware.ends_once("called == 'set' and channel == 3")
    with pytest.raises(NotKnown):
        await daemon.switch(pump, "off", by="kyle")
    await goes_off()


@pytest.mark.parametrize("how", ["switch", "hold"])
@pytest.mark.parametrize("ends_in_it", [False, True])
async def test_one_left_as_it_is_is_switched_off_by_the_next_process(
    daemon, add, hardware, monkeypatch, how, ends_in_it
):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 60)
    tank = await add({0: {"default": "keep", "shutdown": "keep"}})
    channel = tank.channels[0].id
    assert state(daemon, tank).state == "unknown" and "0 off" not in hardware.calls()

    async def off():
        with pytest.raises(NotKnown):
            await (daemon.switch(channel, "off", by="kyle") if how == "switch" else daemon.hold(channel, "off", "kyle"))

    if ends_in_it:
        hardware.ends_once("called == 'set' and channel == 0")
        await off()
    else:
        hardware.does("if called == 'setup': os._exit(3)")
        await end(daemon, tank)
        await eventually(lambda: "2 times in a row" in daemon.status_of(tank.id).message)
        # It's on until it's switched off, and says so as soon as it's asked. Said before the off, which starts the
        # next process at once
        hardware.forget()
        hardware.does("said = 'set 0 off' not in (folder / 'calls').read_text() if called == 'get' else None")
        await off()
    held = "off" if how == "hold" else None
    await eventually(lambda: (state(daemon, tank).state, state(daemon, tank).hold) == ("off", held))
    await eventually(lambda: not state(daemon, tank).overdue)
    assert "0 off" in hardware.calls()


@pytest.mark.parametrize("fails", ["os._exit(3)", "raise OSError('No answer')"])
@pytest.mark.parametrize("then", ["stop", "deactivate"])
async def test_what_was_on_is_not_forgotten_when_it_cannot_be_set_up_with_other_settings(
    daemon, a_daemon, add, hardware, tmp_path, fails, then
):
    tank = await add()
    await daemon.switch(tank.channels[0].id, "on", by="kyle")
    hardware.does(f"if called == 'setup': {fails}")
    daemon.devices.update(tank.id, options={"folder": str(hardware.folder), "note": "another"})
    await daemon.reload(tank.id)
    await eventually(lambda: daemon.status_of(tank.id).next_try_at is not None)
    if then == "deactivate":
        daemon.devices.update(tank.id, enabled=False)
        hardware.forget()
        await daemon.reload(tank.id)
        # It was tried once more
        assert hardware.calls("setup")
        # Nor is it known what it's at from then
        await daemon.writer.flush()
        inlet = next(one for one in tank.measurements if one.channel == 0 and one.kind == "boolean")
        values = [point.value for point in await daemon.store.range(inlet.id, LONG_AGO, FAR_AHEAD)]
        assert values[-2:] == [1.0, -1.0]
    await daemon.stop()
    assert (tmp_path / ("running" if then == "stop" else "unset-outputs")).exists() and not hardware.calls("0 off")
    hardware.does("")
    hardware.forget()
    assert await a_daemon().stop_outputs() is True
    assert "0 off" in hardware.calls()
    assert not (tmp_path / "running").exists() and not (tmp_path / "unset-outputs").exists()


@pytest.fixture
def old(daemon, add, hardware):
    async def old(**options):
        """An Output with a channel that's on, and couldn't be switched off when it was deactivated."""
        device = await add(name="Old", note="old", **options)
        await daemon.switch(device.channels[0].id, "on", by="kyle")
        hardware.does("if called == 'set' and self.options.note == 'old': raise OSError('No answer')")
        daemon.devices.update(device.id, enabled=False)
        await daemon.reload(device.id)
        hardware.does("")
        return device

    return old


@pytest.fixture
def noted(tmp_path):
    def noted():
        """The Outputs that are still to be set to what they stop as."""
        file = tmp_path / "unset-outputs"
        return list(json.loads(file.read_text())) if file.exists() else []

    return noted


@pytest.mark.parametrize("ended_badly", [True, False])
@pytest.mark.parametrize("second", [None, "GPIO5"])
async def test_a_pin_that_is_another_outputs_by_now_is_left_alone(
    daemon, a_daemon, add, old, noted, hardware, chips, tmp_path, caplog, second, ended_badly
):
    before = await old(pin="GPIO17", second_pin=second)
    await add({0: {"default": "on", "shutdown": "on"}}, name="New", pin="gpio17")
    await daemon.stop()
    # It isn't the daemon that didn't stop as it should
    assert noted() == [before.id] and not (tmp_path / "running").exists()
    if ended_badly:
        (tmp_path / "running").touch()
    hardware.forget()
    # It has another pin nobody else has: that one can still be on, and is said
    assert await a_daemon().stop_outputs() is (second is None)
    assert hardware.calls() == ["1 off", "2 off 0.0", "3 off", "0 on"] * ended_badly and chips.requests[-1][3].on
    assert noted() == ([before.id] if second else []) and not (tmp_path / "running").exists()
    assert ("Old couldn't be set to what it stops as: GPIO17 is used by New" in caplog.text) == (second is not None)


async def test_a_pin_that_is_an_inputs_by_now_is_left_alone(
    daemon, a_daemon, old, noted, registry, hardware, write_module
):
    sensor = """
from mycodo.module import Input
MODULE = {
    "kind": "input", "id": "a_switch", "name": "Switch",
    "measurements": [{"channel": 0, "kind": "boolean", "unit": "bool"}],
    "options": [{"id": "pin", "type": "gpio_pin", "label": "Pin"}],
}
class Switch(Input):
    def measure(self): return {0: 1}
"""
    registry.add_file(write_module(sensor, "a_switch.py"))
    assert registry.problems == {}
    await old(pin="GPIO17")
    switch = daemon.devices.add("input", "a_switch", name="Door", options={"pin": "GPIO17"})
    daemon.devices.update(switch.id, enabled=True)
    await daemon.stop()
    hardware.forget()
    assert await a_daemon().stop_outputs() is True
    assert hardware.calls("") == [] and noted() == []


@pytest.mark.parametrize("ended_badly", [True, False])
async def test_what_may_be_another_outputs_by_now_is_that_ones_in_the_end(
    daemon, a_daemon, add, old, noted, hardware, tmp_path, ended_badly
):
    await old()
    await add({0: {"default": "on", "shutdown": "on"}}, name="New", note="new")
    await daemon.stop()
    if ended_badly:
        (tmp_path / "running").touch()
    hardware.forget()
    hardware.does("if called == 'setup' and self.options.note == 'old': time.sleep(0.5)")
    assert await a_daemon().stop_outputs() is True
    assert [call for call in hardware.calls() if call.startswith("0")] == ["0 off", "0 on"] and noted() == []


async def test_one_that_was_set_later_is_not_noted_any_more(daemon, old, noted, tmp_path):
    before = await old()
    assert noted() == [before.id]
    for enabled in (True, False):
        daemon.devices.update(before.id, enabled=enabled)
        await daemon.reload(before.id)
    assert noted() == []
    await daemon.stop()
    assert not (tmp_path / "running").exists() and not (tmp_path / "unset-outputs").exists()


@pytest.mark.parametrize("then", ["deactivate", "stop"])
async def test_one_that_was_not_set_later_either_is_still_noted(daemon, a_daemon, old, noted, hardware, tmp_path, then):
    before = await old()
    hardware.does("if called == 'setup': raise OSError('No answer')")
    daemon.devices.update(before.id, enabled=True)
    await daemon.reload(before.id)
    await eventually(lambda: daemon.status_of(before.id).next_try_at is not None)
    if then == "deactivate":
        daemon.devices.update(before.id, enabled=False)
        await daemon.reload(before.id)
        assert noted() == [before.id]
    await daemon.stop()
    # It's active when Mycodo stops: then it's one of those that weren't set as the daemon stopped
    assert noted() == [before.id] and (tmp_path / "running").exists() == (then == "stop")
    hardware.does("")
    hardware.forget()
    assert await a_daemon().stop_outputs() is True
    assert "0 off" in hardware.calls() and noted() == [] and not (tmp_path / "running").exists()


async def test_the_next_daemon_still_knows_what_is_noted(daemon, a_daemon, old, noted, hardware, tmp_path):
    before = await old()
    hardware.does("if called == 'set': raise OSError('No answer')")
    await daemon.stop()
    assert await a_daemon().stop_outputs() is False and noted() == [before.id]
    # That one stops as it should
    again = a_daemon()
    await again.start()
    assert again._unset_outputs == {before.id: frozenset()}
    await again.stop()
    assert noted() == [before.id] and not (tmp_path / "running").exists()
    hardware.does("")
    hardware.forget()
    assert await a_daemon().stop_outputs() is True
    assert "0 off" in hardware.calls() and noted() == []


async def test_one_that_was_deleted_is_not_noted_any_more(daemon, old, noted):
    before = await old()
    daemon.devices.delete(before.id)
    await daemon.reload(before.id)
    assert noted() == []


@pytest.mark.parametrize("when", ["active", "deactivated", "no daemon", "no daemon, badly", "deleted"])
@pytest.mark.parametrize("second", [None, "GPIO5"])
async def test_a_pin_it_had_that_may_still_be_on_is_said(
    daemon, a_daemon, add, old, noted, hardware, tmp_path, caplog, when, second
):
    said = "GPIO17 may still be on"
    if when == "active":
        before = await add(name="Old", note="old", pin="GPIO17", second_pin=second)
        await daemon.switch(before.channels[0].id, "on", by="kyle")
        hardware.does("if called == 'set' and channel == 0 and state == 'off': raise OSError('No answer')")
    else:
        before = await old(pin="GPIO17", second_pin=second)
        assert noted() == [before.id] and said not in caplog.text
    if when.startswith("no daemon"):
        await daemon.stop()
    if when == "deleted":
        daemon.devices.delete(before.id)
        said = f"GPIO17 and {second} may still be on" if second else said
    else:
        daemon.devices.update(before.id, options=before.options | {"pin": "GPIO27"})
    if when == "no daemon, badly":
        (tmp_path / "running").touch()
        assert await a_daemon().stop_outputs() is True
    elif when == "no daemon":
        daemon = a_daemon()
        await daemon.start()
    else:
        await daemon.reload(before.id)
    assert caplog.text.count(said) == 1
    # A pin it still has is set later
    assert noted() == ([before.id] if second and when not in ("deleted", "no daemon, badly") else [])
    await daemon.reload(before.id) if when != "no daemon, badly" else None
    assert caplog.text.count("may still be on") == 1
    await daemon.stop() if not daemon._stopped else None


async def test_a_pin_it_had_that_is_anothers_by_now_isnt_said(daemon, add, old, noted, caplog):
    before = await old(pin="GPIO17")
    await add(name="New", pin="GPIO17")
    daemon.devices.update(before.id, options=before.options | {"pin": "GPIO27"})
    await daemon.reload(before.id)
    assert noted() == [] and "may still be on" not in caplog.text


async def test_outputs_deactivated_side_by_side_are_all_noted(daemon, add, noted, hardware):
    tanks = [await add(name=f"Tank {number}") for number in range(5)]
    for tank in tanks:
        await daemon.switch(tank.channels[0].id, "on", by="kyle")
        daemon.devices.update(tank.id, enabled=False)
    hardware.does("if called == 'set': raise OSError('No answer')")
    await asyncio.gather(*(daemon.reload(tank.id) for tank in tanks))
    assert sorted(noted()) == sorted(tank.id for tank in tanks)
    hardware.does("")
    for enabled in (True, False):
        for tank in tanks:
            daemon.devices.update(tank.id, enabled=enabled)
        await asyncio.gather(*(daemon.reload(tank.id) for tank in tanks))
    assert noted() == []


@pytest.mark.parametrize("then", ["deactivate", "stop"])
@pytest.mark.parametrize("before", ["noted", "on"])
async def test_one_that_is_stopped_while_its_being_set_up_is_switched_off(
    daemon, add, old, noted, hardware, tmp_path, before, then
):
    if before == "noted":
        tank = await old(pin="GPIO17")
    else:
        tank = await add(pin="GPIO17")
        await daemon.switch(tank.channels[0].id, "on", by="kyle")
    hardware.does("if called == 'setup': time.sleep(0.4)")
    hardware.forget()
    daemon.devices.update(tank.id, enabled=True, options=tank.options | {"note": "another"})
    await daemon.reload(tank.id)
    await eventually(lambda: hardware.calls("setup"))
    if then == "deactivate":
        daemon.devices.update(tank.id, enabled=False)
        await daemon.reload(tank.id)
    else:
        await daemon.stop()
    assert "0 off" in hardware.calls() and len(hardware.calls("setup")) == 1 and hardware.calls("teardown")
    assert noted() == [] and (tmp_path / "running").exists() == (then == "deactivate")


async def test_one_that_can_be_set_up_again_as_it_stops_is_switched_off_then(daemon, add, hardware, tmp_path):
    tank = await add()
    await daemon.switch(tank.channels[0].id, "on", by="kyle")
    hardware.does("if called == 'setup': raise OSError('No answer')")
    daemon.devices.update(tank.id, options={"folder": str(hardware.folder), "note": "another"})
    await daemon.reload(tank.id)
    await eventually(lambda: daemon.status_of(tank.id).next_try_at is not None)
    hardware.does("")
    hardware.forget()
    await daemon.stop()
    assert "0 off" in hardware.calls() and not (tmp_path / "running").exists()


async def test_the_first_switch_on_that_ended_its_process_can_have_been_done(daemon, add, hardware, tmp_path):
    hardware.does("if called == 'set' and state == 'on': os._exit(3)")
    others = {number: {"shutdown": "keep"} for number in (1, 2, 3)}
    tank = await add({0: {"default": "on"}, **others}, waits=False)
    await eventually(lambda: "times in a row" in daemon.status_of(tank.id).message)
    hardware.forget()
    await daemon.stop()
    assert "0 off" in hardware.calls() and not (tmp_path / "running").exists()


@pytest.mark.parametrize("level", [False, True])
async def test_a_dose_is_given_once_and_a_level_is_set_again(daemon, add, hardware, level):
    tank = await add({3: {"max_on": 60, "after_max_on": "stay_off"}}, module="apart_levels", again=level)
    pump = tank.channels[3].id
    assert daemon.sharing.about(pump) == About("amount", level=level)
    await daemon.switch(pump, amount=5, duration=30, by="kyle")
    until, on_at = state(daemon, tank, 3).until, state(daemon, tank, 3).on_at
    options = {"folder": str(hardware.folder), "again": level}

    def as_before(known=True):
        channel = state(daemon, tank, 3)
        assert (channel.state, channel.amount, channel.by) == ("on" if known else "unknown", 5.0, "kyle")
        assert abs((channel.until - until).total_seconds()) < 1 and channel.on_at == on_at and channel.timer is not None

    async def again(what):
        hardware.forget()
        await what
        await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
        await asyncio.sleep(0.1)
        assert [call for call in hardware.calls() if call.startswith("3")] == ["3 on 5"] * level

    async def reload(note):
        daemon.devices.update(tank.id, options=options | {"note": note})
        await daemon.reload(tank.id)

    # Started again with other settings, after its process ended, and both
    await again(reload("one"))
    as_before()
    await again(end(daemon, tank))
    as_before(known=level)
    await again(reload("two"))
    as_before(known=level)
    # A shorter longest time on counts from when it was given
    daemon.devices.update_channel(pump, settings={"max_on": 1})
    hardware.forget()
    await reload("three")
    await eventually(lambda: state(daemon, tank, 3).state == "off" and not state(daemon, tank, 3).overdue)
    # Over already when starting took that long: then it isn't set again before
    calls = [call for call in hardware.calls() if call.startswith("3")]
    assert calls[-1] == "3 off" and calls[:-1] in ([], ["3 on 5"] * level)
    assert state(daemon, tank, 3).by == "its longest time on"


@pytest.mark.parametrize(("called", "then"), [("get", "unknown"), ("set", "off")])
async def test_a_dose_it_starts_with_is_given_once_however_often_it_tries_to_start(daemon, add, hardware, called, then):
    # Its process ends right after the dose was given, or as it was
    hardware.does(f"if called == {called!r} and channel == 3 and state != 'off': os._exit(3)")
    tank = await add({3: {"default": "on", "max_on": 60, "after_max_on": "stay_off"}})
    assert daemon._runners[tank.id].starts == 2 and hardware.calls("set 3 on") == ["3 on"]
    # When it isn't known whether it was given, it's ended
    assert state(daemon, tank, 3).state == then
    # And one that may be on still ends after its longest time on
    assert (state(daemon, tank, 3).until is not None) == (then == "unknown")


@pytest.fixture
def change(daemon, hardware):
    async def change(device, note, fails=True):
        """Another setting, with which it can't be set up, or can again."""
        if fails:
            hardware.does("if called == 'setup': raise OSError('No answer')")
        else:
            hardware.does("")
        daemon.devices.update(device.id, options=daemon.devices.get(device.id).options | {"note": note})
        await daemon.reload(device.id)
        if fails:
            await eventually(lambda: daemon.status_of(device.id).next_try_at is not None)
        else:
            await eventually(lambda: daemon.status_of(device.id).state == RUNNING)

    return change


@pytest.mark.parametrize("over", [False, True])
async def test_a_dose_isnt_given_again_however_long_it_couldnt_be_set_up(
    daemon, add, hardware, change, monkeypatch, over
):
    monkeypatch.setattr(outputs, "RESUME_WITHIN", 0.2)
    tank = await add({1: {"default": "on"}, 3: {"default": "on", "max_on": 60, "after_max_on": "stay_off"}})
    daemon.devices.update_channel(tank.channels[1].id, settings={"default": "off"})
    until = state(daemon, tank, 3).until
    if over:
        await daemon.switch(tank.channels[3].id, "off", by="kyle")
    await change(tank, "wrong")
    await asyncio.sleep(0.4)
    hardware.forget()
    await change(tank, "right", fails=False)
    # What isn't a dose starts as it's set to
    assert hardware.calls("set 3") == ["3 off"] * over and "1 off" in hardware.calls()
    if over:
        assert state(daemon, tank, 3).state == "off"
        return
    assert state(daemon, tank, 3).state == "on" and abs((state(daemon, tank, 3).until - until).total_seconds()) < 1


@pytest.mark.parametrize(("known", "longest"), [(True, 60), (False, 60), (True, 0.5)])
async def test_a_dose_isnt_given_again_after_a_start_that_never_worked(daemon, add, hardware, change, known, longest):
    # Its process ends once the dose was given, or as it was, and it can't be set up after that
    given = hardware.folder / "given"
    hardware.does(
        f"given = Path({str(given)!r})\n"
        "if called == 'setup' and given.exists(): raise OSError('No answer')\n"
        f"if called == {'get' if known else 'set'!r} and channel == 3 and (state == 'on' or {known}): "
        "given.touch(); os._exit(3)"
    )
    began = datetime.now(UTC)
    tank = await add({3: {"default": "on", "max_on": longest, "after_max_on": "stay_off"}}, waits=False)
    await eventually(lambda: given.exists() and "No answer" in daemon.status_of(tank.id).message)
    # Another setting, twice: a runner that never started hands it on too
    await change(tank, "one")
    await change(tank, "two")
    await asyncio.sleep(0.5)
    await change(tank, "right", fails=False)
    channel = state(daemon, tank, 3)
    assert hardware.calls("set 3 on") == ["3 on"]
    if known and longest == 60:
        assert channel.state != "off" and 55 < (channel.until - began).total_seconds() < 62
        assert hardware.calls("set 3 off") == []
    else:
        assert channel.state == "off" and hardware.calls("set 3 off")
        assert channel.by == ("its longest time on" if known else "startup")


async def test_a_dose_that_wasnt_asked_for_yet_when_the_process_ended_is_given_by_the_next(daemon, add, hardware):
    hardware.ends_once("called == 'get' and channel == 1")
    tank = await add({1: {"default": "on"}, 3: {"default": "on"}})
    assert hardware.calls("set 3") == ["3 on"] and state(daemon, tank, 3).state == "on"


async def test_a_pump_switched_off_while_it_cannot_be_set_up_is_off_then(daemon, add, hardware, change):
    tank = await add()
    pump = tank.channels[3].id
    await daemon.switch(pump, amount=5, by="kyle")
    await change(tank, "wrong")
    with pytest.raises(NotKnown, match="is as soon as its module runs again"):
        await daemon.switch(pump, "off", by="kyle")
    # Also when more tries fail, and with other settings
    await change(tank, "wrong too")
    hardware.forget()
    await change(tank, "right", fails=False)
    assert hardware.calls("set 3")[0] == "3 off" and "3 on 5" not in hardware.calls()
    assert (state(daemon, tank, 3).state, state(daemon, tank, 3).by) == ("off", "kyle")


@pytest.mark.parametrize("again", [False, True])
@pytest.mark.parametrize("module", ["apart_valves", "apart_levels"])
async def test_a_pump_switched_off_before_its_output_ever_started_stays_off(
    daemon, add, hardware, change, monkeypatch, module, again
):
    monkeypatch.setattr(outputs, "RESUME_WITHIN", 0.1)
    hardware.does("if called == 'setup': raise OSError('No answer')")
    levels = {"again": True} if module == "apart_levels" else {}
    tank = await add({1: {"default": "on"}, 3: {"default": "on"}}, module=module, waits=False, **levels)
    await eventually(lambda: daemon.status_of(tank.id).next_try_at is not None)
    with pytest.raises(NotKnown, match="is as soon as its module runs again"):
        await daemon.switch(tank.channels[3].id, "off", by="kyle")
    if again:
        await change(tank, "wrong too")
    await asyncio.sleep(0.3)
    await change(tank, "right", fails=False)
    # The others start as they're set to
    assert hardware.calls("set 3") == ["3 off"] and "1 on" in hardware.calls()
    assert (state(daemon, tank, 3).state, state(daemon, tank, 3).by) == ("off", "kyle")


@pytest.mark.parametrize("by_hand", [False, True])
async def test_what_it_is_never_on_together_with_stays_off_until_its_first_off_worked(
    daemon, add, hardware, change, monkeypatch, by_hand
):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.05)
    relay = await add(name="Relay")
    hardware.does("if called == 'setup': raise OSError('No answer')")
    tank = await add(waits=False)
    never_together(daemon.devices, relay.channels[1], tank.channels[3])
    await daemon.reload(relay.id)
    await eventually(lambda: daemon.status_of(tank.id).next_try_at is not None)
    if by_hand:
        with pytest.raises(NotKnown):
            await daemon.switch(tank.channels[3].id, "off", by="kyle")
    hardware.does("if channel == 3: raise OSError('No answer')")
    daemon.devices.update(tank.id, options=tank.options | {"note": "another"})
    await daemon.reload(tank.id)
    await eventually(lambda: "3 off" in hardware.calls())
    await asyncio.sleep(0.1)
    assert state(daemon, tank, 3).state == "unknown"
    with pytest.raises(Refused):
        await daemon.switch(relay.channels[1].id, "on", by="kyle")
    hardware.does("")
    await eventually(lambda: state(daemon, tank, 3).state == "off")
    await daemon.switch(relay.channels[1].id, "on", by="kyle")


# What two Outputs switched, in one file and in the order it was done. An answer can be lost before and after.
AT_RANDOM = """
import random
chance = random.random
def done():
    with open(folder.parent / "done", "a") as file: file.write(f"{self.options.note} {channel} {state or amount}\\n")
if called == "setup" and chance() < FAILS: raise OSError("No answer")
if called == "set":
    lost = chance() < FAILS
    if not lost or chance() < 0.5:
        done()
    if lost and chance() < 0.3: os._exit(3)
    if lost: raise OSError("No answer")
"""


@pytest.mark.parametrize("seed", range(6))
async def test_whatever_fails_two_that_are_never_on_together_never_are(daemon, hardware, monkeypatch, tmp_path, seed):
    """Two Outputs, each with a relay and a pump that are never on together with the other's: started, stopped
    and switched at random, while their setup, switching and processes fail at random. All of it can be on
    before their first start, which Mycodo doesn't know."""
    chance = random.Random(seed)
    for name, value in (("OFF_AGAIN", 0.02), ("OFF_AGAIN_MOST", 0.05), ("START_AGAIN", 0.02), ("LAST_START", 0.02)):
        monkeypatch.setattr(outputs, name, value)

    def switched_on_together(names):
        """The first time one was switched on while the other was."""
        on = {(name, channel) for name in names for channel in "03"}
        for line in (tmp_path / "done").read_text().splitlines() if (tmp_path / "done").exists() else []:
            name, channel, to = line.split()
            if name not in names:
                continue
            if to in ("off", "0", "0.0"):
                on.discard((name, channel))
            elif (names[1 - names.index(name)], channel) in on:
                return line
            else:
                on.add((name, channel))
        return ""

    for episode in range(6):
        history, names, tanks = [], (f"a{episode}", f"b{episode}"), []
        for name in names:
            options = {"folder": str(hardware.folder), "note": name}
            tanks.append(daemon.devices.add("output", "apart_valves", name=name, options=options))
            for channel in tanks[-1].channels:
                default = {"default": chance.choice(["on", "off"])} if channel.number in (0, 3) else {}
                daemon.devices.update_channel(channel.id, settings=default)
        for number in (0, 3):
            never_together(daemon.devices, tanks[0].channels[number], tanks[1].channels[number])
        hardware.does(AT_RANDOM.replace("FAILS", chance.choice(["0.3", "0.7", "1.0"])))
        for tank in tanks:
            daemon.devices.update(tank.id, enabled=True)
        await asyncio.gather(*(daemon.reload(tank.id) for tank in tanks))
        for _ in range(14):
            tank, number, what = chance.choice(tanks), chance.choice((0, 3)), chance.random()
            if what < 0.7:
                to = chance.choice(["on", "off"])
                history.append((tank.name, number, to))
                with contextlib.suppress(Exception):
                    values = {"amount": 5} if number == 3 and to == "on" else {"state": to}
                    await daemon.switch(tank.channels[number].id, by="kyle", **values)
            elif what < 0.8:
                enabled = chance.random() < 0.7
                history.append((tank.name, "enabled", enabled))
                daemon.devices.update(tank.id, enabled=enabled)
                await daemon.reload(tank.id)
            else:
                fails = chance.choice(["0.0", "0.3", "0.7", "1.0"])
                history.append((fails,))
                hardware.does(AT_RANDOM.replace("FAILS", fails))
            for one in tanks:
                if (runner := daemon._runners.get(one.id)) is not None:
                    runner._retry_interval = 0.02
            await asyncio.sleep(chance.choice([0, 0, 0.01, 0.05]))
            assert switched_on_together(names) == "", history
        for tank in tanks:
            daemon.devices.update(tank.id, enabled=False)
        await asyncio.gather(*(daemon.reload(tank.id) for tank in tanks))


async def test_what_should_be_off_is_switched_off_though_another_channel_keeps_it_from_starting(daemon, add, hardware):
    tank = await add({1: {"default": "on"}})
    await daemon.switch(tank.channels[0].id, "on", duration=0.3, by="kyle")
    hardware.does(
        "if called == 'setup': time.sleep(0.4)\n"
        "if called == 'set' and channel == 1 and state == 'on': raise OSError('No answer')"
    )
    hardware.forget()
    daemon.devices.update(tank.id, options={"folder": str(hardware.folder), "note": "another"})
    await daemon.reload(tank.id)
    await eventually(lambda: daemon.status_of(tank.id).state == ERROR)
    assert hardware.calls()[0] == "0 off" and daemon._runners[tank.id]._started is False


async def test_an_off_its_process_ended_in_is_not_known_and_done_by_the_next(daemon, add, hardware):
    tank = await add()
    inlet = tank.channels[0].id
    await daemon.switch(inlet, "on")
    hardware.ends_once("called == 'set' and channel == 0")
    hardware.forget()
    with pytest.raises(NotKnown, match=r"It isn't known whether Tank: Inlet was switched off: Its process ended"):
        await daemon.switch(inlet, "off", by="kyle")
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
    channel = state(daemon, tank)
    assert (channel.state, channel.by, channel.problem) == ("off", "kyle", "")
    # The Output did it, and nothing else asked for it as well
    await asyncio.sleep(0.3)
    assert [call for call in hardware.calls() if call.startswith("0")] == ["0 off", "0 off"]


async def test_one_that_ends_when_it_switches_on_is_not_tried_again_and_again(daemon, add, hardware, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 0.4)
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.1)
    tank = await add({1: {"default": "on"}})
    hardware.forget()
    hardware.does("if called == 'set' and state == 'on': os._exit(3)")
    await end(daemon, tank)
    runner = daemon._runners[tank.id]
    # After 0, 0.4, 0.8 and 1.6 seconds. What should be off is known to be in between.
    began, off_known = time.monotonic(), 0.0
    while len(hardware.calls("set 1 on")) < 4 and time.monotonic() - began < 15:
        off_known += 0.01 * (state(daemon, tank, 0).state == "off")
        await asyncio.sleep(0.01)
    assert time.monotonic() - began > 1.1 and off_known > 0.3
    starts = runner.starts
    await eventually(lambda: runner.starts > starts and state(daemon, tank, 0).state == "off")
    await eventually(lambda: "nothing is switched on for another" in daemon.status_of(tank.id).message)
    # Its module runs again: that isn't tried any more
    assert daemon.status_of(tank.id).next_try_at is None
    assert state(daemon, tank, 1).state == "unknown" and daemon.status_of(tank.id).state == ERROR
    with pytest.raises(Refused, match="isn't switched on yet: its module's process ended several times in a row"):
        await daemon.switch(tank.channels[0].id, "on")
    # Off is done at once all the while
    await daemon.switch(tank.channels[1].id, "off", by="kyle")
    hardware.does("")
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
    assert state(daemon, tank, 1).state == "off" and runner.starts > 2


async def test_what_is_wanted_while_there_is_no_process(daemon, add, hardware, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 3)
    monkeypatch.setattr(apart, "AGAIN_MOST", 3)
    tank = await add({0: {"default": "on"}, 1: {"default": "on"}, 2: {"default": 50}})
    inlet, drain, dimmer, _ = (channel.id for channel in tank.channels)
    pair = await add(name="Pair", pin=None)
    daemon.devices.update_channel(pair.channels[0].id, settings={"interlocks": [{"channel": inlet, "wait": 0}]})
    await daemon.reload(pair.id)
    hardware.does("if called == 'setup': os._exit(3)")
    await end(daemon, tank)
    await eventually(lambda: "times in a row" in daemon.status_of(tank.id).message)
    # On isn't done, and says why. What it's never on together with stays off: it isn't known to be off.
    with pytest.raises(ModuleError, match=r"Tank isn't running: Its process ended"):
        await daemon.switch(inlet, "on")
    with pytest.raises(Refused, match="isn't known whether Tank: Inlet is off|while Tank: Inlet is on"):
        await daemon.switch(pair.channels[0].id, "on")
    # Off is kept: by hand, as a hold, and as an override
    hardware.does("")
    hardware.forget()
    began = time.monotonic()
    with pytest.raises(NotKnown, match="can't be switched off now, and is as soon as its module runs again"):
        await daemon.switch(inlet, "off", by="kyle")
    with pytest.raises(NotKnown):
        await daemon.hold(drain, "off", by="kyle")
    await daemon.override(dimmer, "off", by="kyle")
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
    # And that's done at once, not when the next try was due
    assert time.monotonic() - began < 2.5
    assert not [call for call in hardware.calls() if " on" in call]
    assert [state(daemon, tank, number).state for number in range(3)] == ["off"] * 3
    assert state(daemon, tank, 1).hold == "off" and state(daemon, tank).by == "kyle"
    await daemon.switch(pair.channels[0].id, "on")


async def test_one_that_could_not_start_yet_keeps_an_off_by_hand(daemon, add, hardware, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 1)
    hardware.does("if called == 'setup': os._exit(3)")
    tank = await add({0: {"default": "on"}}, waits=False)
    await eventually(lambda: len(hardware.calls("setup")) >= 2)
    with pytest.raises(NotKnown):
        await daemon.switch(tank.channels[0].id, "off", by="kyle")
    hardware.does("")
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
    await asyncio.sleep(0.2)
    assert state(daemon, tank).state == "off" and "0 on" not in hardware.calls()


async def test_what_is_held_off_while_it_starts_again_is_held_off(daemon, add, hardware):
    tank = await add({0: {"default": "on"}})
    inlet, drain = tank.channels[0].id, tank.channels[1].id
    await daemon.override(inlet, "on", by="a user")
    hardware.does("if called == 'setup': raise OSError('No answer')")
    daemon.devices.update(tank.id, options={"folder": str(hardware.folder), "note": "another"})
    await daemon.reload(tank.id)
    await eventually(lambda: "No answer" in daemon.status_of(tank.id).message)
    for channel in (inlet, drain):
        with contextlib.suppress(NotKnown):
            await daemon.hold(channel, "off", by="kyle")
    hardware.does("")
    daemon.devices.update(tank.id, options={"folder": str(hardware.folder), "note": "a third"})
    await daemon.reload(tank.id)
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
    await asyncio.sleep(0.1)
    for number in (0, 1):
        assert (state(daemon, tank, number).state, state(daemon, tank, number).hold) == ("off", "off")
    await daemon.hold(drain, None, by="kyle")
    assert state(daemon, tank, 1).hold is None


async def test_one_whose_setup_fails_is_not_tried_without_end_for_a_channel_that_should_be_off(daemon, add, hardware):
    ended = hardware.folder / "ended"
    hardware.does(
        f"ended = Path({str(ended)!r})\n"
        "if called == 'set' and channel == 2: ended.touch(); os._exit(3)\n"
        "if called == 'setup' and ended.exists(): raise OSError('No answer')"
    )
    # Its first channel goes on, and then its process ends: from then on it can't be set up
    tank = await add({0: {"default": "on"}, 2: {"default": 40}}, waits=False)
    await eventually(lambda: "No answer" in daemon.status_of(tank.id).message)
    inlet = tank.channels[0].id
    overriding = asyncio.create_task(daemon.override(inlet, "off", by="kyle"))
    for _ in range(20):
        with contextlib.suppress(ModuleError):
            await daemon.switch(inlet, "off", by="kyle")
        await asyncio.sleep(0.03)
    # Once more at once, since it should be off, and then only after a while
    assert len(hardware.calls("setup")) <= 4
    overriding.cancel()


async def test_a_time_that_runs_out_while_there_is_no_process(daemon, add, hardware, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 60)
    tank = await add({1: {"max_on": 0.8, "after_max_on": 0.5, "default": "on"}})
    await eventually(lambda: state(daemon, tank, 1).state == "on" and not state(daemon, tank, 1).overdue)
    inlet = tank.channels[0].id
    await daemon.switch(inlet, "on", duration=0.7, by="kyle")
    hardware.does("if called == 'setup': os._exit(3)")
    await end(daemon, tank)
    await eventually(lambda: "2 times in a row" in daemon.status_of(tank.id).message)
    # Nothing would start another for a minute, if nothing had to go off
    hardware.does("")
    hardware.forget()
    await eventually(lambda: state(daemon, tank).state == "off" and state(daemon, tank, 1).state == "off")
    assert state(daemon, tank).by == "its timer"
    assert not [call for call in hardware.calls() if call.startswith("0 on")]


async def test_its_pin_stays_as_it_is_and_nobody_elses(daemon, add, hardware, chips, monkeypatch):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 1)
    tank = await add({0: {"default": "on"}}, pin="GPIO17")
    line = chips.requests[-1][3]
    assert line.on and not line.closed
    hardware.does("if called == 'setup': os._exit(3)")
    taken = len(chips.requests)
    await end(daemon, tank)
    await eventually(lambda: "2 times in a row" in daemon.status_of(tank.id).message)
    # One process after another took it over, and it's the Output's all the while
    assert len(chips.requests) > taken and not chips.requests[-1][3].closed
    with pytest.raises(ModuleError, match="GPIO17 is used by Tank"):
        daemon.pins.output("GPIO17", ("other", "the output Other"))
    hardware.does("")
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
    assert chips.requests[-1][3].on and [one[3].closed for one in chips.requests].count(False) == 1
    await daemon.stop()
    assert all(one[3].closed for one in chips.requests)


async def test_it_stops_as_it_should_though_its_process_ended(daemon, add, hardware, monkeypatch, tmp_path):
    monkeypatch.setattr(apart, "AGAIN_AFTER", 60)
    tank = await add({0: {"default": "on"}, 1: {"default": "on", "shutdown": "on"}})
    hardware.does("if called == 'setup': os._exit(3)")
    await end(daemon, tank)
    await eventually(lambda: "2 times in a row" in daemon.status_of(tank.id).message)
    # Once more for what it stops as, though that ends its process the first time
    hardware.ends_once("called == 'set'")
    hardware.forget()
    await daemon.stop()
    assert hardware.calls() == ["0 off", "0 off", "2 off 0.0", "3 off", "1 on"]
    assert not (tmp_path / "running").exists()


async def test_one_that_cannot_be_stopped_is_tried_when_the_daemon_has_ended(daemon, a_daemon, add, hardware, tmp_path):
    tank = await add({0: {"default": "on"}})
    hardware.does("if called == 'set': os._exit(3)")
    await daemon.stop()
    # What it's at isn't known: mycodo-daemon --stop-outputs does it, in a process of its own too
    assert (tmp_path / "running").exists() and tank.id
    hardware.does("")
    hardware.forget()
    again = a_daemon()
    assert await again.stop_outputs() is True
    assert hardware.calls() == ["0 off", "1 off", "2 off 0.0", "3 off"] and not (tmp_path / "running").exists()


async def test_one_that_hangs_while_it_switches_is_ended_and_carries_on(daemon, add, hardware, monkeypatch):
    monkeypatch.setattr(outputs, "SWITCH_TIMEOUT", 0.5)
    tank = await add({1: {"default": "on"}})
    hardware.does("if called == 'set' and channel == 0 and state == 'on': time.sleep(60)")
    with pytest.raises(NotKnown, match=r"set\(\) didn't finish in 0.5 seconds, so its process was ended"):
        await daemon.switch(tank.channels[0].id, "on", duration=5)
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
    assert state(daemon, tank).state == "off" and state(daemon, tank, 1).state == "on"


async def test_channels_switched_at_the_same_time_when_its_process_ends(daemon, add):
    plugs = await add(module="apart_plugs", name="Plugs")
    heater, fan = (channel.id for channel in plugs.channels)
    results = await asyncio.gather(daemon.switch(heater, "on"), daemon.switch(fan, "on"), return_exceptions=True)
    assert results[0].on and isinstance(results[1], NotKnown)
    await eventually(lambda: daemon.status_of(plugs.id).state == RUNNING)
    assert [state(daemon, plugs, number).state for number in (0, 1)] == ["on", "off"]


async def test_other_settings_while_there_is_no_process(daemon, add, hardware, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(apart, "AGAIN_AFTER", 60)
    tank = await add({1: {"default": "on"}})
    inlet, drain = tank.channels[0].id, tank.channels[1].id
    await daemon.switch(inlet, "on", by="kyle")
    hardware.does("if called == 'setup' and self.options.note != 'right': os._exit(3)")
    await end(daemon, tank)
    await eventually(lambda: "2 times in a row" in daemon.status_of(tank.id).message)
    with pytest.raises(NotKnown):
        await daemon.switch(drain, "off", by="kyle")
    hardware.forget()
    options = {"folder": str(hardware.folder), "note": "right"}
    daemon.devices.update(tank.id, options=options)
    await daemon.reload(tank.id)
    await eventually(lambda: daemon.status_of(tank.id).state == RUNNING)
    await eventually(lambda: state(daemon, tank, 1).state == "off")
    assert state(daemon, tank).state == "on" and state(daemon, tank).by == "kyle"
    assert "1 on" not in hardware.calls()
