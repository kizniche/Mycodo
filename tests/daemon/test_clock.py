# The fixtures of the other files are used by name
# ruff: noqa: F811
"""Whether the system's clock is right, and what waits until it is."""

import asyncio
import json
import time as real
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from mycodo.daemon.api import create_app
from mycodo.daemon.clock import Clock, synchronized
from mycodo.daemon.functions import CLOCK_TEXT
from mycodo.db import DeviceState

from ..helpers import eventually
from .test_functions import NOW, function, make, on, system  # noqa: F401
from .test_outputs import add, daemon, running, state_of, valves  # noqa: F401
from .test_sharing import at, wanted  # noqa: F401

pytestmark = pytest.mark.anyio


def test_the_kernel_says_so(system):
    clock = system.clock()
    assert not clock.right and not clock.look()
    system.kernel = True
    assert clock.look()
    # Once right, it stays so
    system.kernel = False
    assert clock.look() and clock.right


def test_a_chip_says_so(system):
    system.chip(0)
    assert not system.clock().look()
    # Not the time it is, though it's a time that can be
    system.chip(NOW - 3600)
    assert not system.clock().look()
    system.chip(NOW + 20)
    assert system.clock().look()
    # A chip that lost its battery and runs from 1970, with the system's clock set from it
    system.now = 1000.0
    system.chip(1000)
    assert not system.clock().look()
    # The second one is right
    system.now = NOW
    system.chip(NOW, "rtc1")
    assert system.clock().look()


def test_a_chip_thats_behind_what_was_saved(system):
    clock = system.clock()
    clock.save()
    assert not system.file.exists()
    clock.user_says_right()
    clock.save()
    assert system.file.stat().st_mtime == NOW
    system.boot_id.write_text("two\n")
    system.now = NOW - 86400
    system.chip(NOW - 86400)
    assert not system.clock().look()
    system.now = NOW + 60
    system.chip(NOW + 60)
    assert system.clock().look()


def test_only_the_daemon_was_started_again(system):
    clock = system.clock()
    clock.user_says_right()
    clock.save()
    assert system.clock().look()
    system.boot_id.write_text("two\n")
    assert not system.clock().look()
    # Without a name for this start, nothing is known of it
    system.boot_id.unlink()
    system.file.write_text("")
    assert not system.clock().look()


def test_a_file_that_cant_be_written_is_a_line_in_the_log(system, caplog):
    system.file = system.file / "nowhere" / "clock"
    clock = system.clock()
    clock.user_says_right()
    clock.save()
    assert "couldn't be written" in caplog.text


def test_a_user_who_says_so_while_the_system_is_asked_isnt_overruled(system):
    clock = system.clock()

    def asked():
        clock.user_says_right()
        return False

    clock._synchronized = asked
    assert clock.look() and clock.right


def test_asking_this_system_doesnt_fail():
    assert synchronized() in (True, False)
    assert Clock().look() in (True, False)
    assert Clock(linux=False).right


@pytest.fixture
def unset(daemon, system):
    """The daemon on a system whose clock isn't right yet."""
    daemon.clock = system.clock()
    return daemon


CLOCKED = '"clock": "wait",'


async def test_what_goes_by_the_clock_waits_for_it(unset, devices, valves, make):
    steered = make("lights", CLOCKED)
    fan = add(devices, "Fan", settings={0: {"default": "on"}})
    steered.does["Lights"] = lambda self: self.outputs.set(self.options.fan, "on")
    lights = function(devices, "Lights", "lights", fan=on(fan.channels[0]))
    anyway = function(devices, "Anyway", "lights", wait=False)
    await unset.start()
    await running(unset, fan)
    await eventually(lambda: ("Anyway", 20) in steered.runs)
    status = unset.status_of(lights.id)
    await eventually(lambda: status.waiting == CLOCK_TEXT)
    assert status.waits_for_clock and status.state == "running" and ("Lights", 20) not in steered.runs
    assert not unset.status_of(anyway.id).waits_for_clock
    # Its outputs are at their default state: it can't know yet
    assert state_of(unset, fan).state == "on" and wanted(unset, fan)["source"] == "waiting"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(unset)), base_url="http://daemon") as client:
        assert (await client.get("/clock")).json() == {"right": False}
        assert (await client.get("/status")).json()["clock_is_right"] is False
        assert (await client.post("/clock", json={"by": "kyle"})).json() == {"right": True}
    # It was on already: now that's what the lights want
    await eventually(lambda: wanted(unset, fan)["by"] == ["Lights"])
    await eventually(lambda: not status.waits_for_clock and status.waiting == "")


async def test_run_anyway_is_taken_up_while_it_waits(unset, devices, make):
    steered = make("lights", CLOCKED)
    lights = function(devices, "Lights", "lights", period=60)
    await unset.start()
    await eventually(lambda: unset.status_of(lights.id).waits_for_clock)
    devices.update(lights.id, options={"wait": False})
    await unset.reload(lights.id)
    await eventually(lambda: steered.runs == [("Lights", 20)])


