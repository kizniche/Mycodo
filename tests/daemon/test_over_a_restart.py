# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""What becomes of an output while Mycodo is stopped, and when it runs again: one that's on for a time goes off all
the same, and one that a user keeps off isn't switched on."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.daemon import Daemon, outputs
from mycodo.daemon.context import SavedState
from mycodo.module import ModuleError

from ..helpers import eventually
from .test_linked import link, linked  # noqa: F401
from .test_outputs import add, daemon, running, sets, state_of, valves  # noqa: F401
from .test_sharing import at, wanted

pytestmark = pytest.mark.anyio

LEFT = {"default": "keep", "shutdown": "keep"}
KYLE = "the user kyle"


@pytest.fixture
async def again(database, registry, store):
    """Has Mycodo run again, as often as it's called."""
    made = []

    async def start(*devices):
        one = Daemon(database, registry, store, write_interval=0.02)
        made.append(one)
        await one.start()
        for device in devices:
            await running(one, device)
        return one

    yield start
    for one in made:
        if not one._stopped:
            await one.stop()


def saved(database, device, number=0):
    return SavedState(database, device.id).get(outputs.ENDS_KEY + device.channels[number].id)


async def is_saved(database, device, by="its timer"):
    await eventually(lambda: (saved(database, device) or {}).get("by") == by)
    return saved(database, device)


def pretend(database, device, **changes):
    """As if it had been saved at another time."""
    SavedState(database, device.id)[outputs.ENDS_KEY + device.channels[0].id] = saved(database, device) | changes


def ago(seconds):
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


async def test_on_for_a_time_goes_off_after_a_restart_too(daemon, again, devices, valves, database):
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=0.6, by=KYLE)
    # At once, not when it stops: the power can be cut
    assert 0 < (await is_saved(database, pump))["lasts"] <= 0.6
    await daemon.stop()
    assert valves.hardware[0] is True
    after = await again(pump)
    now = state_of(after, pump)
    assert now.state == "on" and now.until is not None and now.until < datetime.now(UTC) + timedelta(seconds=0.6)
    await eventually(lambda: state_of(after, pump).state == "off")
    assert valves.hardware[0] is False and state_of(after, pump).by == "its timer"
    await eventually(lambda: saved(database, pump) is None)
    # It stays so
    await asyncio.sleep(0.05)
    assert wanted(after, pump)["state"] == "off" and state_of(after, pump).state == "off"


async def test_its_time_was_over_while_mycodo_didnt_run(daemon, again, devices, valves, database):
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, pump)
    await daemon.stop()
    pretend(database, pump, at=ago(100))
    valves.calls.clear()
    after = await again(pump)
    assert sets(valves, 0) == [(0, "off", None, None)] and state_of(after, pump).by == "its timer"
    await eventually(lambda: saved(database, pump) is None)


@pytest.mark.parametrize("over", [False, True])
async def test_one_that_cant_say_what_its_at(daemon, again, devices, valves, database, monkeypatch, over):
    monkeypatch.setattr(valves, "reads", False)
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, pump)
    await daemon.stop()
    pretend(database, pump, at=ago(100 if over else 59.6))
    valves.calls.clear()
    after = await again(pump)
    if not over:
        assert sets(valves, 0) == [] and state_of(after, pump).state == "unknown"
        # It's found out meanwhile
        monkeypatch.setattr(valves, "reads", True)
        await after._runners[pump.id]._look_at_each()
        assert state_of(after, pump).state == "on" and state_of(after, pump).until is not None
    await eventually(lambda: sets(valves, 0) == [(0, "off", None, None)])
    assert state_of(after, pump).state == "off"


async def test_it_goes_on_ending_through_several_restarts(daemon, again, devices, valves, database, monkeypatch):
    """Also through one that fails at first."""
    monkeypatch.setattr(outputs, "RETRY_INTERVAL", 0.05)
    pump = add(devices, "Pump", settings={0: LEFT, 1: {"default": "on"}})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, pump)
    await daemon.stop()
    after = await again(pump)
    first = state_of(after, pump).until
    # Its module's settings are saved: it's started again meanwhile
    devices.update(pump.id, options={"address": "2"})
    await after.reload(pump.id)
    await running(after, pump)
    assert abs(state_of(after, pump).until - first) < timedelta(seconds=1)
    await after.stop()
    pretend(database, pump, at=ago(59.4), lasts=60)
    last = await again(pump)
    assert state_of(last, pump).state == "on"
    await eventually(lambda: state_of(last, pump).state == "off")


