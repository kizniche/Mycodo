# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""What several Functions, users and Actions want of an output, carried out by a running Output."""

import asyncio
import json
import logging
import random
import time

import httpx
import pytest

from mycodo.daemon import outputs
from mycodo.daemon.api import create_app
from mycodo.daemon.context import SavedState
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.outputs import NotRunning, Refused
from mycodo.module import ModuleError

from ..helpers import eventually
from .test_outputs import add, daemon, never_together, recorded, running, sets, state_of, valves  # noqa: F401

pytestmark = pytest.mark.anyio


def wanted(daemon, device, number=0):
    return daemon.describe(state_of(daemon, device, number))["wanted"]


async def at(daemon, device, state, by=None, number=0):
    """Wait until a channel is at something, by something."""

    def is_so():
        now = state_of(daemon, device, number)
        return now.state == state and (by is None or now.by == by)

    await eventually(is_so)


async def test_on_while_any_function_asks(daemon, devices, valves):
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing
    share.control(channel, "h", "Humidity PID")
    share.control(channel, "t", "Temperature PID")
    share.ask(channel, "h", "Humidity PID", True)
    await at(daemon, fan, "on", "Humidity PID")
    since, calls = state_of(daemon, fan).since, len(sets(valves, 0))
    share.ask(channel, "t", "Temperature PID", True)
    share.withdraw(channel, "h")
    await eventually(lambda: wanted(daemon, fan)["by"] == ["Temperature PID"])
    await asyncio.sleep(0.05)
    # The other one still asks: nothing was switched
    assert state_of(daemon, fan).since == since and len(sets(valves, 0)) == calls
    share.leave("t", failed=True)
    await at(daemon, fan, "off", "Humidity PID")
    share.leave("h")
    await asyncio.sleep(0.05)
    assert wanted(daemon, fan)["source"] == "default" and not wanted(daemon, fan)["controlled"]
    assert await recorded(daemon, fan) == [0.0, 1.0, 0.0]


async def test_a_time_ends_it_and_asking_again_makes_it_longer(daemon, devices, valves):
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True, lasts=0.3)
    await at(daemon, fan, "on")
    first = state_of(daemon, fan).until
    # The device is told how long
    assert 0.2 < sets(valves, 0)[-1][3] < 0.31
    await asyncio.sleep(0.15)
    share.ask(channel, "p", "PID", True, lasts=0.4)
    await eventually(lambda: state_of(daemon, fan).until > first)
    await asyncio.sleep(0.25)
    assert state_of(daemon, fan).state == "on"
    await at(daemon, fan, "off")
    # Once on, once off: it didn't drop out in between
    assert await recorded(daemon, fan) == [0.0, 1.0, 0.0]


async def test_the_highest_duty_cycle_and_the_default_state(daemon, devices, valves):
    fan = add(devices, "Fan", settings={2: {"default": 20}})
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[2].id, daemon.sharing
    assert state_of(daemon, fan, 2).amount == 20.0
    share.control(channel, "a", "A")
    await at(daemon, fan, "off", "A", 2)
    share.ask(channel, "a", "A", True, 30)
    share.ask(channel, "b", "B", True, 70, lasts=0.2)
    await eventually(lambda: state_of(daemon, fan, 2).amount == 70.0)
    await eventually(lambda: state_of(daemon, fan, 2).amount == 30.0)
    share.leave("a")
    await eventually(lambda: state_of(daemon, fan, 2).amount == 20.0)
    assert state_of(daemon, fan, 2).by == "its default state"
    # Another default state is saved: nothing is switched, now or when something else happens
    devices.update_channel(channel, settings={"default": 90})
    await daemon.reload(fan.id)
    share.ask(channel, "b", "B", False, lasts=0.1)
    await at(daemon, fan, "off", "B", 2)
    await eventually(lambda: state_of(daemon, fan, 2).state == "on")
    assert state_of(daemon, fan, 2).amount == 20.0


async def test_keep_off_comes_before_all_but_an_override_that_knows(daemon, devices, valves):
    pump = add(devices, "Pump", settings={0: {"default": "on"}})
    await daemon.start()
    await running(daemon, pump)
    channel, share = pump.channels[0].id, daemon.sharing
    await daemon.hold(channel, "on", by="the user kyle")
    share.keep_off(channel, "tank", "Tank empty", "the level is 2 cm")
    await at(daemon, pump, "off", "Tank empty, which keeps it off")
    assert state_of(daemon, pump).hold is None
    with pytest.raises(Refused, match="controlled by Tank empty"):
        await daemon.switch(channel, "on", by="the user kyle")
    with pytest.raises(Refused, match="controlled by Tank empty"):
        await daemon.hold(channel, "on", by="the user kyle")
    with pytest.raises(Refused, match=r"kept off by Tank empty \(the level is 2 cm\)"):
        await daemon.override(channel, "on", by="the user kyle")
    assert wanted(daemon, pump)["override"] is None
    why = [one["function"] for one in wanted(daemon, pump)["kept_off_by"]]
    done = await daemon.override(channel, "on", by="the user kyle", despite=why)
    assert (done.state, done.by) == ("on", "the user kyle, as a manual override")
    share.keep_off(channel, "heat", "Too hot", "80 °C")
    await at(daemon, pump, "off")
    share.leave("heat")
    share.free(channel, "tank")
    await at(daemon, pump, "on")
    await daemon.give_back(channel)
    # What the user switched on before counts again, not the hold
    assert wanted(daemon, pump)["source"] == "hand" and state_of(daemon, pump).hold is None


async def test_an_override_ends_and_the_function_goes_on(daemon, devices, valves):
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True)
    await at(daemon, fan, "on")
    with pytest.raises(Refused, match="controlled by PID: a manual override"):
        await daemon.switch(channel, "off")
    off = await daemon.override(channel, "off", duration=0.2, by="the user kyle")
    assert off.state == "off"
    shown = wanted(daemon, fan)["override"]
    assert (shown["state"], shown["by"]) == ("off", "the user kyle") and shown["until"]
    # What the Function asks for meanwhile doesn't count
    share.ask(channel, "p", "PID", True)
    await asyncio.sleep(0.05)
    assert state_of(daemon, fan).state == "off"
    await at(daemon, fan, "on", "PID")
    assert wanted(daemon, fan)["override"] is None
    for wrong in ({"state": "sideways"}, {"state": "on", "amount": 5}, {"state": "on", "duration": -1}, {}):
        with pytest.raises(ModuleError):
            await daemon.override(channel, **wrong)


