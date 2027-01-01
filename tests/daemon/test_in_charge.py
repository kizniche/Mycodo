# The fixtures of other files are used by name
# ruff: noqa: F811
"""What a user does with a program that runs, in the daemon: Stop, a value for this step, a sensor that ticks off, and
another program."""

import asyncio
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest

from mycodo import methods as calc
from mycodo.module import ModuleError
from mycodo.registry import InvalidOptions
from mycodo.services.methods import InvalidMethod

from ..helpers import eventually
from .test_builtin_actions import builtin  # noqa: F401
from .test_methods import probe, service, tracks  # noqa: F401
from .test_outputs import add, valves  # noqa: F401
from .test_run_program import (  # noqa: F401
    brew,
    brew_day,
    clock,
    computer,
    goes_by,
    kettle,
    later_on,
    noted,
    notes,
    on,
    shows,
    tells,
)
from .test_sharing import at

pytestmark = pytest.mark.anyio

NOTHING = SimpleNamespace(measurement=None)
BOIL = {"name": "Boil", "value": 98, "length": 3600, "attended": True}
COOL = {"name": "Cool", "value": 20, "length": 3600}


def switches(devices, device, which, channel, do="on", name=None, **options):
    """An Action of a list that switches a channel until something else does."""
    options = {"channel": {"channel": channel.id}, "do": do, "lasts": "until"} | options
    action = devices.add(
        "action", "output", name=name or which, parent_id=device.id, action_list=which, options=options
    )
    devices.update(action.id, enabled=True)


async def test_stop_switches_all_of_it_off(
    daemon, devices, database, builtin, valves, notes, store, clock, service, kettle, tracks, tmp_path, computer
):
    tank = add(devices)
    pump, valve = tank.channels[0], tank.channels[1]
    # One that's left as it is goes off as well
    devices.update_channel(valve.id, settings={"default": "keep"})
    method = brew_day(service, BOIL, COOL)
    device = brew(devices, method, NOTHING)
    switches(devices, device, "begins", pump, name="Pump on")
    switches(devices, device, "begins", valve, name="Valve open")
    switches(devices, device, "goes_on", pump, name="Pump on again")
    goes_by(devices, kettle, device, method)
    await daemon.start()
    await at(daemon, tank, "on", by="Brew")
    await at(daemon, tank, "on", by="Brew", number=1)
    await eventually(lambda: tracks.answers and tracks.answers[-1].value == 98.0)
    clock.on(minutes=20)
    said = await daemon.command(device.id, "stop", {})
    assert said == 'Boil, stands since it was stopped, waits for "Resume"'
    await at(daemon, tank, "off")
    await at(daemon, tank, "off", number=1)
    await eventually(lambda: tracks.answers[-1].what is calc.Is.NOTHING)
    await noted(notes, "Step 1, Boil, begins", 'It was stopped. "Resume" goes on with step 1, Boil')
    # It stays so over a restart, and however long it takes
    clock.on(hours=5)
    computer.seconds += 5
    await daemon.stop()
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await shows(later, device, "Boil, stands since it was stopped")
        said = await later.command(device.id, "resume", {})
        # 20 minutes of it were over
        assert said == f"Boil, until {clock.now.astimezone() + timedelta(minutes=40):%Y-%m-%d %H:%M}"
        await at(later, tank, "on", by="Brew")
        await eventually(lambda: tracks.answers[-1].value == 98.0)
    finally:
        await later.stop()


async def test_what_an_action_is_in_the_middle_of_is_ended(daemon, devices, builtin, valves, notes, clock, service):
    tank = add(devices)
    device = brew(devices, brew_day(service, BOIL), NOTHING)
    soak = devices.add("action", "wait", parent_id=device.id, action_list="begins", options={"seconds": 30})
    devices.update(soak.id, enabled=True)
    switches(devices, device, "begins", tank.channels[0], name="Pump on")
    await daemon.start()
    await noted(notes, "Step 1, Boil, begins")
    await daemon.command(device.id, "stop", {})
    # Not after the wait that was begun before
    await noted(notes, 'It was stopped. "Resume" goes on with step 1, Boil')
    await at(daemon, tank, "off")