async def test_the_daemon_sees_that_its_right_and_saves_the_time(unset, devices, system, make, monkeypatch):
    monkeypatch.setattr("mycodo.daemon.daemon._LAG_INTERVAL", 0.02)
    monkeypatch.setattr("mycodo.daemon.daemon.CLOCK_INTERVAL", 0.05)
    steered = make("lights", CLOCKED)
    function(devices, "Lights", "lights", period=60)
    await unset.start()
    await asyncio.sleep(0.15)
    assert steered.runs == [] and not system.file.exists()
    system.kernel = True
    await eventually(lambda: steered.runs == [("Lights", 20)])
    await eventually(system.file.exists)


async def test_a_clock_that_jumps_is_worked_out_again(daemon, devices, make, monkeypatch, caplog):
    monkeypatch.setattr("mycodo.daemon.daemon._LAG_INTERVAL", 0.02)
    steered = make("lights", CLOCKED)
    make("steered")
    daemon.clock = Clock(linux=False)
    function(devices, "Lights", "lights", period=60)
    other = function(devices, "Other", "steered", period=60)
    await daemon.start()
    await eventually(lambda: len(steered.runs) == 1)
    ahead = 0.0

    class Time:
        monotonic = staticmethod(real.monotonic)

        @staticmethod
        def time():
            return real.time() + ahead

    monkeypatch.setattr("mycodo.daemon.daemon.time", Time)
    await asyncio.sleep(0.1)
    assert len(steered.runs) == 1
    ahead = 3600.0
    await eventually(lambda: len(steered.runs) == 2)
    assert "clock was set +3600 seconds" in caplog.text
    await asyncio.sleep(0.1)
    assert len(steered.runs) == 2 and daemon.status_of(other.id).state == "running"


async def test_an_override_to_off_stays_until_its_known_what_time_it_is(unset, devices, valves, database):
    pump = add(devices, "Pump", settings={0: {"default": "on"}, 1: {"default": "on"}})
    old, new = pump.channels[0].id, pump.channels[1].id
    now = datetime.now(UTC)
    with database.write() as session:
        for channel, at_time in ((old, now - timedelta(hours=2)), (new, now - timedelta(minutes=10))):
            value = {"by": "kyle", "at": at_time.isoformat(), "lasts": 3600}
            session.add(DeviceState(device_id=pump.id, key=f"override:{channel}", value=value))
    await unset.start()
    await running(unset, pump)
    # Whether the hour is over isn't known, so both stay off
    for number in (0, 1):
        assert state_of(unset, pump, number).state == "off"
        assert wanted(unset, pump, number)["override"]["until"] is None
    await unset.clock_is_right()
    await at(unset, pump, "on")
    assert state_of(unset, pump, 1).state == "off"
    until = datetime.fromisoformat(wanted(unset, pump, 1)["override"]["until"])
    assert abs((until - now).total_seconds() - 3000) < 5

    def saved():
        with database.read() as session:
            return {row.key: json.loads(json.dumps(row.value)) for row in session.query(DeviceState)}

    # Saved with the time as it is now
    await eventually(lambda: 2990 < saved()[f"override:{new}"]["lasts"] <= 3001)
    assert f"override:{old}" not in saved()


async def test_one_that_was_given_while_the_clock_was_wrong_is_saved_again(unset, devices, valves, database):
    pump = add(devices, "Pump")
    await unset.start()
    await running(unset, pump)
    channel = pump.channels[0].id
    await unset.override(channel, "off", duration=600, by="kyle")

    def saved():
        with database.read() as session:
            return session.get(DeviceState, (pump.id, f"override:{channel}")).value["at"]

    # As if the clock had been years behind then
    before = saved()
    await asyncio.sleep(0.01)
    await unset.clock_is_right()
    await eventually(lambda: saved() > before)


async def test_an_override_given_with_a_wrong_clock_lasts_its_whole_time_again(unset, devices, valves, database):
    pump = add(devices, "Pump", settings={0: {"default": "on"}})
    channel = pump.channels[0].id
    # Given 5 days ago, says a clock that wasn't right, and then the power was cut
    value = {"by": "kyle", "at": (datetime.now(UTC) - timedelta(days=5)).isoformat(), "lasts": 28800, "clock": False}
    with database.write() as session:
        session.add(DeviceState(device_id=pump.id, key=f"override:{channel}", value=value))
    await unset.start()
    await running(unset, pump)
    assert state_of(unset, pump).state == "off"
    now = datetime.now(UTC)
    await unset.clock_is_right()
    await eventually(lambda: wanted(unset, pump)["override"]["until"])
    until = datetime.fromisoformat(wanted(unset, pump)["override"]["until"])
    assert abs((until - now).total_seconds() - 28800) < 5 and state_of(unset, pump).state == "off"

    def saved():
        with database.read() as session:
            return session.get(DeviceState, (pump.id, f"override:{channel}")).value

    await eventually(lambda: saved()["clock"] is True)


async def test_whether_the_clock_was_right_is_saved_with_an_override(unset, devices, valves, database):
    pump = add(devices, "Pump")
    await unset.start()
    await running(unset, pump)
    channel = pump.channels[0].id
    await unset.override(channel, "off", duration=600, by="kyle")

    def saved():
        with database.read() as session:
            return session.get(DeviceState, (pump.id, f"override:{channel}")).value["clock"]

    assert saved() is False
    await unset.clock_is_right()
    await eventually(lambda: saved() is True)