async def test_an_override_to_off_is_kept_over_a_restart_and_one_to_on_isnt(
    daemon, devices, valves, database, registry, store, tmp_path
):
    pump = add(devices, "Pump", settings={0: {"default": "on"}, 2: {"default": 40}})
    await daemon.start()
    await running(daemon, pump)
    first, second, dimmer = pump.channels
    await daemon.override(first.id, "off", by="the user kyle")
    await daemon.override(second.id, "on", by="the user kyle")
    await daemon.override(dimmer.id, "off", duration=0.3, by="the user kyle")
    await daemon.stop()
    await asyncio.sleep(0.3)
    valves.calls.clear()
    later = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    await later.start()
    try:
        await running(later, pump)
        assert state_of(later, pump).state == "off" and wanted(later, pump)["override"]["by"] == "the user kyle"
        # Not on for a moment either
        assert [call[1] for call in sets(valves, 0)] == ["off"]
        assert state_of(later, pump, 1).state == "off" and wanted(later, pump, 1)["override"] is None
        assert state_of(later, pump, 2).amount == 40.0 and wanted(later, pump, 2)["override"] is None
        await later.give_back(first.id)
        assert state_of(later, pump).state == "on"
    finally:
        await later.stop()


async def test_a_hold_off_from_before_a_restart_stays_off_when_its_released(daemon, devices, valves):
    pump = add(devices, "Pump", settings={0: {"default": "on"}})
    await daemon.start()
    await running(daemon, pump)
    await daemon.hold(pump.channels[0].id, "off", by="the user kyle")
    for enabled in (False, True):
        devices.update(pump.id, enabled=enabled)
        await daemon.reload(pump.id)
    await running(daemon, pump)
    await daemon.hold(pump.channels[0].id, None, by="the user kyle")
    await asyncio.sleep(0.05)
    assert state_of(daemon, pump).state == "off"


async def test_a_hold_off_lasts_when_a_start_fails_and_the_settings_are_saved(daemon, devices, valves):
    pump = add(devices, "Pump")
    await daemon.start()
    await running(daemon, pump)
    channel, share = pump.channels[0].id, daemon.sharing
    await daemon.hold(channel, "off", by="the user kyle")
    devices.update(pump.id, enabled=False)
    await daemon.reload(pump.id)
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True)
    # Started as if for the first time, which fails before it's known what the channels are at
    valves.fail = ModuleError("The plug didn't answer")
    devices.update(pump.id, enabled=True)
    await daemon.reload(pump.id)
    runner = daemon._runners[pump.id]
    runner._retry_interval = 0.02
    await eventually(lambda: runner.status.errors >= 2)
    valves.fail = None
    # One channel was set, and the next one fails
    real = valves.set

    def second_fails(self, number, state=None, amount=None, duration=None):
        if number == 1 and failing:
            raise ModuleError("The plug didn't answer")
        real(self, number, state, amount, duration)

    failing = True
    valves.set = second_fails
    try:
        errors, calls = runner.status.errors, len(valves.calls)
        await eventually(lambda: runner.status.errors >= errors + 2 and len(valves.calls) > calls)
        valves.fail = ModuleError("The plug didn't answer")
        errors = runner.status.errors
        await eventually(lambda: runner.status.errors >= errors + 2)
        devices.update(pump.id, options={"address": "2"})
        await daemon.reload(pump.id)
        daemon._runners[pump.id]._retry_interval = 0.02
        failing, valves.fail = False, None
        await running(daemon, pump)
    finally:
        valves.set = real
    await asyncio.sleep(0.1)
    assert (state_of(daemon, pump).state, state_of(daemon, pump).hold) == ("off", "off")
    assert "on" not in [call[1] for call in sets(valves, 0)]


async def test_after_the_longest_time_on_a_rest_and_then_what_was_asked_for(daemon, devices, valves):
    heater = add(devices, "Heater", settings={0: {"max_on": 0.15, "after_max_on": 0.3}, 1: {"max_on": 0.15}})
    await daemon.start()
    await running(daemon, heater)
    share = daemon.sharing
    for channel in heater.channels[:2]:
        share.control(channel.id, "p", "PID")
        share.ask(channel.id, "p", "PID", True)
    await at(daemon, heater, "on")
    await at(daemon, heater, "off", "its longest time on")
    assert wanted(daemon, heater)["held_back"] and wanted(daemon, heater)["rests_until"]
    # Asked for again, as a PID does at each run: it rests all the same
    share.ask(heater.channels[0].id, "p", "PID", True)
    await asyncio.sleep(0.1)
    assert state_of(daemon, heater).state == "off"
    await at(daemon, heater, "on", "PID")
    # The other one stays off until a user says so
    stays = wanted(daemon, heater, 1)
    assert state_of(daemon, heater, 1).state == "off" and stays["held_back"] and stays["rests_until"] is None
    await daemon.allow(heater.channels[1].id)
    assert state_of(daemon, heater, 1).state == "on"


async def test_a_rest_that_ends_while_the_channel_is_looked_at(daemon, devices, valves, monkeypatch):
    fan = add(devices, "Fan", settings={0: {"max_on": 0.1, "after_max_on": 0.1}})
    await daemon.start()
    await running(daemon, fan)
    channel, share, follow = fan.channels[0].id, daemon.sharing, outputs.OutputRunner.follow
    share.ask(channel, "h", "Humidity PID", True)
    await at(daemon, fan, "on")

    async def slowly(self, number, step):
        done = await follow(self, number, step)
        if share._shares[channel].demand.rests_until is not None and number == 0:
            monkeypatch.setattr(outputs.OutputRunner, "follow", follow)
            await asyncio.sleep(0.2)
        return done

    monkeypatch.setattr(outputs.OutputRunner, "follow", slowly)
    await at(daemon, fan, "off", "its longest time on")
    await at(daemon, fan, "on", "Humidity PID")