@pytest.mark.parametrize("then", ["nothing", "run", "fails"])
@pytest.mark.parametrize("command", ["stop", "begin"])
async def test_what_comes_after_an_action_that_takes_a_moment_to_end_isnt_lost(
    daemon, devices, builtin, valves, notes, clock, service, monkeypatch, command, then
):
    tank = add(devices)
    method = brew_day(service, BOIL, COOL)
    clean = service.copy(method.id, "Clean")
    service.set_rows(clean.id, [{"name": "Rinse", "value": 50, "length": 6000}])
    device = brew(devices, method, NOTHING)
    switches(devices, device, "begins", tank.channels[0], name="Pump on")
    hold, returns = notes.hold, notes.returns = threading.Event(), threading.Event()
    await daemon.start()
    await eventually(lambda: notes.ran)
    await daemon.command(device.id, command, {"program": {"method": clean.id}} if command == "begin" else {})
    await eventually(lambda: ("Step 1, Boil, begins", "stopped") in notes.ran)
    notes.ran.clear()
    # It's run meanwhile, by its time or for something else, and that can fail too
    runner = daemon._runners[device.id]
    if then == "fails":
        with monkeypatch.context() as broken:
            broken.setattr(builtin.find("function", "run_program").cls, "run", lambda self: 1 / 0)
            for failures in (1, 2):
                runner.look_again()
                await eventually(lambda wanted=failures: runner._failures >= wanted)
            assert runner.outputs.failing
    if then != "nothing":
        runs = runner.status.last_run_at
        runner.look_again()
        await eventually(lambda: runner.status.last_run_at != runs)
    assert runner.outputs.ending and not notes.ran
    hold.set()
    returns.set()
    if command == "stop":
        await noted(notes, 'It was stopped. "Resume" goes on with step 1, Boil')
        await at(daemon, tank, "off")
    else:
        await noted(notes, "Step 1, Rinse, begins")
        await at(daemon, tank, "on", by="Brew")


async def test_whats_begun_while_its_failing_and_its_actions_are_ending_runs(
    daemon, devices, builtin, valves, notes, clock, service, monkeypatch
):
    method = brew_day(service, BOIL, COOL)
    clean = service.copy(method.id, "Clean")
    service.set_rows(clean.id, [{"name": "Rinse", "value": 50, "length": 6000}])
    device = brew(devices, method, NOTHING)
    hold, returns = notes.hold, notes.returns = threading.Event(), threading.Event()
    await daemon.start()
    await eventually(lambda: notes.ran)
    await daemon.command(device.id, "stop", {})
    runner = daemon._runners[device.id]
    with monkeypatch.context() as broken:
        broken.setattr(builtin.find("function", "run_program").cls, "run", lambda self: 1 / 0)
        for failures in (1, 2):
            runner.look_again()
            await eventually(lambda wanted=failures: runner._failures >= wanted)
    await daemon.command(device.id, "begin", {"program": {"method": clean.id}})
    runner.look_again()
    await eventually(lambda: not runner.outputs.failing)
    assert runner.outputs.ending
    notes.ran.clear()
    hold.set()
    returns.set()
    await noted(notes, "Step 1, Rinse, begins")


@pytest.mark.parametrize("seen", [True, False])
async def test_stop_ends_what_the_actions_of_a_finished_one_switched(
    daemon, devices, builtin, valves, notes, clock, service, seen
):
    tank = add(devices)
    device = brew(devices, brew_day(service, COOL), NOTHING)
    switches(devices, device, "finished", tank.channels[0], name="Fan on")
    await daemon.start()
    await noted(notes, "Step 1, Cool, begins")
    clock.on(minutes=61)
    if seen:
        daemon._runners[device.id].look_again()
        await at(daemon, tank, "on", by="Brew")
    said = await daemon.command(device.id, "stop", {})
    assert said == "It's finished already, and what its Actions were at was ended"
    # Also a while later: what ran because it's finished could have switched it on after that
    await asyncio.sleep(0.5)
    await at(daemon, tank, "off")


async def test_a_value_for_this_step(daemon, devices, notes, clock, service, kettle, tracks):
    method = brew_day(service, BOIL | {"others": {"hot_water": 78}}, COOL | {"others": {"hot_water": 40}})
    device = brew(devices, method, NOTHING)
    goes_by(devices, kettle, device, method, setpoint_value="hot_water")
    await daemon.start()
    await eventually(lambda: tracks.answers and tracks.answers[-1].value == 78.0)
    # By its name, however it's written
    await daemon.command(device.id, "set_value", {"value": "hot water", "how": "number", "number": 70})
    await eventually(lambda: tracks.answers[-1].value == 70.0)
    await daemon.command(device.id, "set_value", {"value": "hot_water", "how": "nothing", "seconds": 60})
    await eventually(lambda: tracks.answers[-1].what is calc.Is.NOTHING)
    # After that time it's what the user set before
    await on(daemon, device, clock, seconds=61)
    await eventually(lambda: tracks.answers[-1].value == 70.0)
    await daemon.command(device.id, "set_value", {"value": "hot_water", "how": "program"})
    await eventually(lambda: tracks.answers[-1].value == 78.0)
    with pytest.raises(ModuleError, match='has no value called "Cold water"'):
        await daemon.command(device.id, "set_value", {"value": "Cold water", "how": "on"})
    with pytest.raises(ModuleError, match="has to be on or off"):
        await daemon.command(device.id, "set_value", {"value": "Kettle full", "how": "number", "number": 3})


