# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""One Output that switches others: what it does to them, and what it's at after they change."""

import asyncio
import dataclasses
import logging
from pathlib import Path

import pytest

from mycodo.builtin.outputs import linked_outputs
from mycodo.daemon import outputs
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.outputs import MEMBERS, Refused
from mycodo.module import ModuleError
from mycodo.registry import InvalidOptions
from mycodo.services.devices import InUse, ServiceError

from ..helpers import eventually
from .test_outputs import add, daemon, recorded, running, sets, state_of, valves  # noqa: F401
from .test_sharing import at, wanted

pytestmark = pytest.mark.anyio

KYLE = "the user kyle"


@pytest.fixture(autouse=True)
def linked(registry):
    registry.add_file(Path(linked_outputs.__file__), "builtin")


def link(devices, *channels, name="All lights", counts="any", invert=(), settings=None, enabled=True):
    """Linked outputs of some channels. ``invert``: which of them, by their place."""
    chosen = [{"channel": {"channel": channel.id}, "invert": place in invert} for place, channel in enumerate(channels)]
    device = devices.add("output", "linked_outputs", name=name, options={"outputs": chosen, "counts": counts})
    if settings:
        devices.update_channel(device.channels[0].id, settings=settings)
    return devices.update(device.id, enabled=enabled)


def states(daemon, *of):
    """The states of the first two channels of some Outputs."""
    return [state_of(daemon, device, number).state for device in of for number in (0, 1)]


@pytest.fixture
async def lights(daemon, devices, valves):
    """Two Outputs of two lights each, which one Output switches, running."""
    here, there = add(devices, "Here"), add(devices, "There")
    everything = link(devices, *here.channels[:2], *there.channels[:2])
    await daemon.start()
    for one in (here, there, everything):
        await running(daemon, one)
    await at(daemon, everything, "off")
    return here, there, everything


async def test_on_and_off(daemon, lights, caplog):
    caplog.set_level(logging.INFO, logger="mycodo.device")
    here, there, everything = lights
    channel = everything.channels[0].id
    assert state_of(daemon, everything).by == MEMBERS and not state_of(daemon, everything).partly
    done = await daemon.switch(channel, "on", by=KYLE)
    # All of them are by the time it's done
    assert (done.state, done.by, done.problem) == ("on", KYLE, "")
    assert states(daemon, here, there) == ["on"] * 4
    assert state_of(daemon, here).by == "the output All lights"
    await daemon.switch(channel, "off", by=KYLE)
    assert states(daemon, here, there) == ["off"] * 4
    await asyncio.sleep(0.05)
    assert state_of(daemon, everything).by == KYLE
    assert await recorded(daemon, everything) == [0.0, 1.0, 0.0]
    assert "on, by the user kyle" in caplog.text


async def test_inverted_ones_and_a_duty_cycle(daemon, devices, valves):
    tank = add(devices, "Tank", settings={2: {"default": 40}})
    both = link(devices, *tank.channels, name="Night", invert=(1,))
    await daemon.start()
    await running(daemon, both)
    # The dimmer is on
    await at(daemon, both, "on")
    await daemon.switch(both.channels[0].id, "on")
    assert states(daemon, tank) == ["on", "off"] and state_of(daemon, tank, 2).amount == 40.0
    await daemon.switch(both.channels[0].id, "off")
    assert states(daemon, tank) == ["off", "on"] and state_of(daemon, tank, 2).state == "off"
    assert not state_of(daemon, both).partly
    # The inverted one off by itself is as if it went on
    await daemon.switch(tank.channels[1].id, "off", by=KYLE)
    await at(daemon, both, "on", MEMBERS)


@pytest.mark.parametrize(
    ("counts", "one", "not_the_first", "every"),
    [("any", "on", "on", "on"), ("all", "off", "off", "on"), ("first", "on", "off", "on")],
)
async def test_what_it_is_when_they_arent_alike(daemon, devices, valves, counts, one, not_the_first, every):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2], counts=counts)
    await daemon.start()
    await at(daemon, both, "off")

    async def then(number, state):
        await daemon.switch(tank.channels[number].id, state, by=KYLE)
        await asyncio.sleep(0.05)
        # What it's at is what's wanted of it: nothing is switched for that
        assert wanted(daemon, both)["state"] == state_of(daemon, both).state
        return state_of(daemon, both).state

    assert await then(0, "on") == one
    assert state_of(daemon, both).partly
    assert await then(1, "on") == every
    assert not state_of(daemon, both).partly
    assert await then(0, "off") == not_the_first
    assert states(daemon, tank) == ["off", "on"]


async def test_one_that_fails_doesnt_keep_the_others_from_it(daemon, lights, valves, monkeypatch):
    here, there, everything = lights
    channel = everything.channels[0].id
    await daemon.hold(there.channels[1].id, "off", by=KYLE)
    done = await daemon.switch(channel, "on")
    assert states(daemon, here, there) == ["on", "on", "on", "off"]
    assert (done.state, done.partly) == ("on", True)
    assert done.problem == "There: Drain is held off by the user kyle: release it first"
    # It's as this one is again: nothing is wrong any more
    await daemon.hold(there.channels[1].id, None)
    await daemon.switch(there.channels[1].id, "on")
    await eventually(lambda: not state_of(daemon, everything).problem)
    assert not state_of(daemon, everything).partly
    # One that's held on keeps this one on, and that's said
    await daemon.hold(here.channels[0].id, "on", by=KYLE)
    with pytest.raises(Refused, match="All lights isn't off. Here: Inlet is held on by the user kyle"):
        await daemon.switch(channel, "off")
    assert states(daemon, here, there) == ["on", "off", "off", "off"]
    assert state_of(daemon, everything).state == "on"
    # Held as it should be is no reason to say anything
    assert (await daemon.switch(channel, "on")).problem == ""
    await daemon.hold(here.channels[0].id, None)
    await daemon.switch(channel, "off")
    # None of them: nothing is on, and nothing says so
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    valves.fail = OSError("No answer")
    try:
        with pytest.raises(Refused, match="All lights isn't on. .*Here: Inlet wasn't switched on: .*No answer"):
            await daemon.switch(channel, "on")
    finally:
        valves.fail = None
    await at(daemon, everything, "off")
    assert daemon.status_of(everything.id).state == "running"