async def test_what_cant_be_done_yet_is_done_as_soon_as_it_can_be(daemon, devices, valves):
    heater, cooler = add(devices, "Heater", settings={0: {"min_off": 0.3}}), add(devices, "Cooler")
    hot, cold = heater.channels[0], cooler.channels[0]
    never_together(devices, hot, cold, wait=0.1)
    await daemon.start()
    await running(daemon, heater)
    await running(daemon, cooler)
    share = daemon.sharing
    share.control(hot.id, "p", "PID")
    share.control(cold.id, "p", "PID")
    share.ask(hot.id, "p", "PID", True)
    await at(daemon, heater, "on")
    share.ask(cold.id, "p", "PID", True)
    await eventually(lambda: "while Heater: Inlet is on" in wanted(daemon, cooler)["waiting"])
    share.withdraw(hot.id, "p")
    await at(daemon, cooler, "on")
    assert wanted(daemon, cooler)["waiting"] == ""
    # Then its shortest time off
    share.withdraw(cold.id, "p")
    await at(daemon, cooler, "off")
    share.ask(hot.id, "p", "PID", True)
    await eventually(lambda: wanted(daemon, heater)["waiting"])
    # Not wanted any more meanwhile: it isn't done later
    share.withdraw(hot.id, "p")
    await asyncio.sleep(0.4)
    assert state_of(daemon, heater).state == "off" and wanted(daemon, heater)["waiting"] == ""
    share.ask(hot.id, "p", "PID", True)
    await at(daemon, heater, "on")


async def test_an_on_that_fails_is_tried_again_and_said_once(daemon, devices, valves, monkeypatch, caplog):
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.02)
    monkeypatch.setattr(outputs, "START_AGAIN", 0.02)
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.05)
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing
    share.control(channel, "p", "PID")
    valves.fail = ModuleError("The plug didn't answer")
    share.ask(channel, "p", "PID", True)
    await eventually(lambda: "didn't answer" in state_of(daemon, fan).problem)
    await asyncio.sleep(0.4)
    assert daemon.status_of(fan.id).state == "error"
    assert sum("The plug didn't answer" in one.message for one in caplog.records if one.levelname == "ERROR") <= 2
    valves.fail = None
    await at(daemon, fan, "on", "PID")
    await eventually(lambda: daemon.status_of(fan.id).state == "running")


async def test_a_hold_and_something_outside(daemon, devices, valves):
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing
    await daemon.hold(channel, "off", by="the user kyle")
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True)
    await eventually(lambda: wanted(daemon, fan)["waiting"] == "It's held off by the user kyle")
    assert state_of(daemon, fan).state == "off"
    await daemon.hold(channel, None, by="the user kyle")
    await at(daemon, fan, "on", "PID")
    # Switched outside Mycodo: put back where something controls it, taken as it is where nothing does
    runner = daemon._runners[fan.id]
    valves.hardware[0] = False
    async with runner._turns.turn(0):
        await runner._look(runner.channels[0])
    await eventually(lambda: valves.hardware[0] is True)
    valves.hardware[1] = True
    async with runner._turns.turn(1):
        await runner._look(runner.channels[1])
    await asyncio.sleep(0.05)
    assert (state_of(daemon, fan, 1).state, state_of(daemon, fan, 1).by) == ("on", "outside Mycodo")
    assert json.dumps(daemon.describe(state_of(daemon, fan)))


async def test_a_function_that_wants_it_off_while_the_output_starts_again(daemon, devices, valves):
    fan = add(devices, "Fan", settings={0: {"default": "on"}})
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing
    valves.fail = ModuleError("The plug didn't answer")
    try:
        devices.update(fan.id, options={"address": "2"})
        await daemon.reload(fan.id)
        runner = daemon._runners[fan.id]
        runner._retry_interval = 0.1
        await eventually(lambda: runner.status.errors >= 1)
        share.keep_off(channel, "tank", "Tank empty", "the level is 2 cm")
        assert "isn't running" in wanted(daemon, fan)["waiting"] or wanted(daemon, fan)["source"] == "keep_off"
    finally:
        valves.fail = None
    await at(daemon, fan, "off", "Tank empty, which keeps it off")


async def test_an_output_that_isnt_there(daemon, devices, valves):
    fan = add(devices, "Fan", enabled=False)
    await daemon.start()
    channel, share = fan.channels[0].id, daemon.sharing
    # Asked for while it isn't active: done when it is
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True)
    devices.update(fan.id, enabled=True)
    await daemon.reload(fan.id)
    await at(daemon, fan, "on", "PID")
    devices.delete(fan.id)
    await daemon.reload(fan.id)
    with pytest.raises(LookupError):
        share.ask(channel, "p", "PID", True)
    share.leave("p")


async def test_the_daemons_addresses_for_overrides(daemon, devices, valves):
    pump = add(devices, "Pump")
    await daemon.start()
    await running(daemon, pump)
    channel, share = pump.channels[0].id, daemon.sharing
    share.control(channel, "p", "PID")
    share.keep_off(channel, "tank", "Tank empty", "the level is 2 cm")
    transport = httpx.ASGITransport(app=create_app(daemon))
    async with httpx.AsyncClient(transport=transport, base_url="http://daemon") as client:
        kept = await client.post(f"/channels/{channel}/override", json={"state": "on"})
        assert kept.status_code == 409 and "Tank empty (the level is 2 cm)" in kept.json()["error"]
        on = await client.post(f"/channels/{channel}/override", json={"state": "on", "despite": ["tank"]})
        assert on.json()["state"] == "on" and on.json()["wanted"]["override"]["state"] == "on"
        back = await client.delete(f"/channels/{channel}/override")
        assert back.json()["state"] == "off" and back.json()["wanted"]["override"] is None
        assert (await client.post(f"/channels/{channel}/allow")).status_code == 200
        assert (await client.post("/channels/none/override", json={"state": "on"})).status_code == 404
        listed = (await client.get("/channels")).json()["channels"]
        assert listed[0]["wanted"]["controllers"] == ["PID", "Tank empty"]


@pytest.fixture
def soon(monkeypatch):
    """What failed is tried again at once, not after a second and more."""
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.05)
    monkeypatch.setattr(outputs, "START_AGAIN", 0.05)
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.1)


