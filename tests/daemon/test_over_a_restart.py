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
    await daemon.switch(pump.channels[0].id, "on", duration=3, by=KYLE)
    # At once, not when it stops: the power can be cut
    assert 0 < (await is_saved(database, pump))["lasts"] <= 3.01
    await daemon.stop()
    assert valves.hardware[0] is True
    after = await again(pump)
    now = state_of(after, pump)
    assert now.state == "on" and now.until is not None and now.until < datetime.now(UTC) + timedelta(seconds=3)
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
    pretend(database, pump, at=ago(100 if over else NEARLY))
    valves.calls.clear()
    after = await again(pump)
    if not over:
        assert sets(valves, 0) == [] and state_of(after, pump).state == "unknown"
        # It's found out meanwhile
        monkeypatch.setattr(valves, "reads", True)
        await after._runners[pump.id]._look_at_each()
        assert state_of(after, pump).state == "on" and state_of(after, pump).until is not None
    await eventually(lambda: sets(valves, 0) == [(0, "off", None, None)])
    await eventually(lambda: state_of(after, pump).state == "off")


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
    pretend(database, pump, at=ago(NEARLY), lasts=60)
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
    pretend(database, pump, at=ago(27), lasts=30)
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
    pretend(database, pump, at=ago(NEARLY), lasts=60)
    after = await again(pump)
    after.sharing.control(pump.channels[0].id, "h", "Humidity")
    after.sharing.ask(pump.channels[0].id, "h", "Humidity", True, holds=True)
    await at(after, pump, "on", "Humidity")
    valves.calls.clear()
    await asyncio.sleep(60.1 - NEARLY)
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


# Linked outputs: each keeps by itself when it goes off


async def linked_on(daemon, devices, valves, database, seconds=60, settings=(LEFT, LEFT), **how):
    """Two outputs that are on for a time by way of one that switches both, once that's saved of each that's left."""
    valves.hardware = {0: False, 1: False}
    tank = add(devices, "Tank", settings=dict(enumerate(settings)))
    both = link(devices, *tank.channels[:2], **how)
    await daemon.start()
    await running(daemon, tank)
    await running(daemon, both)
    await daemon.switch(both.channels[0].id, "on", duration=seconds, by=KYLE)
    for number, each in enumerate(settings):
        if each.get("default") == "keep" and not (number == 1 and how.get("invert")):
            await eventually(lambda number=number: saved(database, tank, number) is not None)
    return tank, both


# Of a minute, what's over by the time Mycodo runs again: a slow computer has the rest to start it in
NEARLY = 57


def was_saved(database, device, seconds, lasts=60, numbers=(0, 1)):
    for number in numbers:
        kept = SavedState(database, device.id)
        key = outputs.ENDS_KEY + device.channels[number].id
        kept[key] = kept[key] | {"at": ago(seconds), "lasts": lasts}


@pytest.mark.parametrize("over", [False, True])
@pytest.mark.parametrize("reads", [False, True])
async def test_linked_outputs_that_are_on_for_a_time(
    daemon, again, devices, valves, database, linked, monkeypatch, over, reads
):
    """Also those that can't say what they're at."""
    tank, both = await linked_on(daemon, devices, valves, database)
    monkeypatch.setattr(valves, "reads", reads)
    await daemon.stop()
    assert valves.hardware[0] is True and valves.hardware[1] is True
    was_saved(database, tank, 100 if over else NEARLY)
    after = await again(tank)
    if not over:
        assert state_of(after, tank).until is not None and valves.hardware[0] is True
    await eventually(lambda: valves.hardware[0] is False and valves.hardware[1] is False)
    await at(after, both, "off")
    await eventually(lambda: saved(database, tank) is None and saved(database, tank, 1) is None)
    # It stays so
    await asyncio.sleep(0.1)
    assert valves.hardware[0] is False and valves.hardware[1] is False


async def test_what_was_switched_by_itself_meanwhile(daemon, again, devices, valves, database, linked, monkeypatch):
    """One of them that a user switched off stays off, also when the clock is only right later."""
    tank, both = await linked_on(daemon, devices, valves, database)
    await daemon.switch(tank.channels[1].id, "off", by=KYLE)
    await eventually(lambda: saved(database, tank, 1) is None)
    assert saved(database, tank) is not None
    await daemon.stop()
    was_saved(database, tank, 30, numbers=(0,))
    right = False
    monkeypatch.setattr(outputs.DeviceContext, "clock_right", property(lambda self: right))
    after = await again(tank)
    await at(after, both, "on")
    valves.calls.clear()
    right = True
    for runner in after._runners.values():
        runner.clock_was_moved(0.0, False)
    await asyncio.sleep(0.1)
    assert sets(valves) == []
    left = (state_of(after, tank).until - datetime.now(UTC)).total_seconds()
    assert 25 < left <= 30


