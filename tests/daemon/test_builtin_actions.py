# The fixtures of other files are used by name
# ruff: noqa: F811
"""The Actions and Functions that come with Mycodo, run by the daemon against the tests' Output."""

import asyncio
import sys
from pathlib import Path

import pytest

import mycodo.builtin
from mycodo.daemon.daemon import Daemon

from ..helpers import eventually
from .test_actions import told  # noqa: F401
from .test_outputs import add, daemon, running, state_of, valves  # noqa: F401
from .test_sharing import at

pytestmark = pytest.mark.anyio


@pytest.fixture
def builtin(registry):
    """The modules of these two kinds that come with Mycodo, beside the tests' own."""
    folder = Path(mycodo.builtin.__file__).parent
    registry.add_directory(folder / "actions", "builtin")
    registry.add_directory(folder / "functions", "builtin")
    assert registry.problems == {}
    return registry


def made(devices, kind, module, name, parent=None, no_wait=False, **options):
    """An activated device of a module that comes with Mycodo."""
    device = devices.add(kind, module, name=name, parent_id=parent.id if parent else None, options=options)
    return devices.update(device.id, enabled=True, no_wait=no_wait)


def on(channel):
    return {"channel": channel.id}


async def test_a_list_switches_waits_and_says_so(daemon, devices, valves, builtin, told):
    tank = add(devices)
    dose = made(devices, "function", "run_actions", "Dose")
    inlet = tank.channels[0]
    made(devices, "action", "output", "Open", dose, channel=on(inlet), do="on", lasts="time", duration=0.4)
    made(devices, "action", "wait", "Soak", dose, seconds=0.2)
    made(devices, "action", "log", "Say", dose, text="{name} has dosed: {message}")
    await daemon.start()
    await running(daemon, dose)
    assert await daemon.command(dose.id, "run_now", {}, by="kyle") == "Its Actions were started"
    await at(daemon, tank, "on", by="Dose")
    await eventually(lambda: "Dose: Say: Dose has dosed: " in told())
    assert "Dose: Open: On for 0.4 s" in told() and "Dose: Soak: Waited 0.2 s" in told()
    # Its time is the channel's, not the list's
    await at(daemon, tank, "off")
    # Asked again while it runs
    assert await daemon.command(dose.id, "run_now", {}) == "Its Actions were started"
    assert await daemon.command(dose.id, "run_now", {}) == "Its Actions still run: they weren't started again"


async def test_one_function_runs_another_and_stops_an_input(daemon, devices, valves, builtin, told):
    tank = add(devices)
    probe = devices.update(devices.add("input", "probe", name="Probe").id, enabled=True)
    dose = made(devices, "function", "run_actions", "Dose")
    made(devices, "action", "output", "Open", dose, channel=on(tank.channels[1]), do="on", lasts="until")
    first = made(devices, "function", "run_actions", "First")
    made(devices, "action", "command", "Run the other", first, device={"device": dose.id}, command="run_now")
    made(devices, "action", "command", "Measure", first, device={"device": probe.id}, command="measure")
    made(devices, "action", "activate", "Stop probing", first, device={"device": probe.id}, do="deactivate")
    await daemon.start()
    await running(daemon, first)
    await running(daemon, probe)
    assert await daemon.run_actions(first.id)
    await at(daemon, tank, "on", by="Dose", number=1)
    await eventually(lambda: daemon.status_of(probe.id) is None)
    assert "First: Run the other: Its Actions were started" in told()
    await eventually(lambda: "First: Stop probing: Deactivated" in told())
    assert "First: Measure: Measured" in told()
    assert "Probe: Measure now, by the action Measure of First" in told()
    assert not devices.get(probe.id).enabled


async def test_a_ramp_goes_up_in_steps_and_ends_at_a_manual_override(
    daemon, devices, valves, builtin, told, monkeypatch
):
    ramp = sys.modules[builtin.find("action", "ramp").cls.__module__]
    monkeypatch.setattr(ramp, "STEP", 0.1)
    tank = add(devices)
    dimmer = tank.channels[2]
    lights = made(devices, "function", "run_actions", "Lights")
    made(devices, "action", "ramp", "Sunrise", lights, channel=on(dimmer), to=80, over=1, lasts="until")
    await daemon.start()
    await running(daemon, lights)
    assert await daemon.run_actions(lights.id)
    await eventually(lambda: "Lights: Sunrise: From 0 to 80 % in 1 s, until something switches it" in told())
    state = state_of(daemon, tank, 2)
    assert (state.state, state.amount, state.by) == ("on", 80.0, "Lights")
    amounts = [call[2] for call in valves.calls if call[0] == 2 and call[1] == "on"]
    assert amounts == [pytest.approx(8.0 * step) for step in range(1, 11)]
    # It stays: the last step has no end
    await asyncio.sleep(0.3)
    assert state_of(daemon, tank, 2).amount == 80.0

    # Under a manual override it isn't begun, and what was asked for before counts again afterwards
    await daemon.override(dimmer.id, amount=30, duration=60, by="kyle")
    assert await daemon.run_actions(lights.id)
    await eventually(lambda: "Lights: Sunrise: Not begun: kyle set a manual override" in told())
    await daemon.give_back(dimmer.id)
    await eventually(lambda: state_of(daemon, tank, 2).amount == 80.0)

    # From what it's at now, down, and a user takes the channel over in the middle
    devices.update(
        daemon._lists[lights.id]._steps[""][0].id,
        options={
            "channel": on(dimmer),
            "to": 0,
            "over": 1,
            "lasts": "until",
        },
    )
    await daemon.reload(lights.id)
    assert await daemon.run_actions(lights.id)
    await eventually(lambda: (state_of(daemon, tank, 2).amount or 0) < 60)
    await daemon.override(dimmer.id, amount=100, duration=60, by="kyle")
    await eventually(lambda: "Lights: Sunrise: Ended at" in told())
    assert "kyle set a manual override" in told()
    await asyncio.sleep(0.3)
    assert state_of(daemon, tank, 2).amount == 100.0