async def test_an_off_by_hand_that_fails_is_never_followed_by_an_on(daemon, devices, valves, soon):
    pump = add(devices, "Pump", settings={0: {"default": "on"}, 1: {"default": "on"}})
    await daemon.start()
    await running(daemon, pump)
    # Switched by hand after a start at its default state, and held off
    for number, off in ((0, daemon.switch), (1, daemon.hold)):
        valves.fail, calls = ModuleError("The plug didn't answer"), len(valves.calls)
        with pytest.raises(ModuleError, match="didn't answer"):
            await off(pump.channels[number].id, "off", by="the user kyle")
        await asyncio.sleep(0.25)
        assert wanted(daemon, pump, number)["state"] == "off"
        valves.fail = None
        await at(daemon, pump, "off", number=number)
        await asyncio.sleep(0.15)
        assert "on" not in [call[1] for call in valves.calls[calls:]]
    # The hold counts from when it was asked for, also after a restart
    assert state_of(daemon, pump, 1).hold == "off" and state_of(daemon, pump).hold is None
    devices.update(pump.id, options={"address": "2"})
    await daemon.reload(pump.id)
    await running(daemon, pump)
    assert [state_of(daemon, pump, number).state for number in (0, 1)] == ["off", "off"]
    assert state_of(daemon, pump, 1).hold == "off"


async def test_a_hold_off_that_fails_keeps_a_function_off_too(daemon, devices, valves, soon):
    pump = add(devices, "Pump")
    await daemon.start()
    await running(daemon, pump)
    channel, share = pump.channels[0].id, daemon.sharing
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True)
    await at(daemon, pump, "on")
    valves.fail, calls = ModuleError("The plug didn't answer"), len(valves.calls)
    with pytest.raises(ModuleError, match="didn't answer"):
        await daemon.hold(channel, "off", by="the user kyle")
    valves.fail = None
    await at(daemon, pump, "off")
    await asyncio.sleep(0.15)
    assert [call[1] for call in valves.calls[calls:]] == ["off"] and state_of(daemon, pump).hold == "off"


async def test_a_default_state_that_was_saved_is_applied_by_nothing_else(daemon, devices, valves):
    pump = add(devices, "Pump")
    await daemon.start()
    await running(daemon, pump)
    channel, share = pump.channels[0].id, daemon.sharing
    waits = pump.channels[1].id
    share.control(waits, "p", "PID", knows=False)
    calls = len(sets(valves))
    for number in (0, 1):
        devices.update_channel(pump.channels[number].id, settings={"default": "on"})
        await daemon.reload(pump.id)
    # Another name, and an option of its module: it carries on as it is
    devices.update(pump.id, name="Pond pump")
    await daemon.reload(pump.id)
    await asyncio.sleep(0.05)
    assert len(sets(valves)) == calls
    devices.update(pump.id, options={"address": "2"})
    await daemon.reload(pump.id)
    await running(daemon, pump)
    await asyncio.sleep(0.05)
    assert [state_of(daemon, pump, number).state for number in (0, 1)] == ["off", "off"]
    # From the next time on: a Function had it, and doesn't any more
    share.control(channel, "p", "PID")
    share.leave("p")
    await at(daemon, pump, "on", "its default state")


async def test_an_override_that_ended_doesnt_come_back(daemon, devices, valves):
    pump = add(devices, "Pump")
    await daemon.start()
    await running(daemon, pump)
    channel, share = pump.channels[0].id, daemon.sharing
    key = f"override:{channel}"

    async def kept():
        """Whether it's in the database, once everything before is written."""
        return key in await daemon._in_database(SavedState, daemon.database, pump.id, daemon._database_thread)

    # Ended by a switch by hand, by a hold, by its time and by the user
    for how in ("switch", "hold", "time", "back"):
        share.control(channel, "p", "PID")
        await daemon.override(channel, "off", by="the user ann", duration=0.15 if how == "time" else None)
        assert await kept()
        share.leave("p")
        if how == "switch":
            await daemon.switch(channel, "on", by="the user kyle")
        elif how == "hold":
            await daemon.hold(channel, "off", by="the user kyle")
        elif how == "time":
            await asyncio.sleep(0.25)
        else:
            await daemon.give_back(channel)
        await asyncio.sleep(0.05)
        assert not await kept(), how
        if how == "switch":
            devices.update(pump.id, options={"address": "2"})
            await daemon.reload(pump.id)
            await running(daemon, pump)
            assert (state_of(daemon, pump).state, state_of(daemon, pump).by) == ("on", "the user kyle")
        if how == "hold":
            await daemon.hold(channel, None, by="the user kyle")


async def test_an_override_that_cant_be_saved_is_said_to_the_user(daemon, devices, valves, monkeypatch):
    pump = add(devices, "Pump", settings={0: {"default": "on"}})
    await daemon.start()
    await running(daemon, pump)
    channel = pump.channels[0].id

    def full(self, key, value, gone):
        raise OSError("No space left on device")

    monkeypatch.setattr(SavedState, "_write", full)
    with pytest.raises(ModuleError, match=r"Pump: Inlet is overridden.*couldn't be saved.*No space left"):
        await daemon.override(channel, "off", by="the user kyle")
    assert state_of(daemon, pump).state == "off"
    with pytest.raises(ModuleError, match="couldn't be saved"):
        await daemon.give_back(channel)
    assert state_of(daemon, pump).state == "on"


async def test_a_hold_on_is_kept_when_a_controlled_output_starts_again(daemon, devices, valves):
    pump = add(devices, "Pump")
    await daemon.start()
    await running(daemon, pump)
    channel, share = pump.channels[0].id, daemon.sharing
    await daemon.hold(channel, "on", by="the user kyle")
    share.control(channel, "p", "PID")
    devices.update(pump.id, options={"address": "2"})
    await daemon.reload(pump.id)
    await running(daemon, pump)
    await asyncio.sleep(0.05)
    assert (state_of(daemon, pump).state, state_of(daemon, pump).hold) == ("on", "on")
    # What keeps it off ends the hold, also when that comes while it starts again: the saved one too
    valves.delay = 0.1
    try:
        devices.update(pump.id, options={"address": "3"})
        reloading = asyncio.create_task(daemon.reload(pump.id))
        await asyncio.sleep(0.02)
        share.keep_off(channel, "tank", "Tank empty", "the level is 2 cm")
        await reloading
    finally:
        valves.delay = 0
    await at(daemon, pump, "off")
    assert state_of(daemon, pump).hold is None
    saved = await daemon._in_database(SavedState, daemon.database, pump.id, daemon._database_thread)
    assert f"hold:{channel}" not in saved


