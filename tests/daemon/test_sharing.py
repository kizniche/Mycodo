# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""What several Functions, users and Actions want of an output, carried out by a running Output."""

import asyncio
import json

import httpx
import pytest

from mycodo.daemon import outputs
from mycodo.daemon.api import create_app
from mycodo.daemon.daemon import Daemon
from mycodo.daemon.outputs import Refused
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
