# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""What a regulating Function asks of Mycodo besides its outputs: to stand down, to change an option of its own,
and what's known of a channel and a measurement."""

import asyncio
import dataclasses
from datetime import timedelta
from pathlib import Path

import pytest

from mycodo.builtin.inputs import system_uptime
from mycodo.daemon import functions
from mycodo.module import About, ModuleError, uptime

from ..conftest import SENSOR
from ..helpers import eventually
from .test_outputs import add, daemon, never_together, running, sets, valves  # noqa: F401

pytestmark = pytest.mark.anyio

REGULATOR = """
from mycodo.module import Function

MODULE = {
    "kind": "function",
    "id": "regulator",
    "name": "Regulator",
    "period": 0.1,
    "options": [
        {"id": "fan", "type": "channel", "label": "Fan", "controls": True},
        {"id": "level", "type": "measurement", "label": "Level", "live": True},
        {"id": "setpoint", "type": "number", "label": "Setpoint", "default": 20, "max": 30, "live": True},
        {"id": "gain", "type": "number", "label": "Gain", "default": 1},
        {"id": "key", "type": "secret", "label": "Key", "live": True},
    ],
    "commands": [{"id": "command", "label": "Do it"}],
}


class Regulator(Function):
    does = asked = None
    runs = []
    said = []

    def run(self):
        Regulator.runs.append((self.options.setpoint, self.on_time))
        if Regulator.does is not None:
            Regulator.does(self)

    def command(self):
        Regulator.said.append(Regulator.asked(self))
"""


@pytest.fixture
def regulator(registry, write_module):
    found = registry.add_file(write_module(REGULATOR, "regulator.py"), "builtin")
    assert registry.problems == {}
    return found.cls


def function(devices, name="PID", period=0.1, **options):
    device = devices.add("function", "regulator", name=name, options=options)
    return devices.update(device.id, period=period, enabled=True)


def on(channel):
    return {"channel": channel.id}


class Holds:
    """Holds up the first of what reads a Function's settings, between reading and giving them to it."""

    def __init__(self, daemon):
        self.reached, self.go = asyncio.Event(), asyncio.Event()
        goes_on = daemon._with_methods

        async def held(*given):
            if not self.reached.is_set():
                self.reached.set()
                await self.go.wait()
            return await goes_on(*given)

        daemon._with_methods = held


async def setpoint(daemon, regulator, device):
    """The setpoint the module has."""
    await asyncio.sleep(0.05)
    regulator.asked = lambda self: self.options.setpoint
    await daemon.command(device.id, "command", {})
    return regulator.said[-1]


async def ran(cls, times=2):
    before = len(cls.runs)
    await eventually(lambda: len(cls.runs) >= before + times)


async def test_one_that_stands_down_has_no_say(daemon, devices, valves, regulator):
    fan = add(devices, "Fan")
    channel = fan.channels[0]
    regulator.does = lambda self: self.outputs.set(self.options.fan, "on")
    await daemon.start()
    pid = function(devices, fan=on(channel))
    await daemon.reload(pid.id)
    await eventually(lambda: daemon._channel_state(channel.id) == "on")

    regulator.does = lambda self: self.stand_down("Paused")
    await eventually(lambda: daemon._channel_state(channel.id) == "off")
    await ran(regulator)
    # A user can switch it, and it stays so however often it says that it stands down
    await daemon.switch(channel.id, state="on")
    await ran(regulator)
    assert daemon._channel_state(channel.id) == "on"

    regulator.does = lambda self: self.outputs.off(self.options.fan)
    await eventually(lambda: daemon._channel_state(channel.id) == "off")
    with pytest.raises(ValueError, match="override"):
        daemon.sharing._share(channel.id).demand.switch(None, "a user", 0)


async def test_the_next_function_has_its_say_while_one_stands_down(daemon, devices, valves, regulator):
    fan = add(devices, "Fan")
    channel = fan.channels[0]

    def does(self):
        if self.log.extra["device"] == "First":
            return self.stand_down("Paused")
        return self.outputs.set(self.options.fan, "on")

    regulator.does = does
    await daemon.start()
    for name in ("First", "Second"):
        await daemon.reload(function(devices, name, fan=on(channel)).id)
    await eventually(lambda: daemon._channel_state(channel.id) == "on")
    assert daemon.sharing.about(channel.id) == About("on_off")


async def test_an_output_that_was_added_and_isnt_active_yet_is_known(daemon, devices, valves, regulator):
    """Nobody tells the daemon of it. It isn't taken for one that gives amounts."""
    regulator.asked = lambda self: self.outputs.about(self.options.fan)
    await daemon.start()
    fan = devices.add("output", "valves", name="Fan")
    control = function(devices, "Control", fan=on(fan.channels[0]))
    await daemon.reload(control.id)
    await daemon.command(control.id, "command", {})
    assert regulator.said[-1] == About("on_off")
    devices.delete(control.id)
    await daemon.reload(control.id)
    devices.delete(fan.id)
    await daemon.reload(fan.id)
    assert not daemon.sharing.knows(fan.id)