async def test_an_off_that_failed_is_done_later_and_this_one_is_off_then(daemon, lights, valves, monkeypatch):
    here, there, everything = lights
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.1)
    await daemon.switch(everything.channels[0].id, "on")
    valves.fail = OSError("No answer")
    with pytest.raises(Refused, match="isn't off"):
        await daemon.switch(everything.channels[0].id, "off", by=KYLE)
    assert state_of(daemon, everything).state == "on"
    valves.fail = None
    await at(daemon, everything, "off", MEMBERS)
    assert states(daemon, here, there) == ["off"] * 4
    assert state_of(daemon, everything).problem == ""


async def test_one_that_a_function_controls(daemon, lights):
    here, there, everything = lights
    pump = here.channels[0].id
    daemon.sharing.control(pump, "p", "PID")
    done = await daemon.switch(everything.channels[0].id, "on")
    assert states(daemon, here, there) == ["off", "on", "on", "on"]
    assert done.problem.startswith("Here: Inlet is controlled by PID")
    # Off already is what was asked
    assert (await daemon.switch(everything.channels[0].id, "off")).problem == ""


async def test_a_function_that_asks_for_it(daemon, lights, monkeypatch):
    here, there, everything = lights
    channel, share = everything.channels[0].id, daemon.sharing
    share.control(channel, "t", "Timer")
    share.ask(channel, "t", "Timer", True)
    await at(daemon, everything, "on", "Timer")
    assert states(daemon, here, there) == ["on"] * 4
    # A light that's switched off alone stays off, also when the Function asks for the same in its next run
    await daemon.switch(here.channels[0].id, "off", by=KYLE)
    await eventually(lambda: state_of(daemon, everything).partly)
    share.ask(channel, "t", "Timer", True)
    await asyncio.sleep(0.1)
    assert states(daemon, here, there) == ["off", "on", "on", "on"]
    # Switched all off by hand, one by one: the Function has it switched on again, and not at once
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.3)
    for device, number in ((here, 1), (there, 0), (there, 1)):
        await daemon.switch(device.channels[number].id, "off", by=KYLE)
    await at(daemon, everything, "off", MEMBERS)
    await asyncio.sleep(0.1)
    assert states(daemon, here, there) == ["off"] * 4
    await at(daemon, everything, "on", "Timer")
    assert states(daemon, here, there) == ["on"] * 4
    # It doesn't work any more: this one goes to its default state
    share.leave("t", failed=True)
    await at(daemon, everything, "off")
    assert states(daemon, here, there) == ["off"] * 4


async def test_a_new_request_puts_right_what_isnt_as_the_others(daemon, lights):
    here, there, everything = lights
    channel, share = everything.channels[0].id, daemon.sharing
    await daemon.switch(here.channels[0].id, "on", by=KYLE)
    await at(daemon, everything, "on", MEMBERS)
    # At sunset, one is on already
    share.ask(channel, "f", "Sunset", True, action=True)
    await eventually(lambda: states(daemon, here, there) == ["on"] * 4)
    await daemon.switch(there.channels[1].id, "off", by=KYLE)
    await asyncio.sleep(0.1)
    assert states(daemon, here, there) == ["on", "on", "on", "off"]
    share.ask(channel, "f", "Sunset", True, action=True)
    await eventually(lambda: states(daemon, here, there) == ["on"] * 4)
    # An override too, and by hand
    await daemon.switch(there.channels[1].id, "off", by=KYLE)
    await asyncio.sleep(0.05)
    await daemon.override(channel, "on", by=KYLE)
    assert states(daemon, here, there) == ["on"] * 4
    await daemon.give_back(channel)
    await daemon.switch(there.channels[1].id, "off", by=KYLE)
    await daemon.switch(channel, "on", by=KYLE)
    assert states(daemon, here, there) == ["on"] * 4


async def test_a_new_off_for_one_that_counts_as_off_already(daemon, devices, valves):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2], counts="all")
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(tank.channels[1].id, "on", by=KYLE)
    await asyncio.sleep(0.1)
    assert states(daemon, tank) == ["off", "on"]
    daemon.sharing.ask(both.channels[0].id, "f", "Night", False, action=True)
    await eventually(lambda: states(daemon, tank) == ["off", "off"])


@pytest.mark.parametrize("counts", ["any", "all"])
async def test_on_for_a_time(daemon, devices, valves, counts):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2], counts=counts)
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on", duration=0.5, by=KYLE)
    # One is switched off and on again: the time stays what it was, for both
    await daemon.switch(tank.channels[0].id, "off", by=KYLE)
    await asyncio.sleep(0.1)
    assert state_of(daemon, both).state == ("on" if counts == "any" else "off")
    assert states(daemon, tank) == ["off", "on"]
    if counts == "all":
        await daemon.switch(tank.channels[0].id, "on", by=KYLE)
        await at(daemon, both, "on")
    await eventually(lambda: states(daemon, tank) == ["off", "off"])
    await at(daemon, both, "off")
    await asyncio.sleep(0.2)
    # And nothing has it on again
    assert states(daemon, tank) == ["off", "off"]