async def test_what_ends_by_itself_or_not_any_more(daemon, devices, valves, database):
    pump = add(devices, "Pump", settings={0: LEFT | {"max_on": 50}, 1: {"default": "off"}})
    inlet = pump.channels[0].id
    await daemon.start()
    await running(daemon, pump)
    # The longest time on
    await daemon.switch(inlet, "on", by=KYLE)
    assert 40 < (await is_saved(database, pump, "its longest time on"))["lasts"] <= 50
    # A shorter one
    await daemon.switch(inlet, "on", duration=5, by=KYLE)
    assert (await is_saved(database, pump))["lasts"] <= 5
    await daemon.switch(inlet, "off", by=KYLE)
    await eventually(lambda: saved(database, pump) is None)
    # On until something switches it
    devices.update_channel(inlet, settings=LEFT | {"max_on": 0})
    await daemon.reload(pump.id)
    await daemon.switch(inlet, "on", duration=5, by=KYLE)
    await is_saved(database, pump)
    await daemon.switch(inlet, "on", by=KYLE)
    await eventually(lambda: saved(database, pump) is None)
    # One that starts as off, or as on, does that
    await daemon.switch(pump.channels[1].id, "on", duration=5, by=KYLE)
    await asyncio.sleep(0.1)
    assert saved(database, pump, 1) is None
    # Until its settings say that it's left as it is
    devices.update_channel(pump.channels[1].id, settings=LEFT)
    await daemon.reload(pump.id)
    await eventually(lambda: saved(database, pump, 1) is not None)


async def test_what_an_action_or_an_override_has_on_for_a_time(daemon, again, devices, valves, database):
    pump = add(devices, "Pump", settings={0: LEFT})
    inlet = pump.channels[0].id
    await daemon.start()
    await running(daemon, pump)
    daemon.sharing.ask(inlet, "s", "Watering", True, lasts=60, action=True)
    await at(daemon, pump, "on", "Watering")
    assert 50 < (await is_saved(database, pump))["lasts"] <= 60
    daemon.sharing.leave("s")
    await daemon.override(inlet, "on", by=KYLE, duration=30)
    await eventually(lambda: (saved(database, pump) or {"lasts": 99})["lasts"] <= 30)
    await daemon.stop()
    pretend(database, pump, at=ago(29.6), lasts=30)
    after = await again(pump)
    assert state_of(after, pump).state == "on"
    await eventually(lambda: state_of(after, pump).state == "off")


async def test_a_function_that_wants_it_on_comes_before_what_was_left_of_a_time(
    daemon, again, devices, valves, database
):
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, pump)
    await daemon.stop()
    pretend(database, pump, at=ago(59.6), lasts=60)
    after = await again(pump)
    after.sharing.control(pump.channels[0].id, "h", "Humidity")
    after.sharing.ask(pump.channels[0].id, "h", "Humidity", True, holds=True)
    await at(after, pump, "on", "Humidity")
    valves.calls.clear()
    await asyncio.sleep(0.6)
    assert (0, "off", None, None) not in sets(valves, 0) and state_of(after, pump).state == "on"
    await eventually(lambda: saved(database, pump) is None)


async def test_the_clock_isnt_right_yet(daemon, again, devices, valves, database, monkeypatch):
    """A Pi without a battery doesn't know how long it was off until it has asked a time server."""
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, pump)
    await daemon.stop()
    pretend(database, pump, at=ago(100), lasts=60)
    kept, right = saved(database, pump), False
    monkeypatch.setattr(outputs.DeviceContext, "clock_right", property(lambda self: right))
    after = await again(pump)
    # All of it at the most
    assert state_of(after, pump).state == "on"
    assert state_of(after, pump).until > datetime.now(UTC) + timedelta(seconds=50)
    assert saved(database, pump) == kept
    right = True
    after._runners[pump.id].clock_was_moved(0.0, False)
    await eventually(lambda: state_of(after, pump).state == "off")
    await eventually(lambda: saved(database, pump) is None)


async def test_an_end_that_was_saved_by_a_wrong_clock(daemon, devices, valves, database, monkeypatch):
    right = False
    monkeypatch.setattr(outputs.DeviceContext, "clock_right", property(lambda self: right))
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=60, by=KYLE)
    assert (await is_saved(database, pump))["clock"] is False
    right = True
    daemon._runners[pump.id].clock_was_moved(3600.0, False)
    await eventually(lambda: saved(database, pump)["clock"] is True)


async def test_an_off_that_fails_after_the_restart_is_tried_again(daemon, again, devices, valves, database):
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=0.5, by=KYLE)
    await is_saved(database, pump)
    await daemon.stop()
    after = await again(pump)
    valves.fail = ModuleError("The broker is gone")
    await eventually(lambda: state_of(after, pump).overdue)
    # Stopped before it worked: the next one still knows
    assert saved(database, pump) is not None
    await after.stop()
    valves.fail = None
    valves.calls.clear()
    last = await again(pump)
    assert sets(valves, 0) == [(0, "off", None, None)] and state_of(last, pump).state == "off"