async def test_a_switch_ticks_off_whats_to_do(daemon, devices, notes, clock, service, kettle):
    empty = {"text": "All in the kettle", "waits": True, "by": "kettle_full", "to": True}
    method = brew_day(service, {"name": "Transfer", "value": None, "length": 0, "tasks": [empty]}, COOL)
    # It has to be measured
    with pytest.raises(InvalidOptions, match='something to do that\'s done by "Kettle full": add the measurement'):
        brew(devices, method, NOTHING)
    full = {"measurement": kettle.device.measurements[1].id}
    kettle.cls.returns = {0: 68.0, 1: 0.0}
    device = brew(devices, method, NOTHING, others=[{"value": "kettle_full", "measurement": full}])
    tells(devices, device)
    await daemon.start()
    await noted(notes, "Step 1, Transfer, begins", "To do in step 1, Transfer: All in the kettle")
    kettle.cls.returns = {0: 68.0, 1: 1.0}
    await shows(daemon, device, "Cool, until")
    await noted(notes, "Step 1, Transfer, ends", "Step 2, Cool, begins")


async def test_another_program_is_begun(daemon, devices, builtin, valves, notes, clock, service, kettle, tracks):
    tank = add(devices)
    method = brew_day(service, BOIL, COOL, BOIL | {"name": "Again"})
    clean = service.copy(method.id, "Clean")
    service.set_rows(clean.id, [{"name": "Rinse", "value": 50, "length": 600}])
    device = brew(devices, method, NOTHING)
    switches(devices, device, "begins", tank.channels[0], name="Pump on")
    reader = goes_by(devices, kettle, device, method)
    other = service.add("program", "Its own", {"kind": "temperature"})
    service.set_rows(other.id, [{"name": "One", "value": 5, "length": 7200}])
    apart = goes_by(devices, kettle, device, other)
    await daemon.start()
    await noted(notes, "Step 1, Boil, begins")
    await daemon.command(device.id, "next_step", {})
    await daemon.command(device.id, "next_step", {})
    await shows(daemon, device, "Again, until")
    await noted(notes, "Step 1, Boil, ends", "Step 2, Cool, begins", "Step 2, Cool, ends", "Step 3, Again, begins")
    tracks.answers.clear()
    # It has fewer steps than the one it's in
    said = await daemon.command(device.id, "begin", {"program": {"method": clean.id}})
    assert said.startswith("Rinse, until ")
    await noted(notes, "Step 1, Rinse, begins")
    await eventually(lambda: 50.0 in [answer.value for answer in tracks.answers])
    assert devices.get(device.id).options["program"] == {"method": clean.id}
    # What went by the run's program has the new one, and what has one of its own keeps that
    assert devices.get(reader.id).options["setpoint_program"] == {"method": clean.id}
    assert devices.get(apart.id).options["setpoint_program"] == {"method": other.id}
    # The value of a step of the one before, at the place of this one, was never given
    assert {answer.value for answer in tracks.answers} <= {50.0, 5.0, 98.0, None}
    await on(daemon, device, clock, minutes=11)
    await shows(daemon, device, "Finished")
    # Once it's finished it's begun like any other
    assert "Boil, until" in await daemon.command(device.id, "begin", {"program": {"method": method.id}})


async def test_one_that_cant_be_begun_changes_nothing(daemon, devices, notes, clock, service, kettle, tracks):
    method = brew_day(service, BOIL | {"others": {"hot_water": 78}}, COOL)
    bare = service.add("program", "Bare", {"kind": "temperature"})
    service.set_rows(bare.id, [{"name": "One", "value": 5, "length": 7200}])
    device = brew(devices, method, NOTHING)
    goes_by(devices, kettle, device, method, setpoint_value="hot_water")
    await daemon.start()
    await shows(daemon, device, "Boil, until")
    with pytest.raises(ModuleError, match="goes by this run, and can't go by that program. The program has no such"):
        # The step before it was over in that moment: what comes with that isn't lost by it
        await noted(notes, "Step 1, Boil, begins")
        clock.on(minutes=61)
        await daemon.command(device.id, "begin", {"program": {"method": bare.id}})
    await noted(notes, "Step 1, Boil, ends", "Step 2, Cool, begins")
    await shows(daemon, device, "Cool, until")
    assert devices.get(device.id).options["program"] == {"method": method.id}