async def test_on_for_a_time_when_not_all_went_on(daemon, devices, valves):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2], counts="all")
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.hold(tank.channels[0].id, "off", by=KYLE)
    with pytest.raises(Refused, match="isn't on"):
        await daemon.switch(both.channels[0].id, "on", duration=0.3)
    assert states(daemon, tank) == ["off", "on"] and state_of(daemon, both).state == "off"
    # The one that's on goes off all the same
    await eventually(lambda: states(daemon, tank) == ["off", "off"])


async def test_its_longest_time_on(daemon, devices, valves):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2], settings={"max_on": 0.4, "after_max_on": 0.1})
    await daemon.start()
    await at(daemon, both, "off")
    # Also when one of them was switched on by itself
    await daemon.switch(tank.channels[0].id, "on")
    await at(daemon, both, "on")
    await at(daemon, both, "off", "its longest time on")
    assert states(daemon, tank) == ["off", "off"]


async def test_the_shortest_time_on_of_one_of_them(daemon, devices, valves):
    tank = add(devices, "Tank", settings={0: {"min_on": 0.4}})
    both = link(devices, *tank.channels[:2])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on")
    assert (await daemon.switch(both.channels[0].id, "off", by=KYLE)).state == "off"
    assert states(daemon, tank) == ["on", "off"]
    await asyncio.sleep(0.1)
    # It goes off by itself, and isn't taken for one that was switched on
    assert state_of(daemon, both).by == KYLE
    await eventually(lambda: states(daemon, tank) == ["off", "off"])
    assert state_of(daemon, both).by == KYLE


async def test_starting_it_switches_nothing(daemon, devices, valves):
    tank = add(devices, "Tank", settings={0: {"default": "on"}}, enabled=False)
    both = link(devices, *tank.channels[:2], settings={"default": "on"})
    await daemon.start()
    await running(daemon, both)
    await asyncio.sleep(0.1)
    # Nothing is known of them yet
    assert state_of(daemon, both).state == "unknown" and sets(valves) == []
    devices.update(tank.id, enabled=True)
    await daemon.reload(tank.id)
    await at(daemon, both, "on", MEMBERS)
    await asyncio.sleep(0.1)
    assert states(daemon, tank) == ["on", "off"]
    # They don't run any more: what they're at isn't known
    devices.update(tank.id, enabled=False)
    await daemon.reload(tank.id)
    await at(daemon, both, "unknown")
    assert (await recorded(daemon, both))[-1] == -1.0


@pytest.mark.parametrize("counts", ["any", "all"])
async def test_one_whose_output_runs_later_gets_what_was_asked_before(daemon, devices, valves, counts):
    here, there = add(devices, "Here"), add(devices, "There", enabled=False)
    both = link(devices, here.channels[0], there.channels[0], counts=counts)
    await daemon.start()
    await at(daemon, both, "off")
    daemon.sharing.control(both.channels[0].id, "t", "Timer")
    daemon.sharing.ask(both.channels[0].id, "t", "Timer", True)
    await at(daemon, both, "on", "Timer")
    assert "isn't running" in state_of(daemon, both).problem or "that's running" in state_of(daemon, both).problem
    devices.update(there.id, enabled=True)
    await daemon.reload(there.id)
    await at(daemon, there, "on", "the output All lights")
    await eventually(lambda: not state_of(daemon, both).partly)
    assert (state_of(daemon, both).state, state_of(daemon, both).problem) == ("on", "")


async def test_what_keeps_it_off_reaches_those_that_are_on(daemon, devices, valves):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2], counts="all")
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "off")
    await daemon.switch(tank.channels[1].id, "on", by=KYLE)
    await eventually(lambda: state_of(daemon, both).partly)
    daemon.sharing.keep_off(both.channels[0].id, "f", "Tank empty", "2 cm")
    await eventually(lambda: states(daemon, tank) == ["off", "off"])


async def test_it_carries_on_when_its_settings_are_saved(daemon, devices, valves):
    tank = add(devices, "Tank")
    both = link(devices, tank.channels[0])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on", duration=0.6, by=KYLE)
    until, calls = state_of(daemon, both).until, len(sets(valves))
    more = [{"channel": {"channel": tank.channels[number].id}, "invert": False} for number in (0, 1)]
    devices.update(both.id, options={"outputs": more, "counts": "any"})
    await daemon.reload(both.id)
    await running(daemon, both)
    await asyncio.sleep(0.05)
    # The new one isn't switched on, and goes off with the other
    assert states(daemon, tank) == ["on", "off"] and len(sets(valves)) == calls
    assert abs((state_of(daemon, both).until - until).total_seconds()) < 0.05
    await daemon.switch(tank.channels[1].id, "on")
    await eventually(lambda: states(daemon, tank) == ["off", "off"])


@pytest.mark.parametrize(("stops_as", "then"), [("off", ["off", "on"]), ("on", ["on", "off"]), ("keep", ["on", "on"])])
async def test_deactivating_it(daemon, devices, valves, stops_as, then):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2], invert=(1,), settings={"shutdown": stops_as})
    await daemon.start()
    await running(daemon, tank)
    await running(daemon, both)
    await daemon.switch(tank.channels[0].id, "on")
    await daemon.switch(tank.channels[1].id, "on")
    devices.update(both.id, enabled=False)
    await daemon.reload(both.id)
    assert states(daemon, tank) == then


async def test_mycodo_stops(daemon, devices, valves, database, registry, store):
    tank = add(devices, "Tank", settings={0: {"shutdown": "keep"}})
    both = link(devices, *tank.channels[:2])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on")
    valves.calls.clear()
    await daemon.stop()
    # Each stops as it's set to itself
    assert sets(valves) == [(1, "off", None, None), (2, "off", 0.0, None)]
    # A daemon that ended badly: the same
    (daemon._running_file).touch()
    valves.calls.clear()
    after = Daemon(database, registry, store, running_file=daemon._running_file)
    assert await after.stop_outputs()
    assert sets(valves) == [(1, "off", None, None), (2, "off", 0.0, None)]


