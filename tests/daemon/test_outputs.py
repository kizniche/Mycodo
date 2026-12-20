"""Outputs in the daemon: what a channel starts and stops as, timers, limits, holds, and the record."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from mycodo.daemon.api import create_app
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.outputs import UNKNOWN, Refused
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
    loaded = registry.add_file(write_module(VALVES, "valves.py"))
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


def add(devices, name="Tank", settings=None, enabled=True):
    """An Output of the test module, with Mycodo's own settings for its channels by channel number."""
    device = devices.add("output", "valves", name=name)
    for number, changes in (settings or {}).items():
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
    tank = add(devices, settings={1: {"startup": "on"}, 2: {"startup": 40}})
    caplog.set_level(logging.INFO, logger="mycodo.device")
    events = daemon.subscribe()
    await daemon.start()
    await running(daemon, tank)
    # Each channel is set to what it starts as, and that's what's recorded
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
    devices.update_channel(heat.id, settings={"interlock": [cool.id], "interlock_wait": 0.2})
    await daemon.start()
    await running(daemon, tank)
    await running(daemon, other)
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
        async with runner._lock:
            await runner._look(runner.channels[0])
        assert (state_of(daemon, tank).state, state_of(daemon, tank).by) == ("off", "outside Mycodo")
        assert (await recorded(daemon, tank))[-2:] == [1.0, 0.0]
        # A module that can't say reports nothing
        valves.reads = False
        assert (await daemon.switch(inlet.id, "on")).reported is None
    finally:
        valves.reads = True
        await daemon.stop()


async def test_a_switch_that_fails_is_the_callers_error_and_the_devices(daemon, devices, valves):
    tank = add(devices)
    await daemon.start()
    await running(daemon, tank)
    inlet = tank.channels[0]
    valves.fail = OSError(5, "Input/output error")
    with pytest.raises(OSError):
        await daemon.switch(inlet.id, "on")
    status = daemon.status_of(tank.id)
    assert (status.state, status.message, status.errors) == ("error", "OSError: [Errno 5] Input/output error", 1)
    # It isn't taken to be on, and it isn't recorded as on
    assert (state_of(daemon, tank).state, state_of(daemon, tank).problem) == (
        "off",
        "OSError: [Errno 5] Input/output error",
    )
    assert await recorded(daemon, tank) == [0.0]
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
    tank = add(devices, settings={0: {"startup": "last"}, 1: {"startup": "last"}, 2: {"startup": "last"}})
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
        # They start as they were
        assert [state_of(daemon, tank, number).state for number in (0, 1, 2)] == ["on", "off", "on"]
        assert state_of(daemon, tank, 2).amount == 30.0
        await daemon.writer.flush()
        inlet = await store.range(ids[0], LONG_AGO, FAR_AHEAD)
        # What was on isn't known from when the daemon was last seen running until now
        assert [point.value for point in inlet] == [1.0, UNKNOWN, 1.0]
        assert abs((inlet[1].time - last_seen).total_seconds()) < 1
        assert [point.value for point in await store.range(ids[1], LONG_AGO, FAR_AHEAD)] == [0.0, 0.0]
        assert [point.value for point in await store.range(ids[2], LONG_AGO, FAR_AHEAD)] == [30.0, UNKNOWN, 30.0]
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
    devices.update_channel(inlet.id, name="Fill", settings={"max_on": 0.2})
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
    registry.add_file(write_module(OPENER, "opener.py"))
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
    await eventually(lambda: daemon.status_of(opener.id).state == "error")
    assert daemon.status_of(opener.id).message == "There's no such channel of an Output that's running"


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
    tank = add(devices, settings={0: {"startup": "on"}, 1: {"shutdown": "keep"}, 2: {"shutdown": 10}})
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
    devices.update_channel(heat.id, settings={"interlock": [cool.id]})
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


async def test_both_never_on_together_starting_on_at_once(database, registry, store, devices, slow, tmp_path):
    heater = add(devices, "Heater", settings={0: {"startup": "on"}})
    cooler = add(devices, "Cooler", settings={0: {"startup": "on"}})
    devices.update_channel(heater.channels[0].id, settings={"interlock": [cooler.channels[0].id]})
    daemon = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    await daemon.start()
    try:
        await running(daemon, heater)
        await running(daemon, cooler)
        assert sorted([state_of(daemon, heater).state, state_of(daemon, cooler).state]) == ["off", "on"]
    finally:
        await daemon.stop()


