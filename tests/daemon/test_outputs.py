"""Outputs in the daemon: what a channel starts and stops as, timers, limits, holds, and the record."""

import asyncio
import json
import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from mycodo.daemon import daemon as daemon_module
from mycodo.daemon import outputs
from mycodo.daemon.api import create_app
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.outputs import UNKNOWN, NotKnown, Refused
from mycodo.measurements import Point
from mycodo.module import ModuleError
from mycodo.web.daemon import DaemonClient, DaemonRefused

from ..helpers import eventually
from .test_daemon import FAR_AHEAD, LONG_AGO

pytestmark = pytest.mark.anyio

# Two valves and a dimmer. What's asked of it is kept on the class, and so is what it "is":
# a test changes that to play hardware that does something else.
VALVES = """
import time

from mycodo.module import ModuleError, Output

MODULE = {
    "kind": "output",
    "id": "valves",
    "name": "Valves",
    "channels": [
        {"channel": 0, "type": "on_off", "name": "Inlet"},
        {"channel": 1, "type": "on_off", "name": "Drain"},
        {"channel": 2, "type": "pwm", "name": "Dimmer"},
    ],
    "options": [{"id": "address", "type": "text", "label": "Address", "default": "1"}],
}


class Valves(Output):
    calls = []
    hardware = {}
    fail = None
    reads = True
    # Seconds set() takes: a network relay is slow
    delay = 0

    def setup(self):
        Valves.calls.append(("setup",))

    def set(self, channel, state=None, amount=None, duration=None):
        time.sleep(Valves.delay)
        if Valves.fail is not None:
            raise Valves.fail
        Valves.calls.append((channel, state, amount, duration))
        Valves.hardware[channel] = amount if channel == 2 else state == "on"

    def get(self, channel):
        return Valves.hardware.get(channel) if Valves.reads else None

    def teardown(self):
        Valves.calls.append(("teardown",))
"""

# Two plugs on the network, switched on the loop: each can take its time
PLUGS = """
import asyncio

from mycodo.module import Output

MODULE = {
    "kind": "output",
    "id": "plugs",
    "name": "Plugs",
    "channels": [
        {"channel": 0, "type": "on_off", "name": "Heater"},
        {"channel": 1, "type": "on_off", "name": "Fan"},
    ],
}


class Plugs(Output):
    delay = {}
    under_way = []

    async def set(self, channel, state=None, amount=None, duration=None):
        Plugs.under_way.append(channel)
        await asyncio.sleep(Plugs.delay.get(channel, 0))
        Plugs.under_way.remove(channel)
"""

# An Input that opens a valve whenever it measures
OPENER = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "opener",
    "name": "Opener",
    "period": 0.05,
    "measurements": [{"channel": 0, "kind": "frequency", "unit": "hertz"}],
    "options": [{"id": "valve", "type": "channel", "label": "Valve", "types": ["on_off"]}],
}


class Opener(Input):
    def measure(self):
        self.outputs.set(self.options.valve, "on", duration=30)
        return {0: 1.0 if self.outputs.state(self.options.valve) == "on" else 0.0}
"""


@pytest.fixture
def valves(registry, write_module):
    """The Valves module's class, as the daemon will run it."""
    loaded = registry.add_file(write_module(VALVES, "valves.py"), "builtin")
    assert registry.problems == {}
    return loaded.cls


@pytest.fixture
async def daemon(database, registry, store, tmp_path, valves):
    daemon = Daemon(
        database,
        registry,
        store,
        pending_file=tmp_path / "pending.jsonl",
        write_interval=0.02,
        running_file=tmp_path / "running",
    )
    yield daemon
    if daemon.started_at is not None and not daemon._stopped:
        await daemon.stop()


def never_together(devices, channel, *others, wait=0.0):
    """Set a channel to be never on together with others."""
    interlocks = [{"channel": other.id, "wait": wait} for other in others]
    devices.update_channel(channel.id, settings={"interlocks": interlocks})


def add(devices, name="Tank", settings=None, enabled=True):
    """An Output of the test module, with Mycodo's own settings for its channels by channel number."""
    device = devices.add("output", "valves", name=name)
    for number, changes in (settings or {}).items():
        if "max_on" in changes:
            changes = {"after_max_on": "stay_off"} | changes
        devices.update_channel(device.channels[number].id, settings=changes)
    return devices.update(device.id, enabled=True) if enabled else devices.get(device.id)


def state_of(daemon, device, number=0):
    return next(one for one in daemon.channel_states() if one.device_id == device.id and one.number == number)


async def recorded(daemon, device, number=0):
    """A channel's recorded states, the oldest first."""
    await daemon.writer.flush()
    kind = "duty_cycle" if device.channels[number].type == "pwm" else "boolean"
    measurement = next(one for one in device.measurements if one.channel == number and one.kind == kind)
    return [point.value for point in await daemon.store.range(measurement.id, LONG_AGO, FAR_AHEAD)]


def sets(valves, number=None):
    return [call for call in valves.calls if isinstance(call[0], int) and (number is None or call[0] == number)]


async def running(daemon, device):
    await eventually(lambda: daemon.status_of(device.id) is not None and daemon.status_of(device.id).state == "running")


async def test_a_channel_starts_as_its_set_to_and_is_switched_when_asked(daemon, devices, valves, caplog):
    tank = add(devices, settings={1: {"default": "on"}, 2: {"default": 40}})
    caplog.set_level(logging.INFO, logger="mycodo.device")
    events = daemon.subscribe()
    await daemon.start()
    await running(daemon, tank)
    await asyncio.sleep(0.1)
    # Each channel is set to what it starts as, once, and that's what's recorded
    assert valves.calls == [("setup",), (0, "off", None, None), (1, "on", None, None), (2, "on", 40.0, None)]
    assert [state_of(daemon, tank, number).state for number in (0, 1, 2)] == ["off", "on", "on"]
    assert state_of(daemon, tank, 2).amount == 40.0 and state_of(daemon, tank, 0).by == "startup"
    assert await recorded(daemon, tank, 0) == [0.0] and await recorded(daemon, tank, 1) == [1.0]
    assert await recorded(daemon, tank, 2) == [40.0]
    # Asked to go on: the module is told, the state says since when and by what, and it's recorded
    inlet = tank.channels[0]
    before = datetime.now(UTC)
    changed = await daemon.switch(inlet.id, "on", by="the user kyle")
    assert (changed.state, changed.by, changed.label) == ("on", "the user kyle", "Tank: Inlet")
    assert changed.since >= before and changed.until is None and changed.reported is True
    assert sets(valves, 0)[-1] == (0, "on", None, None)
    # Asked for what it is already: the module is told again (it may have been switched by hand),
    # and nothing new is recorded
    await daemon.switch(inlet.id, "on", by="the function Humidity")
    assert await recorded(daemon, tank, 0) == [0.0, 1.0]
    await daemon.switch(inlet.id, "off", by="the user kyle")
    assert await recorded(daemon, tank, 0) == [0.0, 1.0, 0.0]
    # What switched it is a line of the device's log, and an event for the pages
    said = [record.getMessage() for record in caplog.records if "Tank" in record.getMessage()]
    # Each line starts with the device's name; the channel is named by its own
    assert "Tank: Inlet: on, by the user kyle" in said and "Tank: Inlet: off, by the user kyle" in said
    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    channel_events = [event for event in seen if event["type"] == "channel" and event["channel"] == inlet.id]
    assert [event["state"] for event in channel_events][-1] == "off"
    assert channel_events[-1]["by"] == "the user kyle" and channel_events[-1]["device"] == tank.id
    assert channel_events[-1]["kind"] == "on_off"


async def test_on_for_a_time_goes_off_by_its_own_timer(daemon, devices, valves):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    changed = await daemon.switch(inlet.id, "on", duration=0.15, by="the user kyle")
    # The module is told the time too: a device that can time itself does
    assert sets(valves, 0)[-1] == (0, "on", None, 0.15)
    assert changed.until is not None and timedelta(0) < changed.until - datetime.now(UTC) < timedelta(seconds=0.2)
    await eventually(lambda: state_of(daemon, tank).state == "off")
    assert (state_of(daemon, tank).by, state_of(daemon, tank).until) == ("its timer", None)
    assert await recorded(daemon, tank) == [0.0, 1.0, 0.0]
    # Asked again while it runs, the time is replaced, not added
    await daemon.switch(inlet.id, "on", duration=0.1)
    await daemon.switch(inlet.id, "on", duration=30)
    await asyncio.sleep(0.2)
    assert state_of(daemon, tank).state == "on"
    # On without a time ends the timer
    await daemon.switch(inlet.id, "on")
    assert state_of(daemon, tank).until is None
    for wrong, said in (
        ({"state": "off", "duration": 5}, "A time is for switching on"),
        ({"state": "on", "duration": 0}, "more than 0 seconds"),
        ({"state": "on", "duration": float("nan")}, "A time on is a number of seconds"),
        ({"state": "sideways"}, 'A channel is set "on" or "off"'),
        ({"state": "on", "amount": 5}, "is on or off, and takes no amount"),
        ({}, 'A channel is set "on" or "off"'),
    ):
        with pytest.raises(ModuleError, match=said):
            await daemon.switch(inlet.id, **wrong)
    # A time on longer than a week is refused before anything is switched
    await daemon.switch(inlet.id, "off")
    with pytest.raises(ModuleError, match="at most 604800 seconds"):
        await daemon.switch(inlet.id, "on", duration=1e12)
    assert state_of(daemon, tank).state == "off" and valves.hardware[0] is False
    with pytest.raises(LookupError, match="no such channel of an Output that's running"):
        await daemon.switch("no-such-channel", "on")