async def test_an_output_thats_deleted_while_its_read_isnt_known(daemon, devices, valves):
    await daemon.start()
    fan = devices.add("output", "valves", name="Fan")
    everything = daemon.devices.all

    def deleted_meanwhile(*args, **kwargs):
        found = everything(*args, **kwargs)
        devices.delete(fan.id)
        return found

    daemon.devices.all = deleted_meanwhile
    try:
        await daemon._know_new_outputs()
    finally:
        del daemon.devices.all
    assert not daemon.sharing.knows(fan.id)
    assert not {one.id for one in fan.measurements} & set(daemon._stored_in)


async def test_a_paused_one_takes_nothing_over_as_its_started_again(daemon, devices, valves, regulator):
    fan = add(devices, "Fan")
    channel = fan.channels[0]
    regulator.does = lambda self: self.stand_down("Paused")
    await daemon.start()
    pid = function(devices, period=60, fan=on(channel))
    await daemon.reload(pid.id)
    # It stands down as its run ends, not as it begins
    await eventually(lambda: regulator.runs and not daemon.sharing.controlled_by(channel.id))
    await daemon.switch(channel.id, state="on")

    before = len(sets(valves))
    regulator.runs.clear()
    devices.update(pid.id, options={"fan": on(channel), "gain": 2})
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    await asyncio.sleep(0.05)
    assert daemon._channel_state(channel.id) == "on"
    assert len(sets(valves)) == before

    # Deactivated, it's forgotten that it was paused
    devices.update(pid.id, enabled=False)
    await daemon.reload(pid.id)
    regulator.does = lambda self: self.waiting("Nothing yet")
    regulator.runs.clear()
    devices.update(pid.id, enabled=True)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    assert daemon.sharing.controlled_by(channel.id) == "PID"


async def test_it_changes_an_option_of_its_own(daemon, devices, regulator, caplog):
    await daemon.start()
    pid = function(devices, period=60, key="hidden")
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)

    def raise_twice(self):
        # It has the new one at once: a second one counts from it
        for _ in range(2):
            self.save_options(setpoint=self.options.setpoint + 1)
        return self.options.setpoint

    regulator.asked = raise_twice
    with caplog.at_level("INFO"):
        await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == 22
    saved = devices.get(pid.id, secrets=True).options
    assert (saved["setpoint"], saved["key"]) == (22, "hidden")
    assert "PID: Setpoint: 21, was 20" in caplog.text
    # It's run with it, and wasn't started again
    await eventually(lambda: regulator.runs[-1] == (22, False))