@pytest.mark.parametrize("asks", [{"do": "duty", "duty": 100}, {"do": "on"}, {"do": "off"}])
async def test_a_ramp_ends_when_another_action_of_its_function_asks_for_the_channel(
    daemon, devices, valves, builtin, told, monkeypatch, asks
):
    """ "On" too, which on a dimmer is what the ramp's last step was."""
    ramp = sys.modules[builtin.find("action", "ramp").cls.__module__]
    monkeypatch.setattr(ramp, "STEP", 0.1)
    tank = add(devices)
    dimmer = tank.channels[2]
    lights = made(devices, "function", "run_actions", "Lights")
    made(devices, "action", "ramp", "Sunrise", lights, True, channel=on(dimmer), to=80, over=2, lasts="until")
    made(devices, "action", "wait", "A while", lights, seconds=0.4)
    made(devices, "action", "output", "Full", lights, channel=on(dimmer), lasts="until", **asks)
    await daemon.start()
    await running(daemon, lights)
    assert await daemon.run_actions(lights.id)
    await eventually(lambda: "Lights: Sunrise: Ended at" in told())
    assert "Lights asks for something else by now" in told()
    was = state_of(daemon, tank, 2)
    await asyncio.sleep(0.3)
    now = state_of(daemon, tank, 2)
    assert (now.state, now.amount) == (was.state, was.amount)
    assert now.state == "off" if asks["do"] == "off" else 0 < now.amount <= asks.get("duty", 40)


@pytest.mark.parametrize("lasts", [{"lasts": "until"}, {"lasts": "time", "duration": 0.3}])
async def test_a_ramp_and_what_another_functions_action_asks_for(
    daemon, devices, valves, builtin, told, monkeypatch, lasts
):
    """Of what's asked for without an end the last counts, so it ends the ramp and stays. A ramp for a time
    leaves it alone: the highest counts, and once the ramp is over, what the other asked for."""
    ramp = sys.modules[builtin.find("action", "ramp").cls.__module__]
    monkeypatch.setattr(ramp, "STEP", 0.1)
    tank = add(devices)
    dimmer = tank.channels[2]
    lights = made(devices, "function", "run_actions", "Lights")
    made(devices, "action", "ramp", "Sunrise", lights, channel=on(dimmer), to=80, over=1, **lasts)
    other = made(devices, "function", "run_actions", "Other")
    made(devices, "action", "output", "Dim", other, channel=on(dimmer), do="duty", duty=30, lasts="until")
    await daemon.start()
    await running(daemon, tank)
    await running(daemon, lights)
    await running(daemon, other)
    assert await daemon.run_actions(lights.id)
    await eventually(lambda: (state_of(daemon, tank, 2).amount or 0) > 40)
    assert await daemon.run_actions(other.id)
    if lasts["lasts"] == "until":
        await eventually(lambda: "Sunrise: Ended at" in told())
        assert "Other asked for something else" in told()
    else:
        await eventually(lambda: "Sunrise: From 0 to 80 %" in told())
    await eventually(lambda: state_of(daemon, tank, 2).amount == 30.0)
    await asyncio.sleep(0.3)
    assert state_of(daemon, tank, 2).amount == 30.0


async def test_a_timer_runs_its_actions_and_goes_on_counting_when_its_started_again(
    daemon, devices, valves, builtin, told, database, store, tmp_path
):
    tank = add(devices)
    timer = made(devices, "function", "timer", "Every hour", every=3600, first="now")
    made(devices, "action", "output", "Open", timer, channel=on(tank.channels[0]), do="on", lasts="time", duration=30)
    await daemon.start()
    await at(daemon, tank, "on", by="Every hour")
    await eventually(lambda: daemon.status_of(timer.id).doing.startswith("Ran its Actions at"))
    assert "Next at" in daemon.status_of(timer.id).doing or "Next on" in daemon.status_of(timer.id).doing
    await eventually(lambda: told().count("Every hour: Open: On for 30 s") == 1)
    # Mycodo is restarted: it's not "as soon as it's activated" again, it's what's left of its hour
    await daemon.stop()
    again = Daemon(database, builtin, store, pending_file=tmp_path / "pending.jsonl", running_file=tmp_path / "running")
    await again.start()
    try:
        await eventually(lambda: again.status_of(timer.id) is not None and again.status_of(timer.id).doing)
        await asyncio.sleep(0.3)
        assert again.status_of(timer.id).doing.startswith("Next")
        assert told().count("Every hour: Open: On for 30 s") == 1
        # Deactivated and activated: that's a new beginning
        devices.update(timer.id, enabled=False)
        await again.reload(timer.id)
        devices.update(timer.id, enabled=True)
        await again.reload(timer.id)
        await eventually(lambda: told().count("Every hour: Open: On for 30 s") == 2)
    finally:
        await again.stop()