async def test_a_pwm_channel_takes_a_duty_cycle(daemon, devices, valves):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    dimmer = tank.channels[2]
    assert (await daemon.switch(dimmer.id, amount=25)).amount == 25.0
    assert sets(valves, 2)[-1] == (2, "on", 25.0, None)
    # Off is 0, and on again is what it was at
    off = await daemon.switch(dimmer.id, "off")
    assert (off.state, off.as_dict()["amount"], sets(valves, 2)[-1]) == ("off", 0.0, (2, "off", 0.0, None))
    assert (await daemon.switch(dimmer.id, "on")).amount == 25.0
    assert (await daemon.switch(dimmer.id, amount=0)).state == "off"
    assert await recorded(daemon, tank, 2) == [0.0, 25.0, 0.0, 25.0, 0.0]
    for wrong in ({"amount": 101}, {"amount": -1}, {"state": "off", "amount": 50}, {"amount": "half"}, {}):
        with pytest.raises(ModuleError):
            await daemon.switch(dimmer.id, **wrong)


async def test_limits_hold_for_whoever_asks(daemon, devices, valves):
    tank = add(devices, settings={0: {"min_on": 0.2, "min_off": 0.2}, 1: {"max_on": 0.15}})
    await daemon.start()
    await running(daemon, tank)
    inlet, drain = tank.channels[0], tank.channels[1]
    # Off for less than its shortest time off: not switched on, with how long is left. Startup isn't an "off".
    await daemon.switch(inlet.id, "on")
    asked_off = await daemon.switch(inlet.id, "off", by="the function Humidity")
    # On for less than its shortest time on: it stays on until that's over, and goes off then
    assert asked_off.state == "on" and asked_off.until is not None
    assert sets(valves, 0)[-1] == (0, "on", None, None)
    await eventually(lambda: state_of(daemon, tank).state == "off")
    assert state_of(daemon, tank).by == "the function Humidity, once its shortest time on was over"
    with pytest.raises(Refused, match="Tank: Inlet stays off for another 1 s: its shortest time off"):
        await daemon.switch(inlet.id, "on")
    await asyncio.sleep(0.25)
    await daemon.switch(inlet.id, "on")
    # The longest time on switches it off, whether a time was asked for or not, and counts from when it went on
    on = await daemon.switch(drain.id, "on", duration=60)
    assert sets(valves, 1)[-1][3] == pytest.approx(0.15, abs=0.01) and on.until is not None
    await asyncio.sleep(0.08)
    await daemon.switch(drain.id, "on")
    assert sets(valves, 1)[-1][3] < 0.1
    await eventually(lambda: state_of(daemon, tank, 1).state == "off")
    assert state_of(daemon, tank, 1).by == "its longest time on"


async def test_a_hold_keeps_everything_else_from_switching_it(
    daemon, devices, valves, database, registry, store, tmp_path
):
    tank = add(devices, settings={0: {"min_on": 30}, 1: {"max_on": 0.15}})
    await daemon.start()
    await running(daemon, tank)
    inlet, drain = tank.channels[0], tank.channels[1]
    await daemon.switch(inlet.id, "on")
    # Held off: it goes off at once, whatever its shortest time on, and nothing switches it on
    held = await daemon.hold(inlet.id, "off", by="the user kyle")
    assert (held.state, held.hold, held.hold_by) == ("off", "off", "the user kyle")
    with pytest.raises(Refused, match="Tank: Inlet is held off by the user kyle: release it first"):
        await daemon.switch(inlet.id, "on", by="the function Humidity")
    assert state_of(daemon, tank).state == "off"
    # Held through a restart of the daemon: it starts held, at what it's held at
    await daemon.stop()
    again = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    await again.start()
    try:
        await running(again, tank)
        assert (state_of(again, tank).state, state_of(again, tank).hold) == ("off", "off")
        with pytest.raises(Refused):
            await again.switch(inlet.id, "on")
        # Released, it's switched again
        released = await again.hold(inlet.id, None, by="the user kyle")
        assert released.hold is None and (await again.switch(inlet.id, "on")).state == "on"
        # Held on: a timer doesn't switch it off, and its longest time on does and ends the hold
        await again.switch(drain.id, "on", duration=0.05)
        await again.hold(drain.id, "on", by="the user kyle")
        with pytest.raises(Refused, match="is held on"):
            await again.switch(drain.id, "off")
        await eventually(lambda: state_of(again, tank, 1).state == "off")
        assert (state_of(again, tank, 1).by, state_of(again, tank, 1).hold) == ("its longest time on", None)
        with pytest.raises(ModuleError, match='A hold is "on", "off", or None'):
            await again.hold(drain.id, "sideways")
    finally:
        await again.stop()


async def test_channels_that_are_never_on_together(daemon, devices, valves):
    tank = add(devices, "Tank")
    other = add(devices, "Other")
    heat, cool = tank.channels[0], other.channels[0]
    never_together(devices, heat, cool, wait=0.2)
    await daemon.start()
    await running(daemon, tank)
    await running(daemon, other)
    # Set off as Mycodo starts: what they were at before isn't known, so the wait counts from then
    await asyncio.sleep(0.25)
    await daemon.switch(heat.id, "on")
    # Said on one of the two, it holds for both
    with pytest.raises(
        Refused, match="Other: Inlet isn't switched on while Tank: Inlet is on: they're never on together"
    ):
        await daemon.switch(cool.id, "on")
    await daemon.switch(heat.id, "off")
    with pytest.raises(Refused, match="Other: Inlet isn't switched on for another 1 s: Tank: Inlet went off only just"):
        await daemon.switch(cool.id, "on")
    await asyncio.sleep(0.25)
    await daemon.switch(cool.id, "on")
    with pytest.raises(Refused, match="Tank: Inlet isn't switched on while Other: Inlet is on"):
        await daemon.switch(heat.id, "on")
    # Not even a hold switches it on then. Holding the other off, and then this one on, does.
    with pytest.raises(Refused):
        await daemon.hold(heat.id, "on")
    await daemon.hold(cool.id, "off")
    await asyncio.sleep(0.25)
    assert (await daemon.hold(heat.id, "on")).state == "on"


async def test_what_the_hardware_reports_is_kept_apart_from_what_was_asked(
    database, registry, store, devices, valves, tmp_path
):
    tank = add(devices)
    daemon = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    await daemon.start()
    try:
        await running(daemon, tank)
        runner = daemon._runners[tank.id]
        inlet = tank.channels[0]
        # Right after it's set, hardware that says something else didn't do it
        real = valves.set

        def stuck(self, channel, state=None, amount=None, duration=None):
            valves.calls.append((channel, state, amount, duration))

        valves.set = stuck
        asked = await daemon.switch(inlet.id, "on")
        assert (asked.state, asked.reported, asked.problem) == ("on", False, "Asked on, and it reports off")
        valves.set = real
        assert (await daemon.switch(inlet.id, "on")).problem == ""
        # Later, something else switched it: what it is now is what's recorded, and it says so
        valves.hardware[0] = False
        async with runner._turns.turn(0):
            await runner._look(runner.channels[0])
        assert (state_of(daemon, tank).state, state_of(daemon, tank).by) == ("off", "outside Mycodo")
        assert (await recorded(daemon, tank))[-2:] == [1.0, 0.0]
        # A module that can't say reports nothing
        valves.reads = False
        assert (await daemon.switch(inlet.id, "on")).reported is None
    finally:
        valves.reads = True
        await daemon.stop()


DOSER = """
from mycodo.module import Output

MODULE = {
    "kind": "output", "id": "doser", "name": "Doser",
    "channels": [{"channel": 0, "type": "amount", "name": "Acid"}],
}


class Doser(Output):
    left = 0

    def set(self, channel, state=None, amount=None, duration=None):
        # A small amount is over at once
        Doser.left = amount if state == "on" and (amount or 0) > 1 else 0

    def get(self, channel):
        return Doser.left or False
"""


async def test_an_amount_ends_by_itself(database, registry, store, devices, write_module, tmp_path):
    loaded = registry.add_file(write_module(DOSER, "doser.py"), "builtin")
    doser = devices.update(devices.add("output", "doser").id, enabled=True)
    daemon = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    await daemon.start()
    try:
        await running(daemon, doser)
        runner, acid = daemon._runners[doser.id], doser.channels[0]
        given = await daemon.switch(acid.id, amount=10)
        assert (given.state, given.amount, given.problem) == ("on", 10, "")
        loaded.cls.left = 0
        async with runner._turns.turn(0):
            await runner._look(runner.channels[0])
        over = state_of(daemon, doser)
        assert (over.state, over.by, over.problem) == ("off", "the end of its amount", "")
        # Over before it was first asked: that's no fault either
        given = await daemon.switch(acid.id, amount=0.5)
        assert (given.state, given.by, given.problem) == ("off", "the end of its amount", "")
        assert daemon.status_of(doser.id).state == "running"
        # Without an amount, there's none that could be over: it didn't do it
        asked = await daemon.switch(acid.id, "on", duration=5)
        assert (asked.state, asked.problem) == ("on", "Asked on, and it reports off")
    finally:
        await daemon.stop()