async def test_the_same_value_isnt_written_again(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    regulator.asked = lambda self: self.save_options(setpoint=20)
    before = devices.get(pid.id).updated_at
    await daemon.command(pid.id, "command", {})
    assert devices.get(pid.id).updated_at == before


async def test_what_it_cant_change_itself(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)

    async def refused(**values):
        regulator.asked = lambda self: self.save_options(**values)
        with pytest.raises(ModuleError) as error:
            await daemon.command(pid.id, "command", {})
        return str(error.value)

    # One that starts it again, one that chooses what it reads, a password, one there isn't, one that's too high
    assert "isn't one that a module can change" in await refused(gain=3)
    assert "isn't one that a module can change" in await refused(level=None)
    assert "isn't one that a module can change" in await refused(key="mine")
    assert "no option 'nothing'" in await refused(nothing=1)
    assert "30" in await refused(setpoint=31)
    assert devices.get(pid.id).options["setpoint"] == 20


async def test_settings_read_before_it_changed_one_dont_put_the_old_one_back(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    holds = Holds(daemon)
    devices.update(pid.id, name="Tent")
    reloading = asyncio.create_task(daemon.reload(pid.id))
    await holds.reached.wait()
    regulator.asked = lambda self: self.save_options(setpoint=25)
    await daemon.command(pid.id, "command", {})
    holds.go.set()
    await reloading
    runner = daemon._runners[pid.id]
    await eventually(lambda: runner.device.name == "Tent")
    assert (await setpoint(daemon, regulator, pid), devices.get(pid.id).options["setpoint"]) == (25, 25)


async def test_what_a_user_saved_after_it_changed_one_counts(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    holds = Holds(daemon)
    regulator.asked = lambda self: self.save_options(setpoint=25)
    saving = asyncio.create_task(daemon.command(pid.id, "command", {}))
    await holds.reached.wait()
    devices.update(pid.id, options=devices.get(pid.id).options | {"setpoint": 22})
    await daemon.reload(pid.id)
    holds.go.set()
    await saving
    assert await setpoint(daemon, regulator, pid) == 22


async def test_one_that_changes_an_option_leaves_another_to_its_start(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    # Saved by a user, who isn't at the daemon yet: it's set up with the gain, so it's started again with it
    devices.update(pid.id, options=devices.get(pid.id).options | {"gain": 3})
    before = daemon._runners[pid.id]
    regulator.asked = lambda self: self.save_options(setpoint=25)
    await daemon.command(pid.id, "command", {})
    # Whether or not the user's page gets through to it
    await eventually(lambda: daemon._runners.get(pid.id) not in (None, before))
    await running(daemon, pid)
    regulator.asked = lambda self: (self.options.setpoint, self.options.gain)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == (25, 3)


async def test_names_and_shown_units_dont_keep_an_option_from_being_taken_up(daemon, devices, registry, write_module):
    text = REGULATOR.replace(
        '"commands"', '"measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],\n    "commands"'
    )
    regulator = registry.add_file(write_module(text, "regulator.py"), "builtin").cls
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    runner = daemon._runners[pid.id]
    devices.update_measurement(pid.measurements[0].id, name="Goal", display_unit="fahrenheit")
    regulator.asked = lambda self: self.save_options(setpoint=25)
    await daemon.command(pid.id, "command", {})
    assert await setpoint(daemon, regulator, pid) == 25 and daemon._runners[pid.id] is runner
    # Nor is it started again for them when they're found later
    devices.update_measurement(pid.measurements[0].id, display_unit="kelvin")
    await daemon.reload(pid.id)
    assert daemon._runners[pid.id] is runner and daemon._shown_in[pid.measurements[0].id] == "kelvin"
    # One that isn't recorded any more is another matter
    devices.update_measurement(pid.measurements[0].id, enabled=False)
    await daemon.reload(pid.id)
    assert daemon._runners[pid.id] is not runner


async def test_settings_are_taken_up_after_the_clock_was_set_back(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    runner = daemon._runners[pid.id]
    runner.device = dataclasses.replace(runner.device, updated_at=runner.device.updated_at + timedelta(hours=1))
    devices.update(pid.id, options=devices.get(pid.id).options | {"setpoint": 27})
    await daemon.reload(pid.id)
    assert await setpoint(daemon, regulator, pid) == 27


async def test_a_run_between_two_periods_that_failed_doesnt_move_them(daemon, devices, regulator, monkeypatch):
    monkeypatch.setattr(functions, "TRY_AGAIN_MOST", 0.05)
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: daemon.status_of(pid.id).last_run_at)
    runner = daemon._runners[pid.id]
    due = runner._due

    def fails(self):
        raise ValueError("no")

    regulator.does = fails
    runner.look_again()
    await eventually(lambda: len(regulator.runs) >= 4)
    regulator.does = None
    await eventually(lambda: runner._failures == 0)
    # None of the tries is the period's own run, which comes when it would have
    assert [on_time for _, on_time in regulator.runs] == [True] + [False] * (len(regulator.runs) - 1)
    assert runner._due == due and runner._retry is None

    # One that was the period's own is made up for
    regulator.runs.clear()
    regulator.does = fails
    runner._due = asyncio.get_running_loop().time()
    runner.look_again()
    await eventually(lambda: len(regulator.runs) >= 2)
    regulator.does = None
    await eventually(lambda: runner._failures == 0)
    assert all(on_time for _, on_time in regulator.runs) and runner._due > due


async def test_what_teardown_saves_of_a_run_thats_over_is_let_go(daemon, devices, regulator, caplog):
    regulator.teardown = lambda self: self.run_state.update(step=2)
    await daemon.start()
    pid = function(devices)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    devices.update(pid.id, enabled=False)
    await daemon.reload(pid.id)
    assert "teardown() failed" not in caplog.text
    regulator.asked = lambda self: dict(self.run_state)
    devices.update(pid.id, enabled=True)
    await daemon.reload(pid.id)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == {}


async def test_an_off_thats_under_way_and_one_that_failed(daemon, devices, valves, regulator, monkeypatch):
    monkeypatch.setattr(functions, "ANSWER_TIMEOUT", 0.05)
    channel = add(devices, "Fan").channels[0]
    regulator.does = lambda self: self.outputs.set(self.options.fan, "on")
    await daemon.start()
    pid = function(devices, period=60, fan=on(channel))
    await daemon.reload(pid.id)
    await eventually(lambda: daemon._channel_state(channel.id) == "on")
    # A slow one: what mustn't be on with it waits
    valves.delay, valves.fail = 0.5, ValueError("No answer")
    regulator.does = None
    regulator.asked = lambda self: self.outputs.off(self.options.fan)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1].state == "waiting" and regulator.said[-1].going_off
    # It failed, and is tried again until it works, which can take hours: nothing waits for that
    await eventually(lambda: any("No answer" in one.problem for one in daemon.channel_states()))
    for _ in range(5):
        await daemon.command(pid.id, "command", {})
        # Nor while a later try takes longer than an answer is waited for
        assert not daemon.sharing.goes_off(channel.id)
        assert not regulator.said[-1].done and not regulator.said[-1].going_off
        await asyncio.sleep(0.2)


async def test_whether_what_it_asked_for_counts(daemon, devices, valves, regulator):
    channel = add(devices, "Fan").channels[0]
    regulator.does = lambda self: self.outputs.set(self.options.fan, "on", duration=60)
    await daemon.start()
    pid = function(devices, period=60, fan=on(channel))
    await daemon.reload(pid.id)
    await eventually(lambda: daemon._channel_state(channel.id) == "on")
    regulator.asked = lambda self: self.outputs.about(self.options.fan).asked
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] is True and not daemon.sharing.about(channel.id, "another").asked

    def fails(self):
        raise ValueError("no")

    regulator.does = fails
    for _ in range(2):
        daemon._runners[pid.id].look_again()
        await asyncio.sleep(0.1)
    await eventually(lambda: not daemon.sharing.about(channel.id, pid.id).asked)


async def test_a_run_that_changes_an_option_isnt_run_again_for_it(daemon, devices, regulator):
    await daemon.start()
    regulator.does = lambda self: self.save_options(setpoint=self.options.setpoint - 1)
    regulator.runs.clear()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: devices.get(pid.id).options["setpoint"] == 19)
    await asyncio.sleep(0.1)
    assert regulator.runs == [(20, True)]


async def test_which_runs_are_its_periods(daemon, devices, regulator):
    await daemon.start()
    regulator.runs.clear()
    pid = function(devices, period=0.3)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs == [(20, True)])
    devices.update(pid.id, options={"setpoint": 21})
    await daemon.reload(pid.id)
    await eventually(lambda: len(regulator.runs) >= 3)
    assert regulator.runs[:3] == [(20, True), (21, False), (21, True)]