async def test_on_at_zero_percent_is_off(daemon, devices, valves):
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[2].id, daemon.sharing
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True, 40)
    await at(daemon, fan, "on", number=2)
    calls = len(sets(valves, 2))
    share.ask(channel, "p", "PID", True, 0.0)
    await at(daemon, fan, "off", number=2)
    await asyncio.sleep(0.1)
    assert len(sets(valves, 2)) == calls + 1
    for wrong in (-1, 101, float("nan")):
        with pytest.raises(ValueError, match="0 to 100"):
            share.ask(channel, "p", "PID", True, wrong)


async def test_it_can_go_on_again_lasts_while_its_off_is_still_tried(daemon, devices, valves, soon):
    heater = add(devices, "Heater", settings={0: {"max_on": 0.1}})
    await daemon.start()
    await running(daemon, heater)
    channel, share = heater.channels[0].id, daemon.sharing
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True)
    await at(daemon, heater, "on")
    valves.fail, calls = ModuleError("The plug didn't answer"), len(valves.calls)
    await eventually(lambda: state_of(daemon, heater).overdue >= 1)
    await daemon.allow(channel)
    await eventually(lambda: state_of(daemon, heater).overdue >= 3)
    assert not wanted(daemon, heater)["held_back"]
    valves.fail = None
    # Off first, as its longest time on is over, and then on again
    await eventually(lambda: [call[1] for call in valves.calls[calls:]] == ["off", "on"])


async def test_a_failure_is_over_when_the_hardware_is_at_what_it_should_be(daemon, devices, valves):
    fan = add(devices, "Fan", settings={0: {"default": "on"}})
    await daemon.start()
    await running(daemon, fan)
    valves.fail = ModuleError("The plug didn't answer")
    with pytest.raises(ModuleError):
        await daemon.hold(fan.channels[0].id, "on", by="the user kyle")
    valves.fail = None
    assert daemon.status_of(fan.id).state == "error" and state_of(daemon, fan).problem
    runner = daemon._runners[fan.id]
    async with runner._turns.turn(0):
        await runner._look(runner.channels[0])
    assert daemon.status_of(fan.id).state == "running" and not state_of(daemon, fan).problem


async def test_a_duty_cycle_whose_answer_was_lost_is_put_right(daemon, devices, valves, soon, monkeypatch):
    fan = add(devices, "Fan", settings={2: {"default": 30}})
    await daemon.start()
    await running(daemon, fan)
    works, lost = valves.set, True

    def answer_lost(self, channel, state=None, amount=None, duration=None):
        works(self, channel, state, amount, duration)
        if lost:
            raise ModuleError("The plug didn't answer")

    monkeypatch.setattr(valves, "set", answer_lost)
    with pytest.raises(ModuleError, match="didn't answer"):
        await daemon.switch(fan.channels[2].id, amount=70, by="the user kyle")
    # The user was told that it failed, so it's at what it was before: also the hardware, which did it
    assert (2, "on", 70.0, None) in valves.calls and state_of(daemon, fan, 2).amount == 30
    lost = False
    await eventually(lambda: valves.hardware[2] == 30)
    await eventually(lambda: daemon.status_of(fan.id).state == "running")


async def test_what_it_waits_for_is_said_once(daemon, devices, valves, caplog):
    caplog.set_level(logging.INFO, logger="mycodo.daemon.sharing")
    heater = add(devices, "Heater", settings={0: {"min_off": 0.6}})
    await daemon.start()
    await running(daemon, heater)
    channel, share = heater.channels[0].id, daemon.sharing
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True)
    await at(daemon, heater, "on")
    share.withdraw(channel, "p")
    await at(daemon, heater, "off")
    await asyncio.sleep(0.05)
    events = daemon.subscribe()
    for _ in range(6):
        share.ask(channel, "p", "PID", True)
        await asyncio.sleep(0.05)
    waits = wanted(daemon, heater)
    assert "shortest time off" in waits["waiting"] and waits["waiting_until"]
    assert sum("shortest time off" in one.getMessage() for one in caplog.records) == 1
    assert events.qsize() == 1
    await at(daemon, heater, "on")
    assert wanted(daemon, heater)["waiting_until"] is None


@pytest.mark.parametrize("how", ["hold", "switch"])
@pytest.mark.parametrize("lost", [False, True], ids=["not done", "answer lost"])
async def test_an_off_that_fails_while_the_settings_are_saved(daemon, devices, valves, soon, monkeypatch, how, lost):
    pump = add(devices, "Pump")
    await daemon.start()
    await running(daemon, pump)
    channel = pump.channels[0].id
    await daemon.switch(channel, "on", by="the user ann")
    works, first, after = valves.set, True, []

    def slow_and_fails(self, number, state=None, amount=None, duration=None):
        nonlocal first
        if not first:
            after.append((number, state))
            return works(self, number, state, amount, duration)
        first = False
        time.sleep(0.2)
        if lost:
            works(self, number, state, amount, duration)
        raise ModuleError("The plug didn't answer")

    monkeypatch.setattr(valves, "set", slow_and_fails)
    off = daemon.hold(channel, "off", by="the user kyle") if how == "hold" else daemon.switch(channel, "off", by="kyle")
    off = asyncio.create_task(off)
    await asyncio.sleep(0.05)
    devices.update(pump.id, options={"address": "2"})
    await daemon.reload(pump.id)
    with pytest.raises(ModuleError, match="didn't answer"):
        await off
    await running(daemon, pump)
    await at(daemon, pump, "off")
    await asyncio.sleep(0.1)
    assert state_of(daemon, pump).state == "off" and valves.hardware[0] is False
    assert state_of(daemon, pump).hold == ("off" if how == "hold" else None)
    # Nothing switched it on in between
    assert (0, "on") not in after and (0, "off") in after


@pytest.mark.parametrize("how", ["hold", "switch"])
async def test_on_in_the_moment_its_longest_time_on_is_over(daemon, devices, valves, how):
    heater = add(devices, "Heater", settings={0: {"max_on": 0.1}})
    await daemon.start()
    await running(daemon, heater)
    channel = heater.channels[0].id
    await daemon.switch(channel, "on", by="the user ann")
    calls = len(sets(valves, 0))
    # The loop is busy as its time runs out, so the user's turn comes before the timer's
    time.sleep(0.15)
    with pytest.raises(Refused, match="longest time on is over"):
        await (daemon.hold if how == "hold" else daemon.switch)(channel, "on", by="the user kyle")
    await asyncio.sleep(0.05)
    now = state_of(daemon, heater)
    assert (now.state, now.hold, now.by) == ("off", None, "its longest time on")
    # Off once, and it stays off until a user says so
    assert [call[1] for call in sets(valves, 0)[calls:]] == ["off"]
    await daemon.switch(channel, "on", by="the user kyle")
    assert state_of(daemon, heater).state == "on"