async def test_a_switch_that_fails_is_the_callers_error_and_the_devices(daemon, devices, valves):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    valves.fail = OSError(5, "Input/output error")
    with pytest.raises(OSError):
        await daemon.switch(inlet.id, "on")
    status, problem = daemon.status_of(tank.id), "OSError: [Errno 5] Input/output error"
    said = f"Inlet: should be off, and it isn't known whether it is: {problem}"
    assert (status.state, status.message, status.errors) == ("error", said, 1)
    # It can have gone on all the same: it isn't taken for on or for off, and isn't recorded as either
    assert (state_of(daemon, tank).state, state_of(daemon, tank).problem) == ("unknown", problem)
    assert await recorded(daemon, tank) == [0.0, -1.0]
    valves.fail = None
    assert (await daemon.switch(inlet.id, "on")).problem == ""
    assert daemon.status_of(tank.id).state == "running"


async def test_stopping_sets_each_channel_to_what_it_stops_as(daemon, devices, valves, tmp_path):
    tank = add(devices, settings={0: {"shutdown": "off"}, 1: {"shutdown": "keep"}, 2: {"shutdown": 10}})
    await daemon.start()
    await running(daemon, tank)
    assert (tmp_path / "running").exists()
    for channel in tank.channels[:2]:
        await daemon.switch(channel.id, "on")
    valves.calls.clear()
    await daemon.stop()
    # Off, left as it is, and a duty cycle: then the module lets go of its hardware
    assert valves.calls == [(0, "off", None, None), (2, "on", 10.0, None), ("teardown",)]
    assert (await daemon.store.range(tank.measurements[0].id, LONG_AGO, FAR_AHEAD))[-1].value == 0.0
    # Stopped as it should: the file that says it runs is gone
    assert not (tmp_path / "running").exists()


async def test_a_daemon_that_ended_without_stopping_leaves_its_outputs_not_known(
    database, registry, store, devices, valves, tmp_path
):
    tank = add(devices, settings={1: {"default": "on"}, 2: {"default": 20}})
    ids = [measurement.id for measurement in tank.measurements]
    an_hour_ago = datetime.now(UTC) - timedelta(hours=1)
    # As the daemon left it an hour ago: the inlet on, the drain off, the dimmer at 30 %
    await store.write(
        [Point(ids[0], an_hour_ago, 1.0), Point(ids[1], an_hour_ago, 0.0), Point(ids[2], an_hour_ago, 30.0)]
    )
    running_file = tmp_path / "running"
    running_file.touch()
    last_seen = datetime.fromtimestamp(running_file.stat().st_mtime, UTC)
    daemon = Daemon(
        database,
        registry,
        store,
        pending_file=tmp_path / "pending.jsonl",
        write_interval=0.02,
        running_file=running_file,
    )
    await daemon.start()
    try:
        await running(daemon, tank)
        # Each starts as it's set to start, whatever it was: how long the system was off isn't known
        assert [state_of(daemon, tank, number).state for number in (0, 1, 2)] == ["off", "on", "on"]
        assert state_of(daemon, tank, 2).amount == 20.0
        await daemon.writer.flush()
        inlet = await store.range(ids[0], LONG_AGO, FAR_AHEAD)
        # What was on isn't known from when the daemon was last seen running until it started again
        assert [point.value for point in inlet] == [1.0, UNKNOWN, 0.0]
        assert abs((inlet[1].time - last_seen).total_seconds()) < 1
        assert [point.value for point in await store.range(ids[1], LONG_AGO, FAR_AHEAD)] == [0.0, 1.0]
        assert [point.value for point in await store.range(ids[2], LONG_AGO, FAR_AHEAD)] == [30.0, UNKNOWN, 20.0]
    finally:
        await daemon.stop()


async def test_a_new_name_or_limit_is_taken_up_without_switching(daemon, devices, valves):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    await daemon.switch(inlet.id, "on")
    valves.calls.clear()
    # Its name, a channel's name and a channel's limits: the daemon is told, and nothing is switched
    devices.update(tank.id, name="Reservoir")
    devices.update_channel(inlet.id, name="Fill", settings={"max_on": 0.2, "after_max_on": "stay_off"})
    await daemon.reload(tank.id)
    assert valves.calls == [] and state_of(daemon, tank).label == "Reservoir: Fill"
    assert state_of(daemon, tank).state == "on" and state_of(daemon, tank).until is not None
    # The new longest time on counts from when it went on
    await eventually(lambda: state_of(daemon, tank).state == "off")
    assert state_of(daemon, tank).by == "its longest time on"
    # Deactivated, it stops: each channel to what it stops as
    valves.calls.clear()
    devices.update(tank.id, enabled=False)
    await daemon.reload(tank.id)
    assert ("teardown",) in valves.calls and daemon.channel_states() == []


async def test_another_device_switches_a_channel(daemon, devices, registry, write_module, valves):
    registry.add_file(write_module(OPENER, "opener.py"), "builtin")
    assert registry.problems == {}
    tank = add(devices)
    opener = devices.add("input", "opener", name="Level switch", options={"valve": {"channel": tank.channels[1].id}})
    devices.update(opener.id, enabled=True)
    await daemon.start()
    await running(daemon, tank)
    await eventually(lambda: state_of(daemon, tank, 1).state == "on")
    # The channel says which device switched it, and the module can ask what it's at
    assert state_of(daemon, tank, 1).by == "the input Level switch"
    assert sets(valves, 1)[-1] == (1, "on", None, 30)
    await eventually(lambda: daemon.status_of(opener.id).last_values == {0: 1.0})
    # A channel whose Output isn't running is the module's error, in its own state
    devices.update(tank.id, enabled=False)
    await daemon.reload(tank.id)
    # One that asks while it stops is told that first
    gone = "There's no such channel of an Output that's running"
    await eventually(lambda: daemon.status_of(opener.id).message == gone)
    assert daemon.status_of(opener.id).state == "error"


async def test_the_daemons_addresses_for_channels(daemon, devices, valves, tmp_path):
    tank = add(devices, settings={0: {"min_off": 30}})
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    client = DaemonClient(tmp_path / "unused.sock")
    client._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://d")
    try:
        listed = await client.channels()
        assert set(listed) == {channel.id for channel in tank.channels}
        assert listed[inlet.id]["state"] == "off" and listed[inlet.id]["label"] == "Tank: Inlet"
        on = await client.switch(inlet.id, "on", duration=60, by="the user kyle")
        assert (on["state"], on["by"]) == ("on", "the user kyle") and on["until"] is not None
        await client.switch(inlet.id, "off")
        # Kept off by a limit: nothing is wrong, and the answer says so
        with pytest.raises(DaemonRefused, match="stays off for another 30 s") as kept:
            await client.switch(inlet.id, "on")
        assert kept.value.kept
        held = await client.hold(inlet.id, "off", by="the user kyle")
        assert held["hold"] == "off" and (await client.hold(inlet.id, None))["hold"] is None
        # What can't be done, and what isn't there
        with pytest.raises(DaemonRefused, match='A channel is set "on" or "off"') as wrong:
            await client.switch(inlet.id, "sideways")
        assert not wrong.value.kept
        with pytest.raises(DaemonRefused, match="no such channel"):
            await client.switch("no-such-channel", "on")
        valves.fail = RuntimeError("the valve is jammed")
        with pytest.raises(DaemonRefused, match="RuntimeError: the valve is jammed"):
            await client.hold(tank.channels[1].id, "on")
        answer = await client._client.post(f"/channels/{inlet.id}/set", content=b"on")
        assert (answer.status_code, answer.json()) == (400, {"error": "What was sent isn't JSON"})
    finally:
        valves.fail = None
        await client.close()


async def test_after_a_daemon_that_ended_without_stopping_its_outputs_are_set_to_what_they_stop_as(
    database, registry, store, devices, valves, tmp_path
):
    tank = add(devices, settings={0: {"default": "on"}, 1: {"shutdown": "keep"}, 2: {"shutdown": 10}})
    idle = add(devices, "Spare", enabled=False)
    running_file = tmp_path / "running"

    def a_daemon():
        return Daemon(
            database,
            registry,
            store,
            pending_file=tmp_path / "pending.jsonl",
            write_interval=0.02,
            running_file=running_file,
        )

    # It stopped as it should: there's nothing to do, and no module is touched
    assert await a_daemon().stop_outputs() is True and valves.calls == []
    # It ended with its outputs as they were
    running_file.touch()
    assert await a_daemon().stop_outputs() is True
    # Each channel of the active Output to what it stops as, and nothing of what it starts as
    assert valves.calls == [("setup",), (0, "off", None, None), (2, "on", 10.0, None), ("teardown",)]
    assert not running_file.exists() and idle.id not in str(valves.calls)
    recorded_as = [point.value for point in await store.range(tank.measurements[0].id, LONG_AGO, FAR_AHEAD)]
    assert recorded_as == [0.0]
    # One that can't be set leaves the note that not everything is known
    valves.calls.clear()
    running_file.touch()
    valves.fail = OSError(5, "Input/output error")
    try:
        assert await a_daemon().stop_outputs() is False and running_file.exists()
    finally:
        valves.fail = None
    # One whose module can't be set up is said, and leaves no thread of its own behind
    valves.calls.clear()
    real = valves.setup

    def broken(self):
        raise OSError(16, "Device or resource busy")

    valves.setup = broken
    try:
        assert await a_daemon().stop_outputs() is False
    finally:
        valves.setup = real