async def test_what_is_known_of_a_channel(daemon, devices, valves, regulator):
    fan = add(devices, "Fan")
    channel = fan.channels[0]
    await daemon.start()
    pid = function(devices, fan=on(channel))
    await daemon.reload(pid.id)
    regulator.asked = lambda self: self.outputs.about(self.options.fan)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == About("on_off")

    devices.update_channel(channel.id, settings={"min_on": 60, "min_off": 300})
    await daemon.reload(fan.id)
    await daemon.override(channel.id, "on", by="kyle")
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == About("on_off", 60, 300, "kyle")


async def test_a_value_as_its_user_reads_it(daemon, devices, regulator, registry, write_module):
    registry.add_file(write_module(SENSOR, "test_sensor.py"), "builtin")
    sensor = devices.add("input", "test_sensor", name="Sensor")
    measurement = next(one for one in sensor.measurements if one.kind == "temperature")
    devices.update_measurement(measurement.id, display_unit="fahrenheit")
    await daemon.start()
    pid = function(devices, level={"measurement": measurement.id})
    await daemon.reload(pid.id)
    regulator.asked = lambda self: self.with_unit(self.options.level, 22.456)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == "72.42 °F"

    # Another unit is taken up without starting anything again
    devices.update_measurement(measurement.id, display_unit="kelvin")
    await daemon.units_changed(sensor.id)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == "295.61 K"


async def test_a_length_of_time_as_people_say_it(daemon, devices, regulator, registry):
    registry.add_file(Path(system_uptime.__file__))
    uptime = devices.add("input", "system_uptime").measurements[0]
    await daemon.start()
    pid = function(devices, level={"measurement": uptime.id})
    await daemon.reload(pid.id)
    regulator.asked = lambda self: self.with_unit(self.options.level, 5400)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == "1 h 30 min"


def test_a_time_that_counts_from_when_the_computer_started(tmp_path, monkeypatch):
    boot = tmp_path / "boot_id"
    monkeypatch.setattr(uptime, "BOOT_ID", boot)
    # Without one it can't be said
    assert uptime.since(uptime.now().plain()) is None
    boot.write_text("one\n")
    saved = uptime.now()
    before = dataclasses.replace(saved, seconds=saved.seconds - 100).plain()
    assert uptime.since(before) == pytest.approx(100, abs=1)
    boot.write_text("two\n")
    assert uptime.since(before) is None
    assert [uptime.since(one) for one in (None, "one", ["two"], ["two", None], ["two", True])] == [None] * 5