async def test_what_was_asked_for_before_is_wanted_again_after_a_lost_answer(daemon, devices, valves, monkeypatch):
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[2].id, daemon.sharing
    share.control(channel, "p", "PID")
    share.ask(channel, "p", "PID", True, 30)
    await eventually(lambda: valves.hardware[2] == 30)
    works, lost = valves.set, True

    def answer_lost(self, number, state=None, amount=None, duration=None):
        works(self, number, state, amount, duration)
        if lost:
            raise ModuleError("The plug didn't answer")

    monkeypatch.setattr(valves, "set", answer_lost)
    share.ask(channel, "p", "PID", True, 70)
    await eventually(lambda: valves.hardware[2] == 70 and state_of(daemon, fan, 2).problem)
    # Before it's tried again
    lost = False
    share.ask(channel, "p", "PID", True, 30)
    await eventually(lambda: valves.hardware[2] == 30)
    assert state_of(daemon, fan, 2).amount == 30


async def test_an_off_that_waited_comes_due_while_the_settings_are_saved(daemon, devices, valves):
    pump = add(devices, "Pump", settings={0: {"min_on": 0.1}})
    await daemon.start()
    await running(daemon, pump)
    channel = pump.channels[0].id
    await daemon.switch(channel, "on", by="the user kyle")
    await daemon.switch(channel, "off", by="the user kyle")
    assert state_of(daemon, pump).state == "on" and state_of(daemon, pump).until is not None
    calls = len(sets(valves, 0))
    # Its shortest time on is over while another channel is switched, so its off waits for its turn, and
    # the settings are saved before that comes
    valves.delay = 0.4
    slow = asyncio.create_task(daemon.switch(pump.channels[1].id, "on", by="the user ann"))
    await asyncio.sleep(0.2)
    devices.update(pump.id, options={"address": "2"})
    saving = asyncio.create_task(daemon.reload(pump.id))
    await slow
    valves.delay = 0
    await saving
    await at(daemon, pump, "off")
    # Switched off, with no "on" sent on the way
    assert {call[1] for call in sets(valves, 0)[calls:]} == {"off"}


@pytest.mark.parametrize("what", ["on, answer lost", "off, stays on"])
@pytest.mark.parametrize("then", ["fails", "works"])
async def test_what_may_be_on_is_still_known_when_the_settings_are_saved(
    daemon, devices, valves, soon, monkeypatch, what, then
):
    pump = add(devices, "Pump")
    never_together(devices, pump.channels[0], pump.channels[1], wait=30)
    valves.reads = what == "off, stays on"
    await daemon.start()
    await running(daemon, pump)
    channel, other = pump.channels[0].id, pump.channels[1].id
    # As if Mycodo had started long ago: that counts as going off too
    for one in daemon._runners[pump.id].channels.values():
        one.last_on_at = None
    if what == "off, stays on":
        await daemon.switch(channel, "on", by="the user kyle")
    works, first, fails = valves.set, True, then == "fails"

    def on_all_the_same(self, number, state=None, amount=None, duration=None):
        nonlocal first
        if number == 0 and first:
            first = False
            time.sleep(0.2)
            works(self, number, "on")
            if what == "on, answer lost":
                raise ModuleError("The plug didn't answer")
        elif number == 0 and fails:
            raise ModuleError("The plug didn't answer")
        else:
            works(self, number, state, amount, duration)

    monkeypatch.setattr(valves, "set", on_all_the_same)
    # The settings are saved while it's on its way
    going = asyncio.create_task(daemon.switch(channel, what.split(",")[0], by="the user kyle"))
    await asyncio.sleep(0.05)
    devices.update(pump.id, options={"address": "2"})
    await daemon.reload(pump.id)
    await asyncio.wait([going])
    assert isinstance(going.exception(), ModuleError) == (what == "on, answer lost")
    await eventually(lambda: daemon._runners[pump.id]._started)
    if then == "fails":
        assert valves.hardware[0] is True
        why = "isn't known whether" if what == "on, answer lost" else "is on: they're never on together"
        with pytest.raises(Refused, match=why):
            await daemon.switch(other, "on", by="the user ann")
        fails = False
    # Off since only now: the other one waits
    await eventually(lambda: valves.hardware[0] is False)
    await running(daemon, pump)
    await at(daemon, pump, "off")
    with pytest.raises(Refused, match="went off only just"):
        await daemon.switch(other, "on", by="the user ann")
    assert valves.hardware[1] is False


async def test_on_without_a_number_is_what_the_channel_went_to(daemon, devices, valves):
    fan = add(devices, "Fan")
    await daemon.start()
    await running(daemon, fan)
    channel = fan.channels[2].id
    await daemon.switch(channel, amount=100, by="the user ann")
    await daemon.switch(channel, "off", by="the user ann")
    # Its turn comes after another's, who sets it to 30: on is at that, and that's what is wanted from then
    await asyncio.gather(
        daemon.switch(channel, amount=30, by="the user ann"), daemon.switch(channel, "on", by="the user kyle")
    )
    assert (state_of(daemon, fan, 2).amount, wanted(daemon, fan, 2)["amount"]) == (30, 30)
    # Whatever happens next, it isn't sent to 100
    daemon.sharing.ask(channel, "a", "A", True, 50, lasts=0.05)
    await eventually(lambda: valves.hardware[2] == 50)
    await eventually(lambda: valves.hardware[2] != 50)
    assert valves.hardware[2] in (0, 30)