@pytest.mark.parametrize("over", [False, True])
async def test_linked_outputs_that_are_on_for_a_time(daemon, again, devices, valves, database, linked, over):
    valves.hardware = {0: False, 1: False}
    tank = add(devices, "Tank", settings={0: LEFT, 1: LEFT})
    both = link(devices, *tank.channels[:2])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, both)
    await daemon.stop()
    assert valves.hardware[0] is True and valves.hardware[1] is True
    pretend(database, both, at=ago(100 if over else 59), lasts=60)
    after = await again(tank)
    if not over:
        await eventually(lambda: state_of(after, both).state == "on" and state_of(after, both).until is not None)
    await eventually(lambda: valves.hardware[0] is False and valves.hardware[1] is False)
    await eventually(lambda: saved(database, both) is None)


async def test_linked_outputs_that_start_before_what_they_switch(
    daemon, again, devices, valves, database, linked, monkeypatch
):
    """And one of them doesn't come up at all."""
    valves.hardware = {0: False, 1: False}
    tank = add(devices, "Tank", settings={0: LEFT, 1: LEFT})
    other = add(devices, "Other", settings={0: LEFT})
    both = link(devices, *tank.channels[:2], other.channels[0])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, both)
    await daemon.stop()
    pretend(database, both, at=ago(100), lasts=60)
    devices.move(both.id, after=None)
    slow, begin = asyncio.Event(), outputs.OutputRunner._set_up

    async def set_up(self):
        if self.device.id == tank.id:
            await slow.wait()
        if self.device.id == other.id:
            raise ModuleError("It isn't there")
        await begin(self)

    monkeypatch.setattr(outputs.OutputRunner, "_set_up", set_up)
    after = await again()
    await eventually(lambda: other.id in after._runners and after._runners[other.id].status.state == "error")
    await asyncio.sleep(0.05)
    # Nothing is said of it yet, and the end isn't forgotten
    assert state_of(after, both).state == "unknown" and saved(database, both) is not None
    slow.set()
    await eventually(lambda: valves.hardware[0] is False and valves.hardware[1] is False)
    await eventually(lambda: saved(database, both) is None)
    assert state_of(after, both).state == "off"


async def test_linked_outputs_that_are_deactivated_meanwhile(daemon, devices, valves, database, linked):
    """Activated again later, that switches nothing."""
    valves.hardware = {0: False, 1: False}
    tank = add(devices, "Tank", settings={0: LEFT, 1: LEFT})
    both = link(devices, *tank.channels[:2], settings={"shutdown": "keep"})
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, both)
    devices.update(both.id, enabled=False)
    await daemon.reload(both.id)
    await eventually(lambda: saved(database, both) is None)
    assert state_of(daemon, tank).state == "on"


# Kept off


@pytest.mark.parametrize("how", ["hold", "override"])
@pytest.mark.parametrize("badly", [False, True])
async def test_what_a_user_keeps_off_isnt_switched_on_by_a_stop(
    daemon, devices, valves, database, registry, store, how, badly
):
    tank = add(devices, "Tank", settings={number: {"shutdown": "on"} for number in (0, 1)} | {2: {"shutdown": 40}})
    await daemon.start()
    await running(daemon, tank)
    for channel in (tank.channels[0], tank.channels[2]):
        if how == "hold":
            await daemon.hold(channel.id, "off", by=KYLE)
        else:
            await daemon.override(channel.id, "off", by=KYLE)
    valves.calls.clear()
    await daemon.stop()
    expected = [(0, "off", None, None), (1, "on", None, None), (2, "off", 0.0, None)]
    if badly:
        # A daemon that ended without doing it: the same
        daemon._running_file.touch()
        valves.calls.clear()
        assert await Daemon(database, registry, store, running_file=daemon._running_file).stop_outputs()
    assert sorted(sets(valves), key=lambda one: one[0]) == expected


@pytest.mark.parametrize("how", ["hold", "override"])
@pytest.mark.parametrize("badly", [False, True])
async def test_what_a_linked_output_keeps_off(daemon, devices, valves, database, registry, store, linked, how, badly):
    """An inverted one isn't kept from anything."""
    tank = add(devices, "Tank", settings={0: {"shutdown": "on"}, 1: {"shutdown": "on", "default": "on"}})
    both = link(devices, *tank.channels[:2], invert=(1,))
    await daemon.start()
    await at(daemon, both, "off")
    if how == "hold":
        await daemon.hold(both.channels[0].id, "off", by=KYLE)
    else:
        await daemon.override(both.channels[0].id, "off", by=KYLE)
    await eventually(lambda: [state_of(daemon, tank, number).state for number in (0, 1)] == ["off", "on"])
    await daemon.stop()
    if badly:
        daemon._running_file.touch()
        assert await Daemon(database, registry, store, running_file=daemon._running_file).stop_outputs()
    assert valves.hardware[0] is False and valves.hardware[1] is True


async def test_an_output_that_was_released_stops_as_its_set_to(daemon, devices, valves):
    tank = add(devices, "Tank", settings={0: {"shutdown": "on"}})
    await daemon.start()
    await running(daemon, tank)
    await daemon.hold(tank.channels[0].id, "off", by=KYLE)
    await daemon.hold(tank.channels[0].id, None, by=KYLE)
    await daemon.stop()
    assert valves.hardware[0] is True