async def test_held_off_when_mycodo_stopped(daemon, devices, valves, database, registry, store):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.hold(both.channels[0].id, "off", by=KYLE)
    await daemon.stop()
    after = Daemon(database, registry, store, write_interval=0.02)
    await after.start()
    try:
        await at(after, both, "off")
        assert (state_of(after, both).hold, state_of(after, both).hold_by) == ("off", KYLE)
        with pytest.raises(Refused, match="All lights is held off"):
            await after.switch(both.channels[0].id, "on")
    finally:
        await after.stop()


async def test_one_that_switches_another(daemon, devices, valves):
    tank = add(devices, "Tank")
    inner = link(devices, tank.channels[0], name="Inner", invert=(0,))
    outer = link(devices, inner.channels[0], tank.channels[1], name="Outer")
    await daemon.start()
    await running(daemon, outer)
    await at(daemon, outer, "on")
    await daemon.switch(outer.channels[0].id, "off")
    assert states(daemon, tank) == ["on", "off"] and state_of(daemon, inner).state == "off"
    await daemon.switch(tank.channels[0].id, "off")
    await at(daemon, outer, "on", MEMBERS)


async def test_what_two_want_of_one_doesnt_go_to_and_fro(daemon, devices, valves):
    tank = add(devices, "Tank")
    one = link(devices, tank.channels[0], name="One")
    other = link(devices, tank.channels[0], name="Other", invert=(0,))
    await daemon.start()
    await running(daemon, one)
    await running(daemon, other)
    for device in (one, other):
        daemon.sharing.control(device.channels[0].id, device.id, "Function")
        daemon.sharing.ask(device.channels[0].id, device.id, "Function", True)
    await asyncio.sleep(0.5)
    assert len(sets(valves, 0)) < 6


@pytest.fixture
async def tank_and_both(daemon, devices, valves):
    """An Output of three channels, and one that switches the first two, running and off."""

    async def made(counts="any", settings=None, tank_settings=None):
        tank = add(devices, "Tank", settings=tank_settings)
        both = link(devices, *tank.channels[:2], counts=counts, settings=settings)
        await daemon.start()
        await at(daemon, both, "off")
        return tank, both, both.channels[0].id

    return made


async def test_what_cant_be_done_for_all_isnt_tried_without_a_pause(daemon, tank_and_both, valves):
    tank, both, channel = await tank_and_both()
    await daemon.hold(tank.channels[0].id, "on", by=KYLE)
    await at(daemon, both, "on")
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", True)
    await eventually(lambda: states(daemon, tank) == ["on", "on"])
    valves.calls.clear()
    daemon.sharing.ask(channel, "t", "Timer", False)
    await eventually(lambda: states(daemon, tank) == ["on", "off"])
    await asyncio.sleep(0.4)
    assert len(sets(valves)) == 1
    assert "Tank: Inlet is held on" in state_of(daemon, both).problem
    assert (state_of(daemon, both).state, state_of(daemon, both).partly) == ("on", True)


async def test_what_cant_be_on_for_all_isnt_tried_without_a_pause(daemon, tank_and_both, valves):
    tank, both, channel = await tank_and_both("all")
    await daemon.hold(tank.channels[0].id, "off", by=KYLE)
    valves.calls.clear()
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", True)
    await eventually(lambda: states(daemon, tank) == ["off", "on"])
    await asyncio.sleep(0.4)
    assert len(sets(valves)) == 1


async def test_the_end_of_a_time_that_not_all_go_off_at(daemon, tank_and_both, valves):
    tank, both, channel = await tank_and_both()
    await daemon.switch(channel, "on", duration=0.3, by=KYLE)
    await daemon.hold(tank.channels[0].id, "on", by=KYLE)
    valves.calls.clear()
    await eventually(lambda: states(daemon, tank) == ["on", "off"])
    await asyncio.sleep(0.4)
    # By its timer, and once more since what was asked for by hand is over: not again and again
    assert len(sets(valves)) <= 2


async def test_only_the_rest_is_tried_again(daemon, tank_and_both, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.2)
    tank, both, channel = await tank_and_both()
    # A PID has one on for hours, and a Timer wants all of them off
    daemon.sharing.control(tank.channels[0].id, "p", "PID")
    daemon.sharing.ask(tank.channels[0].id, "p", "PID", True)
    await at(daemon, both, "on")
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", False)
    await eventually(lambda: "is controlled by PID" in state_of(daemon, both).problem)
    # The other can be switched on by itself, and stays on over the next tries
    await daemon.switch(tank.channels[1].id, "on", by=KYLE)
    await asyncio.sleep(0.7)
    assert states(daemon, tank) == ["on", "on"]
    # Once it can be, it's done. The user's is on still, so the whole isn't off, and that's put right then
    daemon.sharing.leave("p")
    await eventually(lambda: states(daemon, tank) == ["off", "off"])
    await at(daemon, both, "off")


async def test_what_its_never_on_together_with_waits_for_the_last_one(daemon, devices, tank_and_both):
    tank, both, channel = await tank_and_both(tank_settings={0: {"min_on": 0.5}})
    other = tank.channels[2].id
    devices.update_channel(other, settings={"interlocks": [{"channel": channel, "wait": 0.3}]})
    await daemon.reload(tank.id)
    await running(daemon, tank)
    await asyncio.sleep(0.35)
    await daemon.switch(channel, "on")
    # It counts as off, and one of them runs for a moment longer
    assert (await daemon.switch(channel, "off")).state == "off"
    assert states(daemon, tank) == ["on", "off"]
    with pytest.raises(Refused, match="while .* is on: they're never on together"):
        await daemon.switch(other, "on")
    await eventually(lambda: states(daemon, tank) == ["off", "off"])
    await asyncio.sleep(0.05)
    # Its time off before that counts from there
    with pytest.raises(Refused, match="went off only just"):
        await daemon.switch(other, "on")
    await asyncio.sleep(0.35)
    assert (await daemon.switch(other, "on")).state == "on"