def test_the_daemons_command_sets_outputs_to_what_they_stop_as(tmp_path, monkeypatch):
    from mycodo.daemon import cli

    asked = []

    async def stop_outputs(config):
        asked.append(config.data_dir)
        return True

    monkeypatch.setattr(cli, "stop_outputs", stop_outputs)
    monkeypatch.setattr(cli, "_leave", lambda code: code)
    settings = tmp_path / "mycodo.toml"
    settings.write_text(f'[paths]\ndata = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    assert cli.main(["--config", str(settings), "--stop-outputs"]) == 0 and asked == [tmp_path]
    # Without the note that it runs, nothing is loaded at all
    monkeypatch.undo()
    assert asyncio.run(cli.stop_outputs(cli.load(settings))) is True


@pytest.fixture
def slow(valves):
    """set() takes 0.2 s, as a relay on the network can."""
    valves.delay = 0.2
    yield valves
    valves.delay = 0


async def test_a_timer_that_runs_out_during_a_switch_does_nothing(daemon, devices, slow):
    tank = add(devices, settings={1: {"min_on": 0.4}})
    await daemon.start()
    await running(daemon, tank)
    inlet, drain = tank.channels[0], tank.channels[1]
    # On for 0.3 s; at 0.25 s, on for a minute is asked, and its set() takes past the timer's end
    await daemon.switch(inlet.id, "on", duration=0.3)
    await asyncio.sleep(0.05)
    await daemon.switch(inlet.id, "on", duration=60, by="the user kyle")
    await asyncio.sleep(0.5)
    assert (state_of(daemon, tank).state, state_of(daemon, tank).by) == ("on", "the user kyle")
    assert state_of(daemon, tank).until is not None
    # An off deferred by the shortest time on, then on asked again before it's done: on it stays
    await daemon.switch(drain.id, "on")
    await daemon.switch(drain.id, "off", by="the function Humidity")
    await asyncio.sleep(0.15)
    await daemon.switch(drain.id, "on", by="the user kyle")
    await asyncio.sleep(0.6)
    assert (state_of(daemon, tank, 1).state, state_of(daemon, tank, 1).by) == ("on", "the user kyle")


async def test_two_channels_never_on_together_asked_on_at_once(daemon, devices, slow):
    heater, cooler = add(devices, "Heater"), add(devices, "Cooler")
    heat, cool = heater.channels[0], cooler.channels[0]
    never_together(devices, heat, cool)
    await daemon.start()
    await running(daemon, heater)
    await running(daemon, cooler)
    results = await asyncio.gather(daemon.switch(heat.id, "on"), daemon.switch(cool.id, "on"), return_exceptions=True)
    # One goes on, and the other is told why not
    assert sorted(type(result).__name__ for result in results) == ["ChannelState", "Refused"]
    assert [state_of(daemon, heater).state, state_of(daemon, cooler).state].count("on") == 1
    # While its set() is under way, the one going on counts as on
    await daemon.switch(heat.id, "off")
    await daemon.switch(cool.id, "off")
    asked = asyncio.create_task(daemon.switch(cool.id, "on"))
    await asyncio.sleep(0.05)
    assert state_of(daemon, cooler).going_on
    with pytest.raises(Refused, match="Heater: Inlet isn't switched on while Cooler: Inlet is on"):
        await daemon.switch(heat.id, "on")
    await asked
    assert not state_of(daemon, cooler).going_on


async def test_both_never_on_together_starting_on_at_once(
    database, registry, store, devices, slow, tmp_path, monkeypatch
):
    monkeypatch.setattr(outputs, "START_AGAIN", 0.05)
    heater = add(devices, "Heater", settings={0: {"default": "on"}})
    cooler = add(devices, "Cooler", settings={0: {"default": "on"}})
    never_together(devices, heater.channels[0], cooler.channels[0])
    daemon = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    await daemon.start()
    try:
        await running(daemon, heater)
        await running(daemon, cooler)
        # Each starts off, as the other isn't known to be off yet. Then one of them goes on.
        channels = [daemon._runners[one.id].channels[0] for one in (heater, cooler)]
        await eventually(lambda: any(one.on for one in channels))
        await asyncio.sleep(0.6)
        assert sorted(one.state for one in channels) == ["off", "on"]
        assert sets(slow, 0)[:2] == [(0, "off", None, None)] * 2 and slow.calls.count((0, "on", None, None)) == 1
    finally:
        await daemon.stop()


async def test_mycodo_starting_sets_each_channel_to_what_it_starts_as(
    database, registry, store, devices, valves, tmp_path
):
    tank = add(devices, settings={0: {"default": "off"}, 1: {"default": "off"}, 2: {"default": 15}})

    def a_daemon():
        return Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)

    daemon = a_daemon()
    await daemon.start()
    await running(daemon, tank)
    inlet, drain, dimmer = tank.channels
    await daemon.switch(inlet.id, "on")
    await daemon.switch(dimmer.id, amount=80)
    # A hold on isn't brought back by a restart either; a hold off is, being safe
    await daemon.hold(drain.id, "on", by="the user kyle")
    await daemon.stop()
    daemon = a_daemon()
    await daemon.start()
    try:
        await running(daemon, tank)
        assert [state_of(daemon, tank, number).state for number in (0, 1, 2)] == ["off", "off", "on"]
        assert state_of(daemon, tank, 2).amount == 15.0 and state_of(daemon, tank, 1).hold is None
        await daemon.hold(inlet.id, "off", by="the user kyle")
    finally:
        await daemon.stop()
    daemon = a_daemon()
    await daemon.start()
    try:
        await running(daemon, tank)
        assert (state_of(daemon, tank).state, state_of(daemon, tank).hold) == ("off", "off")
    finally:
        await daemon.stop()


async def test_an_output_started_again_while_the_daemon_runs_carries_on_as_it_was(daemon, devices, valves):
    # Whatever they're set to start and stop as: it carries on
    tank = add(devices, settings={0: {"default": "off", "shutdown": "off", "max_on": 10}, 1: {"shutdown": "off"}})
    await daemon.start()
    await running(daemon, tank)
    inlet, drain, dimmer = tank.channels
    await daemon.switch(inlet.id, "on", by="the user kyle")
    # Long enough that it's still on when the Output is started again, also on a slow system
    await daemon.switch(drain.id, "on", duration=3, by="the user kyle")
    await daemon.hold(dimmer.id, "on", by="the user kyle")
    before = {number: state_of(daemon, tank, number) for number in (0, 1, 2)}
    since, until = before[0].since, (before[0].until, before[1].until)
    calls = len(valves.calls)
    # A module option changed that isn't a pin or a bus address: the same hardware
    devices.update(tank.id, options={"address": "2"})
    await daemon.reload(tank.id)
    await running(daemon, tank)
    # Nothing was switched off and on again in between: each channel was set to what it was at
    between = valves.calls[calls:]
    assert between[:2] == [("teardown",), ("setup",)]
    assert [(call[0], call[1]) for call in between[2:]] == [(0, "on"), (1, "on"), (2, "on")]
    after = {number: state_of(daemon, tank, number) for number in (0, 1, 2)}
    assert [after[number].state for number in (0, 1, 2)] == ["on", "on", "on"]
    # Since when and by whom stay; the longest time on counts from when it went on; the timer's
    # time left carries on; the hold stays
    assert (after[0].since, after[0].by) == (since, "the user kyle")
    assert abs((after[0].until - until[0]).total_seconds()) < 0.2
    assert abs((after[1].until - until[1]).total_seconds()) < 0.2
    assert (after[2].hold, after[2].hold_by, after[2].amount) == ("on", "the user kyle", 100.0)
    # Nothing new is recorded or said: nothing changed
    assert await recorded(daemon, tank, 0) == [0.0, 1.0]
    # The drain's timer still ends it
    await eventually(lambda: state_of(daemon, tank, 1).state == "off")
    assert state_of(daemon, tank, 1).by == "its timer"


async def test_a_switch_under_way_when_the_settings_are_saved_is_carried_on(daemon, devices, valves):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    # A slow module: the switch is part way through when the settings are saved
    valves.delay = 0.4
    try:
        switching = asyncio.create_task(daemon.switch(inlet.id, "on", by="the function Fill"))
        await asyncio.sleep(0.1)
        devices.update(tank.id, options={"address": "2"})
        await daemon.reload(tank.id)
        assert (await switching).state == "on"
    finally:
        valves.delay = 0
    await running(daemon, tank)
    await asyncio.sleep(0.1)
    # What the switch did is what's carried on: on, and never told off
    assert state_of(daemon, tank).state == "on" and state_of(daemon, tank).by == "the function Fill"
    assert [call[1] for call in sets(valves, 0)][1:] == ["on", "on"]


async def test_an_output_that_drives_other_hardware_now_stops_and_starts_as_set(daemon, devices, valves, monkeypatch):
    from mycodo.daemon import outputs

    # The address standing in for a pin: a changed pin is other hardware
    monkeypatch.setattr(outputs, "HARDWARE_OPTIONS", frozenset({"text"}))
    tank = add(devices, settings={0: {"default": "off", "shutdown": "off"}})
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    calls = len(valves.calls)
    devices.update(tank.id, options={"address": "2"})
    await daemon.reload(tank.id)
    await running(daemon, tank)
    # The old one is set to what it stops as; the new one starts as it's set to start
    assert (0, "off", None, None) in valves.calls[calls : valves.calls.index(("teardown",), calls)]
    assert state_of(daemon, tank).state == "off" and state_of(daemon, tank).by == "startup"


async def test_an_output_set_up_again_too_late_starts_as_set(daemon, devices, valves, monkeypatch, caplog):
    from mycodo.daemon import outputs

    # Set up again later than it may be and still carry on: how long it was out of hand isn't known
    monkeypatch.setattr(outputs, "RESUME_WITHIN", -1.0)
    tank = add(devices, settings={0: {"default": "off"}})
    caplog.set_level(logging.WARNING, logger="mycodo.device")
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    devices.update(tank.id, options={"address": "2"})
    await daemon.reload(tank.id)
    await running(daemon, tank)
    assert state_of(daemon, tank).state == "off" and state_of(daemon, tank).by == "startup"
    assert "too long to carry on as it was" in caplog.text