async def test_one_that_comes_later(daemon, again, devices, valves, database, linked, monkeypatch):
    """A plug on Wi-Fi after a power cut: the router takes longer than the Pi."""
    tank, both = await linked_on(daemon, devices, valves, database)
    await daemon.stop()
    was_saved(database, tank, 100)
    monkeypatch.setattr(outputs, "RETRY_INTERVAL", 0.05)
    there, begin, made = False, outputs.OutputRunner._set_up, outputs.OutputRunner.__init__

    async def set_up(self):
        if self.device.id == tank.id and not there:
            raise ModuleError("It isn't there")
        await begin(self)

    def quick(self, *arguments, **more):
        made(self, *arguments, **more)
        self._retry_interval = 0.05

    monkeypatch.setattr(outputs.OutputRunner, "_set_up", set_up)
    monkeypatch.setattr(outputs.OutputRunner, "__init__", quick)
    after = await again()
    await eventually(lambda: after._runners[tank.id].status.state == "error")
    await asyncio.sleep(0.1)
    assert valves.hardware[0] is True and saved(database, tank) is not None
    there = True
    await eventually(lambda: valves.hardware[0] is False and valves.hardware[1] is False)
    await at(after, both, "off")


@pytest.mark.parametrize("invert", [(), (1,)])
async def test_those_that_have_a_default_state_go_by_that(daemon, again, devices, valves, database, linked, invert):
    settings = ({"default": "on"}, {"default": "off"})
    tank, both = await linked_on(daemon, devices, valves, database, seconds=0.5, settings=settings, invert=invert)
    assert saved(database, tank) is None and saved(database, tank, 1) is None
    await daemon.stop()
    await asyncio.sleep(0.5)
    valves.calls.clear()
    after = await again(tank)
    await asyncio.sleep(0.2)
    assert sets(valves, 0) == [(0, "on", None, None)] and sets(valves, 1) == [(1, "off", None, None)]
    assert state_of(after, both).state == "on"


async def test_an_inverted_one_stays_as_it_was_left(daemon, again, devices, valves, database, linked):
    tank, both = await linked_on(daemon, devices, valves, database, invert=(1,))
    assert valves.hardware[1] is False and saved(database, tank, 1) is None
    await daemon.stop()
    was_saved(database, tank, 100, numbers=(0,))
    await again(tank)
    await eventually(lambda: valves.hardware[0] is False)
    await asyncio.sleep(0.1)
    assert valves.hardware[1] is False


@pytest.mark.parametrize("force", [True, False])
@pytest.mark.parametrize("second", [LEFT, {"default": "on", "shutdown": "keep"}])
async def test_a_function_wants_them_on_after_the_restart(
    daemon, again, devices, valves, database, linked, force, second
):
    """They don't go off at an end from before, also when the linked one is on already and needn't be sent it."""
    tank, both = await linked_on(daemon, devices, valves, database, settings=(LEFT, second))
    devices.update_channel(both.channels[0].id, settings={"force": force})
    await daemon.stop()
    was_saved(database, tank, NEARLY, numbers=(0, 1) if second is LEFT else (0,))
    after = await again(tank)
    after.sharing.control(both.channels[0].id, "h", "Humidity")
    after.sharing.ask(both.channels[0].id, "h", "Humidity", True, holds=True)
    await eventually(lambda: state_of(after, tank).until is None and state_of(after, tank, 1).until is None)
    assert state_of(after, tank).state == "on"
    valves.calls.clear()
    await asyncio.sleep(60.1 - NEARLY)
    assert "off" not in [one[1] for one in sets(valves)] and state_of(after, both).state == "on"
    await eventually(lambda: saved(database, tank) is None and saved(database, tank, 1) is None)


@pytest.mark.parametrize("how", ["deactivated", "taken out", "for good"])
async def test_they_dont_end_with_it_any_more(daemon, devices, valves, database, linked, how):
    tank, both = await linked_on(daemon, devices, valves, database, settings=(LEFT, LEFT))
    devices.update_channel(both.channels[0].id, settings={"shutdown": "keep"})
    await daemon.reload(both.id)
    await running(daemon, both)
    await eventually(lambda: saved(database, tank) is not None)
    if how == "deactivated":
        devices.update(both.id, enabled=False)
        await daemon.reload(both.id)
    elif how == "taken out":
        chosen = devices.get(both.id).options
        devices.update(both.id, options={**chosen, "outputs": chosen["outputs"][:1]})
        await daemon.reload(both.id)
        await running(daemon, both)
    else:
        await daemon.switch(both.channels[0].id, "on", by=KYLE)
    await eventually(lambda: saved(database, tank, 1) is None)
    await eventually(lambda: (saved(database, tank) is None) == (how != "taken out"))
    assert valves.hardware[0] is True and valves.hardware[1] is True