async def test_a_refused_request_isnt_partly_what_was_asked(daemon, devices, tank_and_both):
    tank, both, channel = await tank_and_both()
    for number in (0, 1):
        await daemon.hold(tank.channels[number].id, "off", by=KYLE)
    with pytest.raises(Refused, match="isn't on"):
        await daemon.switch(channel, "on", duration=60)
    now = state_of(daemon, both)
    # They're off and so is it, for as long as anyone likes. Why it isn't on is said all the same
    assert (now.state, now.partly, now.until, now.may_be_on) == ("off", False, None, False)
    assert "Tank: Inlet is held off" in now.problem


async def test_a_time_ends_with_the_last_of_them(daemon, tank_and_both):
    tank, both, channel = await tank_and_both("all")
    await daemon.switch(channel, "on", duration=0.6, by=KYLE)
    await daemon.switch(tank.channels[0].id, "off", by=KYLE)
    await at(daemon, both, "off")
    assert state_of(daemon, both).until is not None
    await daemon.switch(tank.channels[1].id, "off", by=KYLE)
    await eventually(lambda: state_of(daemon, both).until is None)
    # Another time: nothing of the one before is left
    await daemon.switch(tank.channels[0].id, "on", by=KYLE)
    await asyncio.sleep(0.8)
    assert states(daemon, tank) == ["on", "off"]


@pytest.mark.parametrize(("asked", "then"), [("hand", "off"), ("function", "on"), ("override", "on")])
async def test_which_requests_count_for_one_that_starts_later(daemon, devices, valves, asked, then):
    here, there = add(devices, "Here"), add(devices, "There", enabled=False)
    both = link(devices, here.channels[0], there.channels[0])
    channel = both.channels[0].id
    await daemon.start()
    await at(daemon, both, "off")
    if asked == "hand":
        await daemon.switch(channel, "on", by=KYLE)
    elif asked == "override":
        await daemon.override(channel, "on", by=KYLE)
    else:
        daemon.sharing.ask(channel, "f", "Sunset", True, action=True)
    await at(daemon, both, "on")
    for _ in range(2):
        # Also when it's started another time
        devices.update(there.id, enabled=True)
        await daemon.reload(there.id)
        await at(daemon, there, then)
        await asyncio.sleep(0.1)
        assert state_of(daemon, there).state == then
        devices.update(there.id, enabled=False)
        await daemon.reload(there.id)


async def test_what_was_refused_isnt_made_up_for_the_wrong_way(daemon, devices, valves):
    here, there = add(devices, "Here"), add(devices, "There", enabled=False)
    both = link(devices, here.channels[0], there.channels[0])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.hold(here.channels[0].id, "on", by=KYLE)
    await at(daemon, both, "on")
    with pytest.raises(Refused, match="isn't off"):
        await daemon.switch(both.channels[0].id, "off", by=KYLE)
    devices.update(there.id, enabled=True)
    await daemon.reload(there.id)
    await at(daemon, there, "off")
    await asyncio.sleep(0.1)
    assert state_of(daemon, there).state == "off"


async def test_one_that_carries_on_isnt_switched_for_starting(daemon, devices, lights):
    here, there, everything = lights
    channel = everything.channels[0].id
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", True)
    await eventually(lambda: states(daemon, here, there) == ["on"] * 4)
    # Switched off by itself, and then its Output is set up otherwise
    await daemon.switch(here.channels[0].id, "off", by=KYLE)
    devices.update(here.id, options={"address": "2"})
    await daemon.reload(here.id)
    await running(daemon, here)
    await asyncio.sleep(0.1)
    assert states(daemon, here, there) == ["off", "on", "on", "on"]


async def test_one_that_starts_later_is_bound_by_what_the_whole_is(daemon, devices, valves):
    here, there = add(devices, "Here"), add(devices, "There")
    both = link(devices, here.channels[0], there.channels[0])
    channel, other = both.channels[0].id, here.channels[1].id
    devices.update_channel(channel, settings={"interlocks": [{"channel": other, "wait": 0}]})
    await daemon.start()
    await at(daemon, both, "off")
    await at(daemon, there, "off")
    await daemon.switch(other, "on", by=KYLE)
    devices.update(there.id, enabled=False)
    await daemon.reload(there.id)
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", True)
    await asyncio.sleep(0.1)
    devices.update(there.id, enabled=True)
    await daemon.reload(there.id)
    await running(daemon, there)
    await asyncio.sleep(0.2)
    # What the whole is never on together with is on
    assert (state_of(daemon, there).state, state_of(daemon, both).state) == ("off", "off")
    await daemon.switch(other, "off", by=KYLE)
    await at(daemon, both, "on", "Timer")
    assert state_of(daemon, here).state == state_of(daemon, there).state == "on"


@pytest.mark.parametrize(("counts", "on"), [("any", True), ("all", False)])
async def test_what_was_there_already_when_it_was_asked(daemon, tank_and_both, counts, on):
    tank, both, channel = await tank_and_both(counts)
    as_asked, other = ("on", "off") if on else ("off", "on")
    await daemon.switch(channel, as_asked, by=KYLE)
    # There's nothing to switch for this
    daemon.sharing.ask(channel, "f", "Sunset", on, action=True)
    await asyncio.sleep(0.1)
    await daemon.switch(tank.channels[0].id, other, by=KYLE)
    await asyncio.sleep(0.2)
    assert states(daemon, tank) == [other, as_asked]