@pytest.mark.parametrize("seed", range(8))
async def test_whatever_is_asked_of_hardware_that_fails(daemon, devices, valves, soon, monkeypatch, seed):
    """Everything that can be asked of an Output, at random, while its module fails at random. No channel
    is switched on that a user switched off, two that are never on together aren't, and in the end each is
    at what's wanted of it."""
    chance = random.Random(seed)
    fails = 0.0
    wrong, together, history = [], [], []
    monkeypatch.setattr(outputs, "OFF_AGAIN", 0.01)
    monkeypatch.setattr(outputs, "START_AGAIN", 0.01)
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.05)
    works = valves.set

    def at_random(self, channel, state=None, amount=None, duration=None):
        lost = chance.random() < fails
        time.sleep(chance.choice([0, 0, 0.004]))
        if not lost or chance.random() < 0.5:
            works(self, channel, state, amount, duration)
            if valves.hardware.get(0) and valves.hardware.get(1):
                together.append(history[-8:])
        if lost:
            raise ModuleError("The plug didn't answer")

    monkeypatch.setattr(valves, "set", at_random)
    settings = {
        0: {"default": "on", "min_off": 0.03, "min_on": 0.02},
        1: {"max_on": 0.05, "after_max_on": 0.05},
        2: {"default": 30},
    }
    pump = add(devices, "Pump", settings=settings)
    never_together(devices, pump.channels[0], pump.channels[1])
    await daemon.start()
    await running(daemon, pump)
    share = daemon.sharing
    # What users switched off, kept here and not asked of what's tested: by hand, held, and overridden
    hand, held, over = set(), set(), set()
    before = outputs.OutputRunner._set_module

    async def watched(self, channel, on, amount, duration):
        number = channel.number
        was = self._resume.channels.get(number) if self._resume is not None else None
        # Held on, which an override doesn't end. An Output that's started again carries on with that, and
        # with an off that waits for its shortest time on.
        may = channel.hold == "on" or (was is not None and (was.hold == "on" or was.off_waits))
        if on and not may and (number in hand or number in held or number in over):
            off = [name for name, of in (("hand", hand), ("held", held), ("over", over)) if number in of]
            last = [one for one in history if one[0] == number or len(one) == 1][-8:]
            wrong.append((number, off, channel.on, channel.by, last))
        await before(self, channel, on, amount, duration)

    monkeypatch.setattr(outputs.OutputRunner, "_set_module", watched)

    def quick():
        """Set up again soon after a failure, and for every other seed also asked often what it's at."""
        runner = daemon._runners[pump.id]
        runner._retry_interval = 0.02
        if seed % 2:
            runner._check_interval = 0.02

    async def by_user(call):
        """Whether it counts: it was done, or is an off that's tried until it works."""
        try:
            await call
        except (LookupError, NotRunning):
            return False
        except ModuleError as error:
            return str(error) == "The plug didn't answer"
        return True

    def function(number):
        channel, who = pump.channels[number].id, chance.choice("ab")
        what = chance.choice(["control", "waits", "on", "off", "time", "withdraw", "leave", "keep", "free"])
        history.append((number, what, who))
        hand.discard(number)
        if what in ("control", "waits"):
            share.control(channel, who, who, knows=what == "control")
        elif what in ("on", "off", "time"):
            amount = chance.choice([0, 20, 70]) if number == 2 else None
            share.ask(channel, who, who, what != "off", amount, 0.03 if what == "time" else None)
        elif what == "keep":
            share.keep_off(channel, who, who, "why")
        elif what == "free":
            share.free(channel, who)
        elif what == "withdraw":
            share.withdraw(channel, who)
        else:
            hand.clear()
            share.leave(who, failed=chance.random() < 0.3)

    async def user(number):
        channel = pump.channels[number].id
        what = chance.choice(
            ["on", "off", "off", "hold on", "hold off", "release", "over on", "over off", "back", "allow"]
        )
        history.append((number, what))
        controlled = bool(share.controlled_by(channel))
        if what in ("on", "off"):
            if what == "on" and not controlled:
                hand.discard(number)
                over.discard(number)
            if await by_user(daemon.switch(channel, what, by="kyle")) and not controlled:
                over.discard(number)
                if what == "off":
                    hand.add(number)
        elif what in ("hold on", "hold off"):
            if what == "hold on":
                hand.discard(number)
                held.discard(number)
                over.discard(number)
            if await by_user(daemon.hold(channel, what[5:], by="kyle")) and what == "hold off":
                held.add(number)
                if not controlled:
                    over.discard(number)
                    hand.add(number)
        elif what == "release":
            held.discard(number)
            await by_user(daemon.hold(channel, None, by="kyle"))
        elif what in ("over on", "over off"):
            over.discard(number)
            hand.discard(number)
            if await by_user(daemon.override(channel, what[5:], by="kyle")) and what == "over off":
                over.add(number)
        elif what == "back":
            over.discard(number)
            await by_user(daemon.give_back(channel))
        else:
            await by_user(daemon.allow(channel))

    async def settings_saved(meanwhile=False):
        # What a user switches while it's stopped is over or not, by who came first
        what = chance.choice(["name", "option", "default"] + ["again"] * (not meanwhile))
        history.append((what,))
        if what == "name":
            devices.update(pump.id, name=f"Pump {len(history)}")
        elif what == "option":
            devices.update(pump.id, options={"address": str(len(history))})
        elif what == "default":
            devices.update_channel(pump.channels[0].id, settings={"default": chance.choice(["on", "off"])})
        else:
            # Off and on again: what a user switched by hand is over, what's held off or overridden isn't
            hand.clear()
            devices.update(pump.id, enabled=False)
            await daemon.reload(pump.id)
            devices.update(pump.id, enabled=True)
        await daemon.reload(pump.id)
        quick()

    for _ in range(90):
        fails = chance.choice([0.0, 0.3, 0.7])
        number, what = chance.randrange(3), chance.random()
        # Settings saved while something else is on its way
        saving = asyncio.create_task(settings_saved(meanwhile=True)) if chance.random() < 0.25 else None
        if saving is not None and what < 0.9:
            going = asyncio.create_task(user(number))
            await asyncio.wait([saving, going])
            await saving
            await going
        elif what < 0.45:
            function(number)
        elif what < 0.9:
            await user(number)
        else:
            await settings_saved()
        if saving is not None:
            await saving
        await asyncio.sleep(chance.choice([0, 0, 0.005, 0.02]))
    fails = 0.0
    # Its rest and its longest time on would take turns for ever
    devices.update_channel(pump.channels[1].id, settings={"max_on": 0, "after_max_on": None})
    await daemon.reload(pump.id)
    quick()

    def not_at_rest():
        """What's wrong with the first channel that isn't at what it should be."""
        for number in range(3):
            # Nothing ends by itself any more: a time it's asked for, or a rest. Looked at first: one that ended
            # after what's wanted was read would be missed.
            demand = share._shares[pump.channels[number].id].demand
            ends = demand.decide(asyncio.get_running_loop().time()).again
            channel, wants = state_of(daemon, pump, number), wanted(daemon, pump, number)
            is_at = channel.state if wants["amount"] is None or channel.state == "off" else channel.amount
            if channel.hold is not None:
                right = channel.state == channel.hold
            else:
                right = is_at == (wants["amount"] or wants["state"]) or "never on together" in wants["waiting"]
            same = valves.hardware[number] == (channel.amount if number == 2 else channel.on)
            if not right or not same or channel.overdue or ends is not None:
                told = share._shares[channel.id].told
                return f"{number}: {channel}, told {told}, hardware {valves.hardware[number]}, {wants}, {history[-8:]}"
        return ""

    if seed % 2:
        # What failed is over as soon as the hardware says that it's at what it should be
        await running(daemon, pump)
    # At rest is also: its Output isn't about to be started once more, after a start that failed
    try:
        await eventually(lambda: daemon._runners[pump.id]._started and not not_at_rest())
    except AssertionError:
        pytest.fail(not_at_rest())
    calls = len(sets(valves))
    await asyncio.sleep(0.15)
    # And it stays so, with nothing sent over and over
    assert not_at_rest() == ""
    assert len(sets(valves)) <= calls + 1
    assert wrong == [] and together == []