def test_a_program_that_gets_a_sensor_to_tick_off_is_refused_while_its_run_has_none(devices, notes, service, builtin):
    method = brew_day(service, BOIL)
    brew(devices, method, NOTHING)
    task = {"text": "Full", "by": "kettle_full", "to": True}
    with pytest.raises(InvalidMethod, match="Brew: The program has something to do that's done by"):
        service.set_rows(method.id, [BOIL | {"tasks": [task]}])


HOPS = {"text": "Hops", "after": 1800, "heads_up": 600, "again": 300}


def reminds(devices, device, *lists):
    for which in lists:
        note = devices.add("action", "notes", name=which, parent_id=device.id, action_list=which)
        devices.update(note.id, enabled=True)


async def test_whats_told_of_comes_again_after_a_move_back(daemon, devices, valves, notes, clock, service):
    device = brew(devices, brew_day(service, {"name": "Boil", "value": 98, "length": 3600, "tasks": [HOPS]}), NOTHING)
    reminds(devices, device, "soon", "to_do", "all_done")
    lamp = add(devices)
    switches(devices, device, "to_do", lamp.channels[0], name="Lamp on")
    await daemon.start()
    await noted(notes, "Step 1, Boil, begins")
    for _ in range(2):
        await on(daemon, device, clock, minutes=21)
        await noted(notes, "In 9 min, in step 1, Boil: Hops")
        await on(daemon, device, clock, minutes=10)
        await noted(notes, "To do in step 1, Boil: Hops")
        await at(daemon, lamp, "on", by="Brew")
        await daemon.command(device.id, "move", {"by": -31, "unit": "minutes"})
        # Nothing is to do for now
        await noted(notes, "Nothing is left to do")


@pytest.mark.parametrize("frozen", [False, True])
async def test_whats_further_away_after_more_time_is_told_of_again(daemon, devices, notes, clock, service, frozen):
    hops = HOPS | {"of": "end"}
    device = brew(devices, brew_day(service, {"name": "Boil", "value": 98, "length": 3600, "tasks": [hops]}), NOTHING)
    reminds(devices, device, "soon")
    await daemon.start()
    await noted(notes, "Step 1, Boil, begins")
    for _ in range(2):
        await on(daemon, device, clock, minutes=21)
        await noted(notes, "In 9 min, in step 1, Boil: Hops")
        if frozen:
            await daemon.command(device.id, "freeze", {})
        await daemon.command(device.id, "more_time", {"minutes": 21})
        if frozen:
            await daemon.command(device.id, "resume", {})


async def test_what_was_told_isnt_told_twice_when_it_only_comes_sooner(daemon, devices, notes, clock, service):
    device = brew(devices, brew_day(service, {"name": "Boil", "value": 98, "length": 3600, "tasks": [HOPS]}), NOTHING)
    reminds(devices, device, "soon")
    await daemon.start()
    await noted(notes, "Step 1, Boil, begins")
    await on(daemon, device, clock, minutes=21)
    await noted(notes, "In 9 min, in step 1, Boil: Hops")
    await daemon.command(device.id, "move", {"by": 2, "unit": "minutes"})
    await daemon.command(device.id, "freeze", {})
    await daemon.command(device.id, "more_time", {"minutes": 5})
    await daemon.command(device.id, "resume", {})
    await asyncio.sleep(0.3)
    assert not notes.ran


async def test_begun_again_on_a_date_nothing_is_left_to_do_until_then(daemon, devices, notes, clock, service):
    device = brew(devices, brew_day(service, {"name": "Boil", "value": 98, "length": 3600, "tasks": [HOPS]}), NOTHING)
    reminds(devices, device, "soon", "to_do", "all_done")
    await daemon.start()
    await eventually(lambda: notes.ran)
    await on(daemon, device, clock, minutes=21)
    await on(daemon, device, clock, minutes=10)
    await eventually(lambda: "To do in step 1" in str(notes.ran))
    notes.ran.clear()
    tomorrow = (clock.now + timedelta(days=1)).date()
    await daemon.command(device.id, "start_over", {"on": tomorrow.isoformat()})
    await noted(notes, "Nothing is left to do")
    notes.ran.clear()
    clock.now = clock.now.replace(hour=0, minute=0, second=5) + timedelta(days=1)
    await on(daemon, device, clock, minutes=21)
    await eventually(lambda: "in step 1, Boil: Hops" in str(notes.ran))