async def test_a_note_that_it_runs_isnt_written_after_the_daemon_stopped(daemon, monkeypatch, tmp_path):
    """The note is written in a thread, which goes on when the daemon stops."""
    begun, touch = [], Path.touch

    def slow(self, *given, **named):
        if self.name == "running":
            begun.append(self)
            time.sleep(0.2)
        touch(self, *given, **named)

    monkeypatch.setattr(Path, "touch", slow)
    await daemon.start()
    await eventually(lambda: begun)
    await daemon.stop()
    await asyncio.sleep(0.3)
    assert not (tmp_path / "running").exists()


async def test_a_channel_that_couldnt_be_set_to_what_it_stops_as_leaves_the_note(daemon, devices, valves, tmp_path):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    valves.fail = OSError(5, "Input/output error")
    try:
        await daemon.stop()
    finally:
        valves.fail = None
    # The next start and --stop-outputs know the outputs weren't all set
    assert (tmp_path / "running").exists()


async def test_an_output_deactivated_without_its_shutdown_state_leaves_the_note(daemon, devices, valves, tmp_path):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    valves.fail = OSError(5, "Input/output error")
    try:
        devices.update(tank.id, enabled=False)
        await daemon.reload(tank.id)
    finally:
        valves.fail = None
    await daemon.stop()
    assert json.loads((tmp_path / "unset-outputs").read_text()) == {tank.id: []}
    assert not (tmp_path / "running").exists()


@pytest.mark.parametrize("works", [True, False])
@pytest.mark.parametrize("on_the_loop", [False, True])
async def test_one_deactivated_while_its_being_set_up_is_switched_off(
    daemon, devices, valves, monkeypatch, on_the_loop, works
):
    """With another setting, a moment before."""
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    begun = []

    def setup(self):
        begun.append(self)
        time.sleep(0.3)
        if not works and len(begun) == 1:
            raise OSError("No answer")

    async def setup_on_the_loop(self):
        begun.append(self)
        await asyncio.sleep(0.3)

    monkeypatch.setattr(valves, "setup", setup_on_the_loop if on_the_loop else setup)
    devices.update(tank.id, options={"address": "2"})
    await daemon.reload(tank.id)
    await eventually(lambda: begun)
    assert valves.hardware[0] is True
    devices.update(tank.id, enabled=False)
    await daemon.reload(tank.id)
    assert valves.hardware[0] is False and daemon._unset_outputs == {}
    assert len(begun) == (1 if works or on_the_loop else 2)


@pytest.fixture
async def on_and_not_started(daemon, devices, valves, monkeypatch):
    """An Output with a channel that's on and one that's a user's, which can't be started again after a change."""
    saved_state = daemon_module.SavedState
    # A setup() that runs past its limit goes on until the test says so, however long the steps before take
    over = threading.Event()
    monkeypatch.setattr(valves, "let_setup_finish", over.set, raising=False)

    async def on_and_not_started(why):
        tank = add(devices, settings={1: {"default": "on"}})
        await daemon.start()
        await running(daemon, tank)
        await daemon.switch(tank.channels[0].id, "on", by="kyle")
        await daemon.switch(tank.channels[1].id, "off", by="kyle")
        daemon._stop_timeout = 0.05
        begun = []
        if why != "unread":

            def setup(self):
                begun.append(self)
                if len(begun) > 1:
                    return
                if why == "too long":
                    over.wait(30)
                else:
                    time.sleep(0.8)

            monkeypatch.setattr(valves, "setup", setup)
        devices.update(tank.id, options={"address": "2"})
        if why == "unread":

            def cant_be_read(*given):
                raise OSError("The disk can't be read")

            monkeypatch.setattr(daemon_module, "SavedState", cant_be_read)
        await daemon.reload(tank.id)
        if why != "unread":
            if why == "too long":
                daemon._runners[tank.id]._setup_timeout = 0.05
            await eventually(lambda: begun)
            if why == "too long":
                await eventually(lambda: daemon.status_of(tank.id).next_try_at is not None)
            else:
                assert daemon._runners[tank.id]._calls.stuck
            devices.update(tank.id, options={"address": "3"})
            await daemon.reload(tank.id)
        if why != "slow":
            assert tank.id not in daemon._runners

        async def can_start():
            monkeypatch.setattr(daemon_module, "SavedState", saved_state)
            if why == "too long":
                over.set()
                await eventually(lambda: tank.id not in daemon._stuck or not daemon._stuck[tank.id].stuck)
                await daemon.check_for_changes()
            elif why == "unread":
                await daemon.reload(tank.id)

        return tank, can_start

    yield on_and_not_started
    over.set()


@pytest.mark.parametrize("why", ["slow", "too long", "unread"])
async def test_one_that_couldnt_be_started_again_carries_on_when_it_can(daemon, on_and_not_started, valves, why):
    """Its setup() is still running, or ran past its limit, or its saved state couldn't be read for a moment."""
    tank, can_start = await on_and_not_started(why)
    await can_start()
    await running(daemon, tank)
    # And not as they're set to start
    assert [(state_of(daemon, tank, number).state, valves.hardware[number]) for number in (0, 1)] == [
        ("on", True),
        ("off", False),
    ]
    assert state_of(daemon, tank, 0).by == "kyle"
    assert (0, "off", None, None) not in sets(valves)[1:] and daemon._unset_outputs == {}


@pytest.mark.parametrize("then", ["deactivate", "stop", "delete"])
@pytest.mark.parametrize("why", ["slow", "too long", "unread"])
async def test_one_that_couldnt_be_started_again_is_switched_off_or_noted(
    daemon, devices, on_and_not_started, valves, tmp_path, caplog, then, why
):
    tank, can_start = await on_and_not_started(why)
    noted, stuck = tmp_path / "unset-outputs", daemon._stuck.get(tank.id)
    if then == "stop":
        await daemon.stop()
        # Active, so it's set by --stop-outputs
        assert (tmp_path / "running").exists() == (why != "slow") and not noted.exists()
    else:
        if then == "deactivate":
            devices.update(tank.id, enabled=False)
        else:
            devices.delete(tank.id)
        await daemon.reload(tank.id)
        assert noted.exists() == (why != "slow" and then == "deactivate")
        assert ("What an Output switched may still be on" in caplog.text) == (why != "slow" and then == "delete")
    assert valves.hardware[0] is (why != "slow")
    if why == "too long":
        valves.let_setup_finish()
        await eventually(lambda: not stuck.stuck)
        if then == "stop":
            # Its thread ends
            await stuck.finish()
        else:
            await daemon.check_for_changes()
            assert tank.id not in daemon._stuck
    if then == "deactivate":
        # Active again, it's set and not noted any more
        await can_start()
        devices.update(tank.id, enabled=True)
        await daemon.reload(tank.id)
        await running(daemon, tank)
        devices.update(tank.id, enabled=False)
        await daemon.reload(tank.id)
        assert valves.hardware[0] is False and not noted.exists()


@pytest.mark.parametrize("ask", ["switch", "hold", "override"])
@pytest.mark.parametrize("why", ["too long", "unread"])
async def test_an_off_while_it_cant_be_started_again_is_done_when_it_can(daemon, on_and_not_started, valves, why, ask):
    tank, can_start = await on_and_not_started(why)
    channel = tank.channels[0].id
    with pytest.raises(LookupError, match="its Output isn't running"):
        await daemon.switch(channel, "on", by="kyle")
    with pytest.raises(LookupError, match="its Output isn't running"):
        await daemon.override(channel, "on", by="kyle")
    asked = {
        "switch": lambda: daemon.switch(channel, "off", by="kyle"),
        "hold": lambda: daemon.hold(channel, "off", by="kyle"),
        "override": lambda: daemon.override(channel, "off", by="kyle"),
    }[ask]
    with pytest.raises(NotKnown, match="as soon as its Output runs again"):
        await asked()
    assert valves.hardware[0] is True
    before = len(sets(valves, 0))
    await can_start()
    await running(daemon, tank)
    await eventually(lambda: state_of(daemon, tank).state == "off")
    assert valves.hardware[0] is False and state_of(daemon, tank).hold == ("off" if ask == "hold" else None)
    await asyncio.sleep(0.05)
    assert "on" not in [call[1] for call in sets(valves, 0)[before:]]
    if ask == "hold":
        with pytest.raises(Refused, match="is held off by kyle"):
            await daemon.switch(channel, "on")


async def test_an_off_while_it_cant_be_started_again_keeps_to_its_limits(daemon, on_and_not_started, valves):
    tank, can_start = await on_and_not_started("unread")
    was = daemon._left[tank.id].kept.channels[0]
    was.settings = {**was.settings, "min_on": 3600}
    with pytest.raises(NotKnown):
        await daemon.switch(tank.channels[0].id, "off", by="kyle")
    assert was.overdue == 0 and was.until is not None and "shortest time on" in was.timer_by
    # Held off, it goes off whatever its shortest time on
    with pytest.raises(NotKnown):
        await daemon.hold(tank.channels[0].id, "off", by="kyle")
    assert was.overdue == 1
    with pytest.raises(Refused, match="is held off by kyle"):
        await daemon.switch(tank.channels[0].id, "off", by="other")
    await can_start()
    await eventually(lambda: valves.hardware[0] is False)