async def test_as_it_was_is_what_it_was_set_to_before_it_stopped(database, registry, store, devices, valves, tmp_path):
    tank = add(devices, settings={number: {"startup": "last", "shutdown": "off"} for number in (0, 1, 2)})

    def a_daemon():
        return Daemon(
            database,
            registry,
            store,
            pending_file=tmp_path / "pending.jsonl",
            write_interval=0.02,
            running_file=tmp_path / "running",
        )

    daemon = a_daemon()
    await daemon.start()
    await running(daemon, tank)
    inlet, drain, dimmer = tank.channels
    await daemon.switch(inlet.id, "on")
    await daemon.switch(dimmer.id, amount=35)
    # Stopped: each channel is set to what it stops as, and that isn't what "as it was" means
    await daemon.stop()
    assert sets(valves, 0)[-1] == (0, "off", None, None)
    daemon = a_daemon()
    await daemon.start()
    try:
        await running(daemon, tank)
        assert [state_of(daemon, tank, number).state for number in (0, 1, 2)] == ["on", "off", "on"]
        assert state_of(daemon, tank, 2).amount == 35.0
        # Started again while the daemon runs (a module option changed): what the user set since counts
        await daemon.switch(inlet.id, "off", by="the user kyle")
        devices.update(tank.id, options={"address": "2"})
        await daemon.reload(tank.id)
        await running(daemon, tank)
        assert [state_of(daemon, tank, number).state for number in (0, 1, 2)] == ["off", "off", "on"]
    finally:
        await daemon.stop()


async def test_an_output_started_again_while_the_daemon_runs_resumes(daemon, devices, valves):
    # Its channels start as they were, whatever they're set to start as
    tank = add(devices, settings={0: {"startup": "off"}})
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    devices.update(tank.id, options={"address": "2"})
    await daemon.reload(tank.id)
    await running(daemon, tank)
    assert state_of(daemon, tank).state == "on"


async def test_after_a_crash_as_it_was_is_what_the_store_has(database, registry, store, devices, valves, tmp_path):
    tank = add(devices, settings={0: {"startup": "last"}})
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

    daemon = a_daemon()
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    await daemon.stop()
    # Off since that stop, and then the daemon ended without stopping: the store's record is the newer
    await store.write([Point(tank.measurements[0].id, datetime.now(UTC), 0.0)])
    running_file.touch()
    daemon = a_daemon()
    await daemon.start()
    try:
        await running(daemon, tank)
        assert state_of(daemon, tank).state == "off"
    finally:
        await daemon.stop()
    # The recovery saves what the store had before it switched them, for the start after it
    await store.write([Point(tank.measurements[0].id, datetime.now(UTC) + timedelta(seconds=1), 1.0)])
    running_file.touch()
    assert await a_daemon().stop_outputs() is True
    daemon = a_daemon()
    await daemon.start()
    try:
        await running(daemon, tank)
        assert state_of(daemon, tank).state == "on"
    finally:
        await daemon.stop()


async def test_a_held_channel_that_cant_go_on_at_the_start_starts_off(
    database, registry, store, devices, valves, tmp_path
):
    heater = add(devices, "Heater")
    cooler = add(devices, "Cooler", settings={0: {"startup": "on"}})
    devices.update_channel(heater.channels[0].id, settings={"interlock": [cooler.channels[0].id]})

    def a_daemon():
        return Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)

    daemon = a_daemon()
    await daemon.start()
    await running(daemon, heater)
    await running(daemon, cooler)
    await daemon.switch(cooler.channels[0].id, "off")
    await daemon.hold(heater.channels[0].id, "on", by="the user kyle")
    await daemon.stop()
    # The cooler starts on first: the heater can't be held on, so it starts off, not held, and its Output runs
    devices.update(heater.id, enabled=False)
    devices.update(heater.id, enabled=True)
    daemon = a_daemon()
    await daemon.start()
    try:
        await running(daemon, cooler)
        await running(daemon, heater)
        assert (state_of(daemon, heater).state, state_of(daemon, heater).hold) in (("off", None), ("on", "on"))
        assert [state_of(daemon, heater).state, state_of(daemon, cooler).state].count("on") == 1
        assert daemon.status_of(heater.id).state == "running"
    finally:
        await daemon.stop()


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


async def test_a_longest_time_on_taken_away_while_on(daemon, devices, valves):
    tank = add(devices, settings={0: {"max_on": 0.2}})
    await daemon.start()
    await running(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on")
    assert state_of(daemon, tank).until is not None
    devices.update_channel(tank.channels[0].id, settings={"max_on": 0})
    await daemon.reload(tank.id)
    await asyncio.sleep(0.35)
    assert (state_of(daemon, tank).state, state_of(daemon, tank).until) == ("on", None)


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