async def test_its_time_goes_on_while_one_is_started_again(daemon, devices, valves):
    here, there = add(devices, "Here"), add(devices, "There")
    both = link(devices, here.channels[0], there.channels[0])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on", duration=1.0, by=KYLE)
    await daemon.switch(there.channels[0].id, "off", by=KYLE)
    before = state_of(daemon, both).until
    devices.update(here.id, options={"address": "2"})
    await daemon.reload(here.id)
    await running(daemon, here)
    await asyncio.sleep(0.1)
    now = state_of(daemon, both)
    assert (now.state, now.until, now.by) == ("on", before, KYLE)
    assert await recorded(daemon, both) == [0.0, 1.0]
    await at(daemon, both, "off")
    assert state_of(daemon, here).state == "off"


async def test_the_rest_is_switched_once_it_can_be(daemon, devices, tank_and_both):
    tank, both, channel = await tank_and_both(tank_settings={0: {"min_off": 1.2}})
    await daemon.switch(channel, "on", by=KYLE)
    await daemon.switch(channel, "off", by=KYLE)
    # One goes on, and that's enough for the whole to be on. The other has to be off a moment longer
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", True)
    await eventually(lambda: states(daemon, tank) == ["off", "on"])
    await eventually(lambda: "shortest time off" in state_of(daemon, both).problem)
    await eventually(lambda: states(daemon, tank) == ["on", "on"])
    await eventually(lambda: not state_of(daemon, both).problem)


async def test_the_rest_isnt_switched_when_nothing_asks_any_more(daemon, tank_and_both, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.2)
    tank, both, channel = await tank_and_both()
    await daemon.hold(tank.channels[0].id, "off", by=KYLE)
    # By hand: it's said, and that's all
    assert "is held off" in (await daemon.switch(channel, "on", by=KYLE)).problem
    await daemon.hold(tank.channels[0].id, None)
    await asyncio.sleep(0.5)
    assert states(daemon, tank) == ["off", "on"]


async def test_the_end_of_a_time_leaves_what_was_switched_since(daemon, tank_and_both, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.2)
    tank, both, channel = await tank_and_both()
    await daemon.switch(channel, "on", duration=0.2, by=KYLE)
    await daemon.hold(tank.channels[0].id, "on", by=KYLE)
    await eventually(lambda: states(daemon, tank) == ["on", "off"])
    await daemon.switch(tank.channels[1].id, "on", by=KYLE)
    await daemon.hold(tank.channels[0].id, None)
    # The one that was held goes off, since its time is over. Not the one that a user switched on since
    await eventually(lambda: states(daemon, tank) == ["off", "on"])
    await asyncio.sleep(0.6)
    assert states(daemon, tank) == ["off", "on"]
    assert wanted(daemon, both)["state"] == "on"


@pytest.mark.parametrize("how", ["hold", "override"])
async def test_held_off_also_for_those_that_start_as_on(daemon, devices, valves, database, registry, store, how):
    tank = add(devices, "Tank", settings={0: {"default": "on"}, 1: {"default": "on"}})
    both = link(devices, *tank.channels[:2])
    await daemon.start()
    await at(daemon, both, "on")
    channel = both.channels[0].id
    if how == "hold":
        await daemon.hold(channel, "off", by=KYLE)
    else:
        daemon.sharing.control(channel, "t", "Timer")
        await daemon.override(channel, "off", by=KYLE)
    await eventually(lambda: states(daemon, tank) == ["off", "off"])
    await daemon.stop()
    before = len(sets(valves))
    after = Daemon(database, registry, store, write_interval=0.02)
    await after.start()
    try:
        await running(after, tank)
        await at(after, both, "off")
        await asyncio.sleep(0.1)
        # Not for a moment either, and they stay so
        assert states(after, tank) == ["off", "off"]
        assert state_of(after, both).hold == ("off" if how == "hold" else None)
        assert not [call for call in sets(valves)[before:] if call[1] == "on"]
        if how == "hold":
            await after.hold(channel, None)
        else:
            await after.give_back(channel)
        await asyncio.sleep(0.1)
        assert states(after, tank) == ["off", "off"]
    finally:
        await after.stop()


async def test_a_hold_off_switches_no_inverted_one_on_at_the_start(daemon, devices, valves, database, registry, store):
    tank = add(devices, "Tank", settings={0: {"default": "on"}})
    inner = link(devices, *tank.channels[:2], name="Inner", invert=[1])
    outer = link(devices, inner.channels[0], name="Outer")
    await daemon.start()
    await at(daemon, outer, "on")
    await daemon.hold(outer.channels[0].id, "off", by=KYLE)
    await eventually(lambda: states(daemon, tank) == ["off", "on"])
    await daemon.stop()
    before = len(sets(valves))
    after = Daemon(database, registry, store, write_interval=0.02)
    await after.start()
    try:
        await running(after, tank)
        await running(after, outer)
        await asyncio.sleep(0.1)
        # Also by way of another. The inverted one is what it's set to start as
        assert states(after, tank) == ["off", "off"]
        assert not [call for call in sets(valves)[before:] if call[1] == "on"]
    finally:
        await after.stop()


async def test_what_it_holds_off_counts_for_one_that_starts_later(daemon, devices, valves):
    here, there = add(devices, "Here"), add(devices, "There", settings={0: {"default": "on"}}, enabled=False)
    both = link(devices, here.channels[0], there.channels[0])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.hold(both.channels[0].id, "off", by=KYLE)
    before = len(sets(valves))
    devices.update(there.id, enabled=True)
    await daemon.reload(there.id)
    await running(daemon, there)
    await asyncio.sleep(0.1)
    assert state_of(daemon, there).state == "off"
    assert not [call for call in sets(valves)[before:] if call[1] == "on"]