async def test_a_rest_that_begins_and_ends_while_its_switched_isnt_missed(daemon, devices, valves, monkeypatch):
    """The longest time on is over, which a request finds before the Output's own timer does; switching
    failed shortly before; and going off takes longer than the rest. Nothing else looks at it again then."""
    pump = add(devices, "Pump", settings={0: {"max_on": 0.2, "after_max_on": 0.05}})
    await daemon.start()
    await running(daemon, pump)
    channel, share = pump.channels[0].id, daemon.sharing
    share.control(channel, "a", "A")
    share.ask(channel, "a", "A", True)
    await at(daemon, pump, "on", "A")
    # As on a system so busy that its timer comes late
    state_of(daemon, pump).timer.cancel()
    monkeypatch.setattr(outputs, "START_AGAIN", 30)
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 30)
    valves.fail = OSError("no answer")
    share.ask(channel, "a", "A", True, lasts=20)
    await eventually(lambda: share._shares[channel].failed == 1)
    state_of(daemon, pump).timer.cancel()
    valves.fail, valves.delay = None, 0.1
    await asyncio.sleep(0.25)
    # Another channel works, so the device is all right again before this one is switched: that's looked
    # at once, and not once more afterwards
    await daemon.switch(pump.channels[1].id, "on", by="the user kyle")
    await at(daemon, pump, "off", "its longest time on")
    await eventually(lambda: state_of(daemon, pump).state == "on", timeout=3)


async def test_what_it_waits_for_is_said_all_the_time(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(outputs, "OFF_AGAIN_MOST", 0.01)
    fan = add(devices, "Fan")
    never_together(devices, fan.channels[0], fan.channels[1])
    await daemon.start()
    await running(daemon, fan)
    await daemon.switch(fan.channels[1].id, "on", by="the user kyle")
    daemon.sharing.ask(fan.channels[0].id, "a", "A", True)
    await eventually(lambda: "never on together" in wanted(daemon, fan)["waiting"])
    said = set()
    for _ in range(300):
        # Also while it's looked at again
        daemon.sharing._look_at(daemon.sharing._shares[fan.channels[0].id])
        await asyncio.sleep(0)
        said.add(wanted(daemon, fan)["waiting"])
    assert len(said) == 1


# Functions as devices, for an order that names them. They aren't run here: the tests ask in their names.
TIMER = """
from mycodo.module import Function

MODULE = {"kind": "function", "id": "timer", "name": "Timer", "period": 60}


class Timer(Function):
    def run(self):
        pass
"""


async def test_the_function_a_user_put_first_decides_and_the_order_is_changed_as_it_runs(
    daemon, devices, valves, registry, write_module
):
    registry.add_file(write_module(TIMER, "timer.py"), "builtin")
    assert registry.problems == {}
    fan = add(devices, "Fan")
    day, night = (devices.add("function", "timer", name=name) for name in ("Day", "Night"))
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing
    for one in (day, night):
        share.control(channel, one.id, one.name)
    share.ask(channel, day.id, "Day", True)
    share.ask(channel, night.id, "Night", False)
    # No order: on while any of them asks
    await at(daemon, fan, "on", "Day")
    # Night is put first, on the Output's page: it decides alone, on and off. The channel follows when
    # the order is saved, without anything else happening.
    devices.update_channel(channel, settings={"order": [night.id]})
    await daemon.reload(fan.id)
    await at(daemon, fan, "off", "Night")
    devices.update_channel(channel, settings={"order": [day.id, night.id]})
    await daemon.reload(fan.id)
    await at(daemon, fan, "on", "Day")
    # The first doesn't work any more: the next one decides
    share.leave(day.id, failed=True)
    await at(daemon, fan, "off", "Night")
    # Another setting that's saved leaves the order as it is, and switches nothing
    calls = len(sets(valves, 0))
    devices.update_channel(channel, settings={"min_off": 0})
    await daemon.reload(fan.id)
    await asyncio.sleep(0.05)
    assert len(sets(valves, 0)) == calls and state_of(daemon, fan).by == "Night"
    assert await recorded(daemon, fan) == [0.0, 1.0, 0.0, 1.0, 0.0]


async def test_an_order_that_was_saved_is_there_when_the_daemon_starts(daemon, devices, valves, registry, write_module):
    registry.add_file(write_module(TIMER, "timer.py"), "builtin")
    fan = add(devices, "Fan")
    day, night = (devices.add("function", "timer", name=name) for name in ("Day", "Night"))
    devices.update_channel(fan.channels[0].id, settings={"order": [night.id, day.id]})
    await daemon.start()
    await running(daemon, fan)
    channel, share = fan.channels[0].id, daemon.sharing
    share.ask(channel, day.id, "Day", True)
    share.ask(channel, night.id, "Night", False)
    # Without the order it would be on, since Day asks for it
    await eventually(lambda: wanted(daemon, fan)["by"] == ["Night"])
    await asyncio.sleep(0.05)
    assert state_of(daemon, fan).state == "off" and sets(valves, 0)[-1][1] != "on"