@pytest.mark.parametrize("before", ["off", "on", "on, not for long enough"])
async def test_an_off_while_it_cant_be_started_again_counts_however_long_that_takes(
    daemon, devices, on_and_not_started, valves, monkeypatch, before
):
    """Its channels start as on, and it's started again too late to carry on as it was."""
    from mycodo.daemon import outputs

    monkeypatch.setattr(outputs, "RESUME_WITHIN", -1.0)
    tank, can_start = await on_and_not_started("unread")
    # The second was switched off by hand before, and starts as on
    number = 1 if before == "off" else 0
    channel = tank.channels[number].id
    shortest = {"min_on": 1.5} if before == "on, not for long enough" else {}
    devices.update_channel(channel, settings={"default": "on"} | shortest)
    was = daemon._left[tank.id].kept.channels[number]
    was.settings = {**was.settings, **shortest}
    was.on_at = asyncio.get_running_loop().time() if was.on else None
    with pytest.raises(NotKnown, match="as soon as its Output runs again"):
        await daemon.switch(channel, "off", by="kyle")
    calls = len(sets(valves, number))
    await can_start()
    await running(daemon, tank)
    if shortest:
        # It carries on until its shortest time on is over
        assert state_of(daemon, tank).state == "on" and state_of(daemon, tank).until is not None
    await eventually(lambda: state_of(daemon, tank, number).state == "off")
    assert valves.hardware[number] is False
    if not shortest:
        assert "on" not in [call[1] for call in sets(valves, number)[calls:]]
    # What nobody switched off meanwhile starts as it's set to
    other = 1 - number
    assert state_of(daemon, tank, other).by == "startup"


async def test_an_off_that_waited_already_counts_however_long_the_start_takes(daemon, devices, valves, monkeypatch):
    from mycodo.daemon import outputs

    monkeypatch.setattr(outputs, "RESUME_WITHIN", -1.0)
    tank = add(devices, settings={0: {"default": "on", "min_on": 1.0}})
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "off", by="kyle")
    assert state_of(daemon, tank).state == "on" and state_of(daemon, tank).until is not None
    devices.update(tank.id, options={"address": "2"})
    await daemon.reload(tank.id)
    await running(daemon, tank)
    assert state_of(daemon, tank).state == "on"
    await eventually(lambda: state_of(daemon, tank).state == "off")
    assert valves.hardware[0] is False


async def test_a_longest_time_on_taken_away_while_on(daemon, devices, valves):
    tank = add(devices, settings={0: {"max_on": 1.0}})
    await daemon.start()
    await running(daemon, tank)
    loop = asyncio.get_running_loop()
    began = loop.time()
    await daemon.switch(tank.channels[0].id, "on")
    assert state_of(daemon, tank).until is not None
    devices.update_channel(tank.channels[0].id, settings={"max_on": 0})
    await daemon.reload(tank.id)
    taken = loop.time() - began
    await asyncio.sleep(1.2)
    now = state_of(daemon, tank)
    assert (now.state, now.until) == ("on", None), f"Taken away {taken:.2f} s after it was switched on"


async def test_the_unknown_point_isnt_written_with_the_clock_behind(
    database, registry, store, devices, valves, tmp_path
):
    tank = add(devices)
    ahead = datetime.now(UTC) + timedelta(hours=2)
    await store.write([Point(tank.measurements[0].id, ahead, 1.0)])
    (tmp_path / "running").touch()
    daemon = Daemon(
        database,
        registry,
        store,
        pending_file=tmp_path / "pending.jsonl",
        write_interval=0.02,
        running_file=tmp_path / "running",
    )
    await daemon.start()
    try:
        await running(daemon, tank)
        await daemon.writer.flush()
        values = [point.value for point in await store.range(tank.measurements[0].id, LONG_AGO, FAR_AHEAD)]
        assert UNKNOWN not in values
    finally:
        await daemon.stop()


def test_stop_outputs_by_hand_while_the_daemon_runs_does_nothing(tmp_path, monkeypatch):
    from mycodo.daemon import cli

    (tmp_path / "running").touch()
    monkeypatch.setattr(cli, "_answers", lambda path: True)
    monkeypatch.setattr(cli.Daemon, "from_config", lambda config: pytest.fail("Loaded while the daemon runs"))
    settings = tmp_path / "mycodo.toml"
    settings.write_text(f'[paths]\ndata = "{tmp_path.as_posix()}"\n', encoding="utf-8")
    assert asyncio.run(cli.stop_outputs(cli.load(settings))) is False
    assert (tmp_path / "running").exists()


async def test_a_channel_not_known_to_be_off_keeps_its_partner_off(daemon, devices, valves):
    heater, cooler = add(devices, "Heater"), add(devices, "Cooler", enabled=False)
    heat, cool = heater.channels[0], cooler.channels[0]
    never_together(devices, heat, cool)
    await daemon.start()
    await running(daemon, heater)

    async def refused(said):
        with pytest.raises(Refused, match=said):
            await daemon.switch(heat.id, "on")

    # Not active since Mycodo started: it can be at anything, and the message names the Output
    await refused("isn't known whether Cooler: Inlet is off.* The Output Cooler isn't active: activate it, or take it")
    devices.update(cooler.id, enabled=True)
    await daemon.reload(cooler.id)
    await running(daemon, cooler)
    await daemon.switch(heat.id, "on")
    await daemon.switch(heat.id, "off")
    # Deactivated, it was set off: that's known
    devices.update(cooler.id, enabled=False)
    await daemon.reload(cooler.id)
    await daemon.switch(heat.id, "on")
    await daemon.switch(heat.id, "off")
    # Deactivated and left on, it's on
    devices.update_channel(cool.id, settings={"shutdown": "keep"})
    devices.update(cooler.id, enabled=True)
    await daemon.reload(cooler.id)
    await running(daemon, cooler)
    await daemon.switch(cool.id, "on")
    devices.update(cooler.id, enabled=False)
    await daemon.reload(cooler.id)
    await refused("Heater: Inlet isn't switched on while Cooler: Inlet is on: they're never on together")
    # An Output that's active and can't be set up doesn't say either
    valves.fail = ModuleError("The relay board doesn't answer")
    try:
        devices.update(cooler.id, enabled=True)
        await daemon.reload(cooler.id)
        await eventually(lambda: daemon.status_of(cooler.id).state == "error")
        await refused("isn't known whether Cooler: Inlet is off.* Look at the Output Cooler, or take it off that list")
    finally:
        valves.fail = None
    # Taken off the list, on either side, it's in nobody's way. So is one that's deleted.
    never_together(devices, cool)
    await daemon.reload(cooler.id)
    await daemon.switch(heat.id, "on")
    await daemon.switch(heat.id, "off")
    never_together(devices, cool, heat)
    devices.delete(cooler.id, clear_uses=True)
    await daemon.reload(cooler.id)
    await daemon.switch(heat.id, "on")


async def test_a_switch_that_failed_can_have_worked(daemon, devices, valves):
    heater, cooler = add(devices, "Heater"), add(devices, "Cooler")
    heat, cool = heater.channels[0], cooler.channels[0]
    never_together(devices, heat, cool)
    await daemon.start()
    await running(daemon, heater)
    await running(daemon, cooler)
    valves.reads = False
    try:
        # The plug got it, and its answer was lost
        valves.fail = ModuleError("The plug didn't answer")
        with pytest.raises(ModuleError, match="didn't answer"):
            await daemon.switch(cool.id, "on")
        valves.fail = None
        with pytest.raises(Refused, match="isn't known whether Cooler: Inlet is off"):
            await daemon.switch(heat.id, "on")
        # Switched off, it's known again
        await daemon.switch(cool.id, "off")
        await daemon.switch(heat.id, "on")
    finally:
        valves.fail, valves.reads = None, True


async def test_an_off_that_fails_when_its_time_comes_is_tried_until_it_works(
    daemon, devices, valves, monkeypatch, caplog
):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.1)
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet, drain = tank.channels[0], tank.channels[1]
    await daemon.switch(inlet.id, "on", duration=0.1)
    valves.fail = ModuleError("The relay board doesn't answer")
    try:
        await eventually(lambda: state_of(daemon, tank).overdue >= 4)
        late = state_of(daemon, tank)
        assert late.state == "on" and late.as_dict()["overdue"] and late.problem == "The relay board doesn't answer"
        status = daemon.status_of(tank.id)
        assert status.state == "error"
        assert status.message == "Inlet: should be off and isn't: The relay board doesn't answer"
        said = "Tank: Inlet: should be off and isn't: The relay board doesn't answer. It's switched off again until"
        assert caplog.text.count(said) == 1
        valves.fail = None
        # Another channel that's switched doesn't make it all right
        monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 5)
        monkeypatch.setattr(outputs, "OFF_AGAIN", 5)
        valves.fail = ModuleError("The relay board doesn't answer")
        tries = state_of(daemon, tank).overdue
        await eventually(lambda: state_of(daemon, tank).overdue > tries)
        valves.fail = None
        await daemon.switch(drain.id, "on")
        assert daemon.status_of(tank.id).state == "error"
        # On again for longer is something else asked for: the off that was due is over
        await daemon.switch(inlet.id, "on", duration=0.1)
        assert not state_of(daemon, tank).overdue and daemon.status_of(tank.id).state == "running"
        await eventually(lambda: state_of(daemon, tank).state == "off")
        assert (state_of(daemon, tank).by, await recorded(daemon, tank)) == ("its timer", [0.0, 1.0, 0.0])
    finally:
        valves.fail = None