async def test_by_way_of_two(daemon, devices, valves, database, linked):
    tank, both = await linked_on(daemon, devices, valves, database)
    await daemon.switch(both.channels[0].id, "off", by=KYLE)
    await eventually(lambda: saved(database, tank) is None and saved(database, tank, 1) is None)
    outer = link(devices, both.channels[0], name="Outer")
    await daemon.reload(outer.id)
    await running(daemon, outer)
    await daemon.switch(outer.channels[0].id, "on", duration=30, by=KYLE)
    await eventually(lambda: (saved(database, tank) or {"lasts": 0})["lasts"] > 20)


# Other ends


async def test_one_that_a_stop_switches_on(daemon, again, devices, valves, database):
    """It still goes off when its time is over."""
    pump = add(devices, "Pump", settings={0: {"default": "keep", "shutdown": "on"}})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=3, by=KYLE)
    await is_saved(database, pump)
    await daemon.stop()
    assert valves.hardware[0] is True and saved(database, pump) is not None
    after = await again(pump)
    await eventually(lambda: valves.hardware[0] is False)
    await eventually(lambda: state_of(after, pump).state == "off")


async def test_an_off_that_couldnt_be_done_before_the_restart(daemon, again, devices, valves, database):
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", by=KYLE)
    assert saved(database, pump) is None
    valves.fail = ModuleError("The plug doesn't answer")
    with pytest.raises(ModuleError):
        await daemon.switch(pump.channels[0].id, "off", by=KYLE)
    await is_saved(database, pump, KYLE)
    await daemon.stop()
    valves.fail = None
    after = await again(pump)
    await eventually(lambda: valves.hardware[0] is False)
    assert state_of(after, pump).by == KYLE


async def test_a_stop_that_switches_it_off(daemon, again, devices, valves, database, monkeypatch):
    """There's no end any more then. One it couldn't switch off is switched off by the start."""
    pump = add(devices, "Pump", settings={0: {"default": "keep", "shutdown": "off"}})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, pump)
    await daemon.stop()
    assert valves.hardware[0] is False and saved(database, pump) is None
    after = await again(pump)
    await after.switch(pump.channels[0].id, "on", by=KYLE)
    valves.fail = ModuleError("The plug doesn't answer")
    await after.stop()
    valves.fail = None
    assert valves.hardware[0] is True and saved(database, pump)["lasts"] == 0
    last = await again(pump)
    assert valves.hardware[0] is False and state_of(last, pump).state == "off"


async def test_the_longest_time_on_goes_on_counting(daemon, again, devices, valves, database):
    pump = add(devices, "Pump", settings={0: LEFT | {"max_on": 60}})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", by=KYLE)
    await is_saved(database, pump, "its longest time on")
    await daemon.stop()
    pretend(database, pump, at=ago(50), lasts=60)
    after = await again(pump)
    await after.switch(pump.channels[0].id, "on", by=KYLE)
    assert 5 < (state_of(after, pump).until - datetime.now(UTC)).total_seconds() < 11


async def test_nothing_is_sent_to_them_unasked(daemon, again, devices, valves, database, linked):
    """That they're on until then is no request for on."""
    tank, both = await linked_on(daemon, devices, valves, database)
    devices.update_channel(both.channels[0].id, settings={"force": False})
    await daemon.stop()
    was_saved(database, tank, NEARLY)
    valves.calls.clear()
    after = await again(tank)
    await at(after, both, "on")
    await eventually(lambda: valves.hardware[0] is False and valves.hardware[1] is False)
    assert sorted(sets(valves, 0) + sets(valves, 1)) == [(0, "off", None, None), (1, "off", None, None)]


async def test_another_address(daemon, devices, valves, database, monkeypatch):
    """What was saved was for what it switched before."""
    pump = add(devices, "Pump", settings={0: LEFT})
    await daemon.start()
    await running(daemon, pump)
    await daemon.switch(pump.channels[0].id, "on", duration=60, by=KYLE)
    await is_saved(database, pump)
    monkeypatch.setattr(outputs.OutputRunner, "drives_same", lambda self, device: False)
    devices.update(pump.id, options={"address": "7"})
    await daemon.reload(pump.id)
    await running(daemon, pump)
    assert state_of(daemon, pump).until is None and saved(database, pump) is None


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