async def test_the_rest_is_still_done_when_nothing_asked_for_a_moment(daemon, tank_and_both, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.2)
    tank, both, channel = await tank_and_both()
    await daemon.hold(tank.channels[0].id, "off", by=KYLE)
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", True)
    await eventually(lambda: states(daemon, tank) == ["off", "on"])
    runner, wants = daemon._runners[both.id], daemon.sharing.wants
    # As while the Function is being started again
    runner._others = dataclasses.replace(runner._others, wanted=lambda channel_id: None)
    await daemon.hold(tank.channels[0].id, None)
    await asyncio.sleep(0.5)
    assert states(daemon, tank) == ["off", "on"]
    runner._others = dataclasses.replace(runner._others, wanted=wants)
    await eventually(lambda: states(daemon, tank) == ["on", "on"])


async def test_an_outer_one_waits_for_what_an_inner_one_still_has_on(daemon, devices, valves):
    tank = add(devices, "Tank", settings={0: {"min_on": 0.8}})
    inner = link(devices, tank.channels[0], name="Inner")
    outer = link(devices, inner.channels[0], name="Outer")
    channel, other = outer.channels[0].id, tank.channels[1].id
    devices.update_channel(channel, settings={"interlocks": [{"channel": other, "wait": 0}]})
    await daemon.start()
    await at(daemon, outer, "off")
    await running(daemon, tank)
    await daemon.switch(channel, "on", by=KYLE)
    await daemon.switch(channel, "off", by=KYLE)
    await eventually(lambda: state_of(daemon, inner).state == "off")
    assert state_of(daemon, tank).state == "on" and state_of(daemon, outer).lingers
    with pytest.raises(Refused, match="never on together"):
        await daemon.switch(other, "on", by=KYLE)
    await eventually(lambda: not state_of(daemon, outer).lingers)
    await daemon.switch(other, "on", by=KYLE)


async def test_one_goes_on_as_the_other_goes_off(daemon, devices, valves):
    # A motor's two directions
    motor = add(devices, "Motor")
    up, down = motor.channels[:2]
    devices.update_channel(up.id, settings={"interlocks": [{"channel": down.id, "wait": 0}]})
    both = link(devices, up, down, counts="first", invert=[1])
    channel = both.channels[0].id
    await daemon.start()
    await running(daemon, motor)
    await at(daemon, both, "off")
    for state, then in (("on", ["on", "off"]), ("off", ["off", "on"]), ("on", ["on", "off"])):
        await daemon.switch(channel, state, by=KYLE)
        assert states(daemon, motor) == then
        assert not state_of(daemon, both).problem


async def test_all_that_start_late_are_switched_at_once(daemon, devices, valves):
    here, there = add(devices, "Here", enabled=False), add(devices, "There", enabled=False)
    both = link(devices, here.channels[0], there.channels[0], counts="all")
    channel = both.channels[0].id
    await daemon.start()
    await running(daemon, both)
    daemon.sharing.ask(channel, "f", "Sunset", True, action=True)
    await asyncio.sleep(0.2)
    for device in (here, there):
        devices.update(device.id, enabled=True)
        await daemon.reload(device.id)
    # Not half a minute later
    await eventually(lambda: [state_of(daemon, one).state for one in (here, there)] == ["on", "on"])


async def test_a_longest_time_on_goes_on_after_the_end_of_a_time(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.2)
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2], settings={"max_on": 60.0, "after_max_on": "stay_off"})
    channel = both.channels[0].id
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(channel, "on", duration=0.2, by=KYLE)
    await daemon.hold(tank.channels[0].id, "on", by=KYLE)
    await eventually(lambda: states(daemon, tank) == ["on", "off"])
    await daemon.switch(tank.channels[1].id, "on", by=KYLE)
    await daemon.hold(tank.channels[0].id, None)
    await eventually(lambda: states(daemon, tank) == ["off", "on"])
    await eventually(lambda: state_of(daemon, both).timer_by == "its longest time on")
    await asyncio.sleep(0.5)
    assert states(daemon, tank) == ["off", "on"]


async def test_an_inner_one_does_the_rest_for_what_asks_the_outer_one(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.2)
    tank = add(devices, "Tank")
    inner = link(devices, *tank.channels[:2], name="Inner")
    outer = link(devices, inner.channels[0], name="Outer")
    channel = outer.channels[0].id
    await daemon.start()
    await at(daemon, outer, "off")
    await daemon.hold(tank.channels[0].id, "off", by=KYLE)
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", True)
    await eventually(lambda: states(daemon, tank) == ["off", "on"])
    await daemon.hold(tank.channels[0].id, None)
    await eventually(lambda: states(daemon, tank) == ["on", "on"])


async def test_whats_wrong_with_one_is_said_once(daemon, devices, valves, registry, monkeypatch, caplog):
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.1)
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2])
    channel = both.channels[0].id
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(tank.channels[1].id, "on", by=KYLE)
    tries, set_it = [], valves.set

    def one_fails(self, channel, state=None, amount=None, duration=None):
        if channel == 0 and state == "on":
            tries.append(channel)
            raise ModuleError("No answer")
        return set_it(self, channel, state, amount, duration)

    monkeypatch.setattr(valves, "set", one_fails)
    daemon.sharing.control(channel, "t", "Timer")
    daemon.sharing.ask(channel, "t", "Timer", True)
    await eventually(lambda: len(tries) > 3)
    said = [one for one in caplog.records if one.levelno >= logging.ERROR and "No answer" in one.getMessage()]
    # What failed, and that it's switched off since it can be on
    assert len(said) == 2