async def test_an_off_the_hardware_didnt_do_is_tried_again(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    tank = add(devices, settings={0: {"max_on": 0.1}})
    await daemon.start()
    await running(daemon, tank)
    inlet, runner = tank.channels[0], daemon._runners[tank.id]
    await daemon.switch(inlet.id, "on")
    real, tries = valves.set, []

    def stuck(self, channel, state=None, amount=None, duration=None):
        tries.append(state)
        if len(tries) > 3:
            real(self, channel, state, amount, duration)

    monkeypatch.setattr(valves, "set", stuck)
    await eventually(lambda: len(tries) == 2)
    # A look at the hardware in between doesn't take it for switched on by hand
    async with runner._turns.turn(0):
        await runner._look(runner.channels[0])
    assert state_of(daemon, tank).overdue and state_of(daemon, tank).by == "its longest time on"
    await eventually(lambda: valves.hardware[0] is False)
    await eventually(lambda: not state_of(daemon, tank).overdue)
    assert tries == ["off"] * 4 and state_of(daemon, tank).problem == ""
    assert daemon.status_of(tank.id).state == "running"


async def test_stopping_an_output_ends_the_tries_to_switch_it_off(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on", duration=0.05)
    valves.fail = ModuleError("The relay board doesn't answer")
    try:
        await eventually(lambda: state_of(daemon, tank).overdue)
        devices.update(tank.id, enabled=False)
        await daemon.reload(tank.id)
    finally:
        valves.fail = None
    calls = len(valves.calls)
    await asyncio.sleep(0.3)
    assert len(valves.calls) == calls


async def test_a_slow_channel_doesnt_hold_up_another_where_the_module_can_do_both(
    daemon, devices, registry, write_module
):
    plugs = registry.add_file(write_module(PLUGS, "plugs.py"), "builtin").cls
    device = devices.update(devices.add("output", "plugs").id, enabled=True)
    await daemon.start()
    await running(daemon, device)
    heater, fan = device.channels
    await daemon.switch(heater.id, "on", duration=0.1)
    plugs.delay[1] = 1.0
    switching = asyncio.create_task(daemon.switch(fan.id, "on"))
    await eventually(lambda: plugs.under_way == [1])
    # The heater's time is over while the fan's plug doesn't answer: it goes off all the same
    await eventually(lambda: state_of(daemon, device).state == "off", timeout=0.6)
    assert not switching.done()
    # One channel is still switched once at a time
    again = asyncio.create_task(daemon.switch(fan.id, "off"))
    await asyncio.sleep(0.05)
    assert plugs.under_way == [1]
    plugs.delay.clear()
    await asyncio.gather(switching, again)
    assert state_of(daemon, device, 1).state == "off"


async def test_an_off_whose_time_has_come_goes_before_what_else_waits(daemon, devices, valves):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet, drain, dimmer = tank.channels
    await daemon.switch(inlet.id, "on", duration=0.1)
    valves.calls.clear()
    valves.delay = 0.2
    try:
        # One thread, and three switches that take 0.2 s each
        asked = [
            asyncio.create_task(daemon.switch(drain.id, "on")),
            asyncio.create_task(daemon.switch(dimmer.id, "on")),
            asyncio.create_task(daemon.switch(drain.id, "off")),
        ]
        await asyncio.gather(*asked)
    finally:
        valves.delay = 0
    assert [call[:2] for call in sets(valves)] == [(1, "on"), (0, "off"), (2, "on"), (1, "off")]


async def test_a_hold_is_saved_without_keeping_its_channel_waiting(daemon, devices, valves):
    tank = add(devices, settings={0: {"max_on": 0.3}})
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    held, go = threading.Event(), threading.Event()
    daemon._database_thread.submit(lambda: (held.set(), go.wait(10)))
    await asyncio.to_thread(held.wait, 10)
    try:
        started = time.monotonic()
        holding = asyncio.create_task(daemon.hold(inlet.id, "on", by="the user kyle"))
        await eventually(lambda: state_of(daemon, tank).hold == "on")
        # Its longest time on is over while the database is busy: it goes off
        await eventually(lambda: state_of(daemon, tank).state == "off", timeout=2)
        assert not holding.done() and time.monotonic() - started < 2
    finally:
        go.set()
    await holding
    # Whoever holds it is told when that can't be saved

    def full(*given):
        raise OSError("No space left on device")

    daemon._runners[tank.id]._context.state._write = full
    with pytest.raises(ModuleError, match="Tank: Inlet is held off, but that couldn't be saved, so it's forgotten"):
        await daemon.hold(inlet.id, "off")
    assert state_of(daemon, tank).hold == "off"


async def test_a_time_shorter_than_the_shortest_time_on_isnt_a_failed_off(daemon, devices, valves):
    tank = add(devices, settings={0: {"min_on": 0.5}})
    await daemon.start()
    await running(daemon, tank)
    started = time.monotonic()
    await daemon.switch(tank.channels[0].id, "on", duration=0.1)
    await asyncio.sleep(0.3)
    waits = state_of(daemon, tank)
    assert waits.state == "on" and not waits.overdue and daemon.status_of(tank.id).state == "running"
    await eventually(lambda: state_of(daemon, tank).state == "off")
    assert 0.45 < time.monotonic() - started < 0.95 and daemon.status_of(tank.id).errors == 0


async def test_a_hold_that_cant_be_done_leaves_the_one_before(daemon, devices, valves):
    tank, other = add(devices), add(devices, "Other")
    inlet, partner = tank.channels[0], other.channels[0]
    never_together(devices, inlet, partner)
    await daemon.start()
    await running(daemon, tank)
    await running(daemon, other)
    await daemon.hold(inlet.id, "off", by="the user kyle")
    await daemon.switch(partner.id, "on")
    with pytest.raises(Refused, match="never on together"):
        await daemon.hold(inlet.id, "on", by="the user sam")
    # And one whose hardware fails
    await daemon.switch(partner.id, "off")
    valves.fail = ModuleError("The relay board doesn't answer")
    try:
        with pytest.raises(ModuleError, match="doesn't answer"):
            await daemon.hold(inlet.id, "on", by="the user sam")
    finally:
        valves.fail = None
    held = state_of(daemon, tank)
    assert (held.hold, held.hold_by) == ("off", "the user kyle")
    with pytest.raises(Refused, match="is held off by the user kyle"):
        await daemon.switch(inlet.id, "on")


async def test_an_on_whose_answer_was_lost_is_switched_off(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.1)
    monkeypatch.setattr(valves, "reads", False)
    tank = add(devices, settings={1: {"max_on": 60}})
    await daemon.start()
    await running(daemon, tank)
    inlet, drain, dimmer = tank.channels
    real = valves.set

    def lost(self, channel, state=None, amount=None, duration=None):
        real(self, channel, state, amount, duration)
        raise ModuleError("The plug didn't answer")

    monkeypatch.setattr(valves, "set", lost)
    for number, channel in enumerate((inlet, drain, dimmer)):
        with pytest.raises(ModuleError, match="didn't answer"):
            await daemon.switch(channel.id, "on", duration=30)
        assert valves.hardware[number] and state_of(daemon, tank, number).state == "unknown"
        assert daemon._channel_state(channel.id) is None
    monkeypatch.setattr(valves, "set", real)
    # Neither its time nor its longest time on would end it: it's switched off
    await eventually(lambda: not any(valves.hardware.values()))
    await eventually(lambda: daemon.status_of(tank.id).state == "running")
    off = state_of(daemon, tank)
    assert (off.state, off.by, off.until) == ("off", outputs.NOT_KNOWN, None)
    assert await recorded(daemon, tank) == [0.0, -1.0, 0.0]
    # One that was on already is still on, with the time it had
    await daemon.switch(inlet.id, "on", duration=30)
    until = state_of(daemon, tank).until
    monkeypatch.setattr(valves, "set", lost)
    with pytest.raises(ModuleError):
        await daemon.switch(inlet.id, "on", duration=60)
    still = state_of(daemon, tank)
    assert (still.state, still.until, still.overdue) == ("on", until, 0)
    monkeypatch.setattr(valves, "set", real)


async def test_an_off_a_user_asked_for_is_tried_again_too(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    valves.fail = ModuleError("The relay board doesn't answer")
    with pytest.raises(ModuleError):
        await daemon.switch(tank.channels[0].id, "off", by="the user kyle")
    assert state_of(daemon, tank).overdue and state_of(daemon, tank).state == "on"
    valves.fail = None
    await eventually(lambda: valves.hardware[0] is False)
    await eventually(lambda: state_of(daemon, tank).state == "off")
    assert state_of(daemon, tank).by == "the user kyle"


async def test_the_tries_go_on_when_the_output_is_started_again(daemon, devices, valves, monkeypatch, caplog):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.02)
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.05)
    tank = add(devices, settings={0: {"max_on": 60}})
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    real, stuck, tries, go_on = valves.set, True, [], threading.Event()
    go_on.set()

    def sticks(self, channel, state=None, amount=None, duration=None):
        if channel == 0:
            tries.append(state)
            if stuck and state == "off":
                go_on.wait(5)
                return
        real(self, channel, state, amount, duration)

    monkeypatch.setattr(valves, "set", sticks)
    await daemon.switch(inlet.id, "on", duration=0.05)
    await eventually(lambda: state_of(daemon, tank).overdue >= 6)
    # Said once, not at every try, and it's in error all the time
    assert caplog.text.count("Asked off, and it reports on") == 2 and daemon.status_of(tank.id).state == "error"
    # A limit that's changed doesn't end them
    devices.update_channel(inlet.id, settings={"max_on": 30})
    await daemon.reload(tank.id)
    await eventually(lambda: state_of(daemon, tank).overdue)
    # Nor does one that's changed in the middle of a try: it's started again, and carries on
    before = daemon._runners[tank.id]
    go_on.clear()
    await eventually(lambda: before.stuck)
    devices.update_channel(inlet.id, settings={"max_on": 40})
    reloading = asyncio.create_task(daemon.reload(tank.id))
    await eventually(lambda: daemon._runners.get(tank.id) is not before)
    go_on.set()
    await reloading
    tries.clear()
    await eventually(lambda: len(tries) >= 3)
    assert set(tries) == {"off"} and state_of(daemon, tank).overdue
    # A setting of its module: it's started again
    before = daemon._runners[tank.id]
    devices.update(tank.id, options={"address": "2"})
    await daemon.reload(tank.id)
    await eventually(lambda: daemon._runners[tank.id] is not before)
    tries.clear()
    await eventually(lambda: len(tries) >= 3)
    assert set(tries) == {"off"} and state_of(daemon, tank).overdue
    assert daemon.status_of(tank.id).state == "error"
    stuck = False
    await eventually(lambda: valves.hardware[0] is False)
    await eventually(lambda: daemon.status_of(tank.id).state == "running")


async def test_a_switch_that_has_begun_is_finished_when_whoever_asked_gives_up(daemon, devices, valves):
    tank, other = add(devices), add(devices, "Other")
    inlet, partner = tank.channels[0], other.channels[0]
    never_together(devices, inlet, partner)
    await daemon.start()
    await running(daemon, tank)
    await running(daemon, other)
    valves.delay = 0.2
    try:
        begun = asyncio.create_task(daemon.switch(inlet.id, "on"))
        waits = asyncio.create_task(daemon.switch(tank.channels[1].id, "on"))
        await asyncio.sleep(0.05)
        begun.cancel()
        waits.cancel()
        await asyncio.gather(begun, waits, return_exceptions=True)
        with pytest.raises(Refused, match="never on together"):
            await daemon.switch(partner.id, "on")
        await eventually(lambda: state_of(daemon, tank).state == "on")
        await asyncio.sleep(0.3)
    finally:
        valves.delay = 0
    # One that was still waiting for its turn isn't done
    assert not valves.hardware[1] and state_of(daemon, tank, 1).state == "off"


async def test_a_channel_that_starts_as_on_is_tried_until_it_is(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "START_AGAIN", 0.05)
    other = add(devices, "Other")
    tank = add(devices, settings={0: {"default": "on"}})
    never_together(devices, tank.channels[0], other.channels[0])
    real, asked = valves.set, []

    def fails_twice(self, channel, state=None, amount=None, duration=None):
        if state == "on":
            asked.append(channel)
            if len(asked) < 3:
                raise ModuleError("The plug didn't answer")
        real(self, channel, state, amount, duration)

    monkeypatch.setattr(valves, "set", fails_twice)
    # Blocked at first, as the other one isn't known yet
    runner_blocked = type(daemon)._blocked
    first = []

    def blocked(self, channel):
        if channel.device_id == tank.id and not first:
            first.append(channel)
            return Refused("not known yet", passes=True)
        return runner_blocked(self, channel)

    monkeypatch.setattr(type(daemon), "_blocked", blocked)
    await daemon.start()
    await eventually(lambda: state_of(daemon, tank).state == "on" and daemon.status_of(tank.id).state == "running")
    assert asked == [0, 0, 0]


async def restarted(daemon, devices, device, address):
    """Save an option of the module, so the Output is started again."""
    before = daemon._runners[device.id]
    devices.update(device.id, options={"address": address})
    await daemon.reload(device.id)
    await eventually(lambda: daemon._runners[device.id] is not before)


async def test_a_hold_stays_while_its_off_is_tried_through_a_restart(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    await daemon.switch(inlet.id, "on")
    real, stuck = valves.set, True

    def sticks(self, channel, state=None, amount=None, duration=None):
        if channel != 0 or not stuck:
            real(self, channel, state, amount, duration)

    monkeypatch.setattr(valves, "set", sticks)
    await daemon.hold(inlet.id, "off", by="the user kyle")
    assert state_of(daemon, tank).overdue
    await restarted(daemon, devices, tank, "2")
    stuck = False
    await eventually(lambda: valves.hardware[0] is False)
    assert (state_of(daemon, tank).hold, state_of(daemon, tank).hold_by) == ("off", "the user kyle")
    with pytest.raises(Refused, match="is held off by the user kyle"):
        await daemon.switch(inlet.id, "on")


async def test_an_off_at_the_start_that_the_hardware_didnt_do_is_tried_again(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    tank = add(devices)
    valves.hardware[0] = True
    real, tries = valves.set, []

    def sticks(self, channel, state=None, amount=None, duration=None):
        if channel == 0:
            tries.append(state)
            if len(tries) < 4:
                return
        real(self, channel, state, amount, duration)

    monkeypatch.setattr(valves, "set", sticks)
    await daemon.start()
    await eventually(lambda: len(tries) == 2)
    status = daemon.status_of(tank.id)
    assert status.state == "error" and "should be off and isn't" in status.message
    await eventually(lambda: daemon.status_of(tank.id).state == "running")
    assert tries == ["off"] * 4 and state_of(daemon, tank).by == "startup"


async def test_a_look_that_says_its_off_ends_the_tries_and_is_recorded(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 60.0)
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    runner = daemon._runners[tank.id]
    valves.fail = ModuleError("The plug didn't answer")
    try:
        with pytest.raises(ModuleError):
            await daemon.switch(tank.channels[0].id, "on")
        assert state_of(daemon, tank).state == "unknown"
        async with runner._turns.turn(0):
            await runner._look(runner.channels[0])
        known = state_of(daemon, tank)
        assert (known.state, known.overdue, known.problem) == ("off", 0, "")
        assert daemon.status_of(tank.id).state == "running"
        assert await recorded(daemon, tank) == [0.0, -1.0, 0.0]
        # Off again on one that's off: it isn't said to be on
        with pytest.raises(ModuleError):
            await daemon.switch(tank.channels[0].id, "off")
        assert daemon.status_of(tank.id).message == "Inlet: couldn't be switched off: The plug didn't answer"
    finally:
        valves.fail = None


async def test_what_should_be_off_goes_off_however_often_the_new_start_fails(
    daemon, devices, valves, monkeypatch, caplog
):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    tank = add(devices, settings={0: {"default": "on"}, 1: {"default": "off"}})
    await daemon.start()
    await running(daemon, tank)
    inlet, drain, dimmer = tank.channels
    await daemon.switch(drain.id, "on")
    # Its time is over while the device can't be reached
    await daemon.switch(dimmer.id, amount=40, duration=0.3)
    await daemon.switch(inlet.id, "on", duration=0.1)
    valves.fail = ModuleError("The relay board doesn't answer")
    during = []
    teardown = valves.teardown

    def slow_teardown(self):
        during.append(len(valves.calls))
        time.sleep(0.1)
        teardown(self)

    monkeypatch.setattr(valves, "teardown", slow_teardown)
    try:
        await eventually(lambda: state_of(daemon, tank).overdue)
        before = daemon._runners[tank.id]
        devices.update(tank.id, options={"address": "2"})
        await daemon.reload(tank.id)
        runner = daemon._runners[tank.id]
        assert runner is not before
        runner._retry_interval = 0.2
        await eventually(lambda: runner.status.errors >= 2)
        # Started again once more while it can't be reached: still known
        devices.update(tank.id, options={"address": "3"})
        await daemon.reload(tank.id)
        runner = daemon._runners[tank.id]
        runner._retry_interval = 0.2
        await eventually(lambda: runner.status.errors >= 1)
    finally:
        valves.fail = None
    await eventually(lambda: daemon.status_of(tank.id).state == "running")
    await eventually(lambda: valves.hardware[0] is False and not valves.hardware[2])
    # What was to stay on is on
    assert state_of(daemon, tank).state == "off" and state_of(daemon, tank, 1).state == "on"
    assert "still busy with its last call" not in caplog.text


async def test_a_hold_released_while_the_output_cant_start_stays_released(daemon, devices, valves):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    await daemon.hold(inlet.id, "off", by="the user kyle")
    valves.fail = ModuleError("The relay board doesn't answer")
    try:
        await restarted(daemon, devices, tank, "2")
        runner = daemon._runners[tank.id]
        runner._retry_interval = 0.1
        await eventually(lambda: runner.status.errors >= 1)
        await daemon.hold(inlet.id, None, by="the user kyle")
    finally:
        valves.fail = None
    await eventually(lambda: daemon.status_of(tank.id).state == "running")
    assert state_of(daemon, tank).hold is None
    await daemon.switch(inlet.id, "on")


async def test_a_hold_on_isnt_left_over_from_a_start_that_failed(daemon, devices, valves, monkeypatch):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet, drain, _ = tank.channels
    await daemon.hold(inlet.id, "on", by="the user kyle")
    await daemon.switch(drain.id, "on")
    real, failing = valves.set, True

    def second_fails(self, channel, state=None, amount=None, duration=None):
        if channel == 1 and failing:
            raise ModuleError("The relay board doesn't answer")
        real(self, channel, state, amount, duration)

    monkeypatch.setattr(valves, "set", second_fails)
    await restarted(daemon, devices, tank, "2")
    runner = daemon._runners[tank.id]
    runner._retry_interval = 0.1
    await eventually(lambda: runner.status.errors >= 1)
    # The next try is too late to carry on as it was
    monkeypatch.setattr(outputs, "RESUME_WITHIN", 0.0)
    failing = False
    await eventually(lambda: daemon.status_of(tank.id).state == "running")
    assert (state_of(daemon, tank).state, state_of(daemon, tank).hold) == ("off", None)
    await daemon.switch(inlet.id, "on")