async def test_a_time_is_over_once_all_are_off_that_are_active(daemon, devices, valves):
    here, there = add(devices, "Here"), add(devices, "There", enabled=False)
    both = link(devices, here.channels[0], there.channels[0])
    await daemon.start()
    await at(daemon, both, "off")
    await daemon.switch(both.channels[0].id, "on", duration=60, by=KYLE)
    await daemon.switch(here.channels[0].id, "off", by=KYLE)
    await eventually(lambda: state_of(daemon, both).until is None)


async def test_an_outer_one_puts_an_inner_one_right(daemon, devices, valves):
    tank = add(devices, "Tank")
    inner = link(devices, *tank.channels[:2], name="Inner")
    outer = link(devices, inner.channels[0], name="Outer")
    channel = outer.channels[0].id
    await daemon.start()
    await at(daemon, outer, "off")
    daemon.sharing.ask(channel, "f", "Sunset", True, action=True)
    await eventually(lambda: states(daemon, tank) == ["on", "on"])
    await daemon.switch(tank.channels[0].id, "off", by=KYLE)
    await eventually(lambda: state_of(daemon, outer).partly)
    daemon.sharing.ask(channel, "f", "Sunset", True, action=True)
    await eventually(lambda: states(daemon, tank) == ["on", "on"])


def test_it_isnt_kept_from_being_on_with_its_own(devices, valves):
    tank = add(devices, "Tank", enabled=False)
    both = link(devices, *tank.channels[:2], invert=(1,), enabled=False)
    outer = link(devices, both.channels[0], name="House", enabled=False)
    inlet, drain, dimmer = (channel.id for channel in tank.channels)

    def apart(channel, *others):
        devices.update_channel(channel, settings={"interlocks": [{"channel": one, "wait": 0} for one in others]})

    # From either side, and by way of another
    for one, other in ((both.channels[0].id, inlet), (inlet, both.channels[0].id), (outer.channels[0].id, inlet)):
        with pytest.raises(ServiceError, match="switches Tank: Inlet on, so they can't be kept"):
            apart(one, other)
    # The inverted one goes off when it goes on
    apart(both.channels[0].id, drain, dimmer)
    more = [{"channel": {"channel": one}, "invert": False} for one in (inlet, dimmer)]
    with pytest.raises(InvalidOptions, match="All lights switches Tank: Dimmer on"):
        devices.update(both.id, options={"outputs": more, "counts": "any"})
    # And by way of the one that switches it
    apart(outer.channels[0].id, inlet_of(devices))
    more = [{"channel": {"channel": one}, "invert": False} for one in (inlet, inlet_of(devices))]
    with pytest.raises(InvalidOptions, match="House switches Other: Inlet on"):
        devices.update(both.id, options={"outputs": more, "counts": "any"})


def test_two_of_a_list_that_are_never_on_together(devices, valves):
    tank = add(devices, "Tank", enabled=False)
    inlet, drain, dimmer = (one.id for one in tank.channels)

    def listed(**inverted):
        channels = {"inlet": inlet, "drain": drain}
        return [{"channel": {"channel": channels[one]}, "invert": invert} for one, invert in inverted.items()]

    devices.update_channel(inlet, settings={"interlocks": [{"channel": drain, "wait": 0}]})
    # One goes on as the other goes off
    both = link(devices, *tank.channels[:2], invert=[1])
    # Also for one that's new
    with pytest.raises(InvalidOptions, match="Another switches both Tank: .* on, and they're never"):
        link(devices, *tank.channels[:2], name="Another")
    for invert in (False, True):
        # Both inverted ones go on when it goes off
        with pytest.raises(InvalidOptions, match="All lights switches both Tank: .* on, and they're never"):
            devices.update(both.id, options={"outputs": listed(inlet=invert, drain=invert), "counts": "any"})
    link(devices, tank.channels[0], tank.channels[2], name="House")
    with pytest.raises(ServiceError, match="House switches both Tank: .* on, and they're never"):
        devices.update_channel(inlet, settings={"interlocks": [{"channel": dimmer, "wait": 0}]})


def inlet_of(devices):
    """The first channel of an Output that's added the first time it's asked for."""
    found = next((one for one in devices.all("output") if one.name == "Other"), None)
    return (found or add(devices, "Other", enabled=False)).channels[0].id


def test_a_row_without_an_output(devices, valves):
    tank = add(devices, "Tank", enabled=False)
    both = link(devices, tank.channels[0], enabled=False)
    rows = [{"channel": {"channel": tank.channels[0].id}}, {"channel": None}, {"channel": None, "invert": True}]
    devices.update(both.id, options={"outputs": rows, "counts": "any"})
    # It's said when it's activated
    with pytest.raises(ServiceError) as why:
        devices.update(both.id, enabled=True)
    assert "AttributeError" not in str(why.value)


def test_what_it_cant_be_given(devices, valves):
    tank = add(devices, "Tank", enabled=False)
    with pytest.raises(InvalidOptions, match="in the list twice"):
        link(devices, tank.channels[0], tank.channels[0], enabled=False)
    first = link(devices, tank.channels[0], name="First", enabled=False)

    def give(device, *channels):
        chosen = [{"channel": {"channel": one.id}, "invert": False} for one in channels]
        devices.update(device.id, options={"outputs": chosen, "counts": "any"})

    with pytest.raises(InvalidOptions, match="An output can't switch itself"):
        give(first, tank.channels[0], first.channels[0])
    second = link(devices, first.channels[0], name="Second", enabled=False)
    third = link(devices, second.channels[0], tank.channels[1], name="Third", enabled=False)
    with pytest.raises(InvalidOptions, match="Third switches this output too"):
        give(first, tank.channels[0], third.channels[0])
    # The same one by two ways is no circle
    give(third, second.channels[0], first.channels[0])
    with pytest.raises(InUse):
        devices.delete(tank.id)
