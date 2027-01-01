# The fixtures of other files are used by name
# ruff: noqa: F811
"""The Function that runs a program, in the daemon: its place, its commands, its Actions one after the other."""

import asyncio
import contextlib
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from mycodo import methods as calc
from mycodo.daemon.api import create_app
from mycodo.daemon.daemon import Daemon
from mycodo.db import Device, DeviceState
from mycodo.module import ModuleError, uptime
from mycodo.registry import InvalidOptions
from mycodo.services.devices import METHOD_KEY, RECORDED_KEY, InUse
from mycodo.services.places import Places

from ..helpers import eventually
from .test_builtin_actions import builtin, made  # noqa: F401
from .test_functions import system  # noqa: F401
from .test_methods import Time, probe, saved, service, temperature, tracks, unset  # noqa: F401

pytestmark = pytest.mark.anyio

NOTES = """
import time

from mycodo.module import Action

MODULE = {"kind": "action", "id": "notes", "name": "Notes", "applies_to": ["function"]}


class Notes(Action):
    ran = []
    takes = 0.0
    hold = returns = None

    def run(self, values):
        Notes.ran.append((values["message"], "starts"))
        time.sleep(Notes.takes)
        while Notes.hold is not None and not Notes.hold.is_set():
            self.sleep(0.01)
            if self.stopping:
                Notes.ran.append((values["message"], "stopped"))
                if Notes.returns is not None:
                    Notes.returns.wait(5)
                return "Stopped"
        Notes.ran.append((values["message"], "done"))
        return "Noted"
"""


@pytest.fixture
def notes(builtin, write_module):
    return builtin.add_file(write_module(NOTES, "notes.py"), "builtin").cls


@pytest.fixture
def clock(daemon, monkeypatch):
    time = Time()

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return time.now.astimezone(tz)

    monkeypatch.setattr(daemon.methods, "now", lambda *_: time.now)
    monkeypatch.setattr("mycodo.services.devices.datetime", Now)
    return time


@pytest.fixture
def grow(service):
    """2 days at 24, 3 at 22 and 4 at 18."""
    steps = [("Germinate", 2, 24), ("Vegetative", 3, 22), ("Flower", 4, 18)]
    return program(service, "Grow", steps)


def program(service, name, steps, kind="temperature", **options):
    made = service.add("program", name, {"kind": kind} | options)
    rows = [{"name": name, "length": days, "counted": "days", "value": value} for name, days, value in steps]
    return service.set_rows(made.id, rows)


def calc_program(made):
    """A program of whole days, as it's worked with."""
    steps = [calc.Step(row.id, "", row.options["length"], calc.Counted.DAYS, value=1.0) for row in made.rows]
    return calc.Program(id=made.id, name=made.name, steps=tuple(steps))


def run(devices, method, name="Tent 1", enabled=True, **options):
    device = devices.add("function", "run_program", name=name, options={"program": {"method": method.id}} | options)
    for which in ("begins", "ends", "finished"):
        note = devices.add("action", "notes", name=which, parent_id=device.id, action_list=which)
        devices.update(note.id, enabled=True)
    return devices.update(device.id, enabled=enabled)


async def noted(notes, *messages):
    """Wait for the Actions that are to run, and compare what each was run for."""
    await eventually(lambda: sum(what == "done" for _, what in notes.ran) >= len(messages))
    assert tuple(message for message, what in notes.ran if what == "done") == messages
    notes.ran.clear()


async def shows(daemon, device, text):
    with contextlib.suppress(AssertionError):
        await eventually(lambda: text in (daemon.status_of(device.id).doing or ""))
    assert text in daemon.status_of(device.id).doing, daemon.status_of(device.id)


def local(*moment):
    """A moment of the zone the tests' clock is in, as it's shown in this computer's."""
    return f"{datetime(*moment, tzinfo=UTC).astimezone():%Y-%m-%d %H:%M}"


async def on(daemon, device, clock, **more):
    clock.on(**more)
    daemon._runners[device.id].look_again()


async def test_it_runs_through_its_steps(daemon, devices, notes, clock, grow, store):
    device = run(devices, grow)
    await daemon.start()
    await shows(daemon, device, "Day 1 of 9, Germinate, day 1 of 2, until 2026-03-03 ")
    await noted(notes, "Step 1, Germinate, begins")
    await on(daemon, device, clock, days=2, seconds=1)
    await shows(daemon, device, "Day 3 of 9, Vegetative, day 1 of 3")
    await noted(notes, "Step 1, Germinate, ends", "Step 2, Vegetative, begins")
    await on(daemon, device, clock, days=7)
    await shows(daemon, device, "Finished 2026-03-10 ")
    # Two passed at once: late, so it's what it is now
    await noted(notes, "It's finished")
    value = devices.get(device.id).measurements[3]
    assert (value.kind, value.storage_unit) == ("temperature", "celsius")
    # At its end there's no value
    await eventually(lambda: set(store._series.get(value.id, {}).values()) == {24.0, 22.0})


async def test_its_commands(daemon, devices, notes, clock, grow):
    device = run(devices, grow)
    await daemon.start()
    await shows(daemon, device, "Germinate")
    await noted(notes, "Step 1, Germinate, begins")

    async def does(command, **fields):
        return await daemon.command(device.id, command, fields)

    assert (await does("freeze")).endswith("day 1 of 2, frozen")
    clock.on(days=5)
    assert (await does("resume")).startswith("Day 1 of 9, Germinate")
    assert (await does("next_step")).startswith("Day 3 of 9, Vegetative, day 1 of 3")
    await noted(notes, "Step 1, Germinate, ends", "Step 2, Vegetative, begins")
    assert (await does("at_day", day=7)).startswith("Day 7 of 9, Flower, day 2 of 4")
    await noted(notes, "Step 3, Flower, begins")
    assert (await does("move", by=-1, unit="days")).startswith("Day 6 of 9, Flower, day 1 of 4")
    assert (await does("previous_step")).startswith("Day 3 of 9, Vegetative, day 1 of 3")
    await noted(notes, "Step 2, Vegetative, begins")
    with pytest.raises(ModuleError, match="9"):
        await does("at_day", day=400)
    assert (await does("start_over")).startswith("Day 1 of 9, Germinate")
    await noted(notes, "Step 1, Germinate, begins")
    # On a date: nothing until then
    assert (await does("start_over", on="2026-04-01")) == f"Starts {local(2026, 4, 1)}"
    with pytest.raises(ModuleError, match="hasn't started"):
        await does("next_step")
    assert notes.ran == []


async def test_every_step_that_passed_is_seen_to_in_order(daemon, devices, notes, clock, grow):
    notes.takes = 0.05
    device = run(devices, grow, after_time_off="every")
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await on(daemon, device, clock, days=6)
    await eventually(lambda: len(notes.ran) == 8)
    # Each is done before the next begins, over the lists
    assert [what for _, what in notes.ran] == ["starts", "done"] * 4
    passed = ["Step 1, Germinate, ends", "Step 2, Vegetative, begins", "Step 2, Vegetative, ends"]
    await noted(notes, *passed, "Step 3, Flower, begins")
    # And none once it's deactivated
    notes.takes = 0.3
    await daemon.command(device.id, "start_over", {})
    await on(daemon, device, clock, days=6)
    await eventually(lambda: notes.ran)
    devices.update(device.id, enabled=False)
    await daemon.reload(device.id)
    begun = len(notes.ran)
    await asyncio.sleep(0.5)
    assert len(notes.ran) <= begun + 1


async def test_it_goes_on_after_a_restart(daemon, devices, database, builtin, store, notes, clock, grow, tmp_path):
    device = run(devices, grow)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await daemon.stop()
    clock.on(days=2, hours=5)
    later = Daemon(database, builtin, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.methods.now = lambda *_: clock.now
    await later.start()
    try:
        await shows(later, device, "Day 3 of 9, Vegetative, day 1 of 3")
        await noted(notes, "Step 1, Germinate, ends", "Step 2, Vegetative, begins")
    finally:
        await later.stop()


async def test_it_starts_on_a_date(daemon, devices, database, notes, clock, grow, monkeypatch):
    device = run(devices, grow, starts_on="2026-03-05")
    await daemon.start()
    await shows(daemon, device, f"Starts {local(2026, 3, 5)}")
    assert notes.ran == []
    # Another date, and a time of day it begins at
    for options, starts in (
        ({"starts_on": "2026-03-07"}, local(2026, 3, 7)),
        ({"starts_on": "2026-03-07", "day_begins": "06:30"}, local(2026, 3, 7, 6, 30)),
        # In the past: it's on its third day
        ({"starts_on": "2026-02-27", "day_begins": "06:30"}, "Day 3 of 9, Vegetative, day 1 of 3"),
    ):
        devices.update(device.id, options={"program": {"method": grow.id}} | options)
        await daemon.reload(device.id)
        await shows(daemon, device, starts)
    await noted(notes, "Step 2, Vegetative, begins")
    # It runs now: another date is for the next time
    devices.update(device.id, options={"program": {"method": grow.id}, "starts_on": "2026-06-01"})
    await daemon.reload(device.id)
    await asyncio.sleep(0.1)
    await shows(daemon, device, "Day 3 of 9, Vegetative")


async def test_another_program_goes_on_at_its_place(daemon, devices, database, notes, clock, grow, service):
    other = program(service, "Other", [("Seed", 5, 25), ("Leaf", 5, 23), ("Bud", 5, 19)])
    short = program(service, "Short", [("Only", 5, 25)])
    device = run(devices, grow)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await on(daemon, device, clock, days=3)
    await shows(daemon, device, "Vegetative, day 2 of 3")
    await noted(notes, "Step 1, Germinate, ends", "Step 2, Vegetative, begins")
    await eventually(lambda: saved(database, device)["program"]["record"]["number"] == 1)
    with pytest.raises(InvalidOptions, match="It's in step 2, and that program has only 1"):
        devices.update(device.id, options={"program": {"method": short.id}})
    devices.update(device.id, options={"program": {"method": other.id}})
    await daemon.reload(device.id)
    await shows(daemon, device, "Day 7 of 15, Leaf, day 2 of 5")
    # It goes on as the step that has begun: a dose isn't given twice. It ends as that one.
    await on(daemon, device, clock, days=4)
    await noted(notes, "Step 2, Leaf, ends", "Step 3, Bud, begins")


@pytest.mark.parametrize(
    "how", [{"repeat": "for", "lasts": 4 * 86400}, {"repeat": "until", "until": "2026-03-05T00:00:00+00:00"}]
)
async def test_the_step_its_over_in_ends(daemon, devices, notes, clock, service, how):
    """A pump that's switched on as a step begins, and off as it ends."""
    method = program(service, "Grow", [("Germinate", 2, 24), ("Vegetative", 3, 22)], **how)
    device = run(devices, method)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await on(daemon, device, clock, days=2, seconds=1)
    await noted(notes, "Step 1, Germinate, ends", "Step 2, Vegetative, begins")
    await on(daemon, device, clock, days=2)
    await shows(daemon, device, "Finished 2026-03-0")
    await noted(notes, "Step 2, Vegetative, ends", "It's finished")


async def test_the_step_ends_too_when_its_resumed_after_the_date_it_runs_until(daemon, devices, notes, clock, service):
    until = {"repeat": "until", "until": "2026-03-05T00:00:00+00:00"}
    method = program(service, "Grow", [("Germinate", 2, 24), ("Vegetative", 3, 22)], **until)
    device = run(devices, method)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await on(daemon, device, clock, days=2, seconds=1)
    await noted(notes, "Step 1, Germinate, ends", "Step 2, Vegetative, begins")
    await daemon.command(device.id, "freeze", {})
    await on(daemon, device, clock, days=5)
    await shows(daemon, device, "frozen")
    assert notes.ran == []
    await daemon.command(device.id, "resume", {})
    await shows(daemon, device, "Finished 2026-03-0")
    await noted(notes, "Step 2, Vegetative, ends", "It's finished")


async def test_a_step_its_moved_out_of_doesnt_end(daemon, devices, notes, clock, grow):
    device = run(devices, grow)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await daemon.command(device.id, "move", {"by": 30, "unit": "days"})
    await noted(notes, "It's finished")
    assert await daemon.run_actions(device.id, "ends")
    await noted(notes, "Run now")


async def test_a_step_that_a_change_makes_shorter_ends(daemon, devices, notes, clock, grow, service):
    device = run(devices, grow)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await on(daemon, device, clock, days=3)
    await noted(notes, "Step 1, Germinate, ends", "Step 2, Vegetative, begins")
    rows = [{"id": row.id} | row.options for row in service.get(grow.id).rows]
    rows[1]["length"] = 1
    service.set_rows(grow.id, rows)
    await daemon.method_changed(grow.id)
    await shows(daemon, device, "Flower, day 1 of 4")
    await noted(notes, "Step 2, Vegetative, ends", "Step 3, Flower, begins")


async def test_actions_that_take_longer_than_the_steps(daemon, devices, notes, clock, grow, caplog):
    """What comes while they run waits. A step that's over before its turn is left out, begin and end, so it
    doesn't fall further and further behind."""
    hold = notes.hold = threading.Event()
    device = run(devices, grow)
    await daemon.start()
    await eventually(lambda: notes.ran == [("Step 1, Germinate, begins", "starts")])
    await daemon.command(device.id, "next_step", {})
    await daemon.command(device.id, "next_step", {})
    hold.set()
    await noted(notes, "Step 1, Germinate, begins", "Step 1, Germinate, ends", "Step 3, Flower, begins")
    assert "still ran: Step 2, Vegetative, begins, Step 2, Vegetative, ends" in caplog.text


async def test_or_what_is_due_ends_those_that_still_run(daemon, devices, notes, clock, grow):
    hold = notes.hold = threading.Event()
    device = run(devices, grow)
    devices.update(device.id, actions_again="start_over")
    await daemon.start()
    await eventually(lambda: notes.ran == [("Step 1, Germinate, begins", "starts")])
    await daemon.command(device.id, "next_step", {})
    # It's told to stop, and they don't wait for its time
    await eventually(lambda: ("Step 1, Germinate, ends", "starts") in notes.ran)
    assert notes.ran[1] == ("Step 1, Germinate, begins", "stopped")
    # What ends a step that began is done in any case, and a step that never had its turn is left out
    await daemon.command(device.id, "at_day", {"day": 7})
    hold.set()
    await eventually(lambda: ("Step 3, Flower, begins", "done") in notes.ran)
    assert notes.ran[2:] == [
        (f"Step {step}", what) for step in ("1, Germinate, ends", "3, Flower, begins") for what in ("starts", "done")
    ]


async def test_what_ends_a_step_isnt_lost_while_the_one_before_is_being_ended(daemon, devices, notes, clock, grow):
    hold, returns = notes.hold, notes.returns = threading.Event(), threading.Event()
    device = run(devices, grow)
    devices.update(device.id, actions_again="start_over")
    await daemon.start()
    await eventually(lambda: notes.ran == [("Step 1, Germinate, begins", "starts")])
    await daemon.command(device.id, "next_step", {})
    await eventually(lambda: notes.ran[1:] == [("Step 1, Germinate, begins", "stopped")])
    # Told to stop, and it hasn't returned: "ends" of step 1 and "begins" of step 2 wait for it
    await daemon.command(device.id, "at_day", {"day": 7})
    hold.set()
    returns.set()
    await noted(notes, "Step 1, Germinate, ends", "Step 3, Flower, begins")


@pytest.mark.parametrize("again", ["skip", "start_over"])
async def test_lists_asked_for_twice_at_once_dont_run_side_by_side(daemon, devices, notes, clock, grow, again):
    notes.takes = 0.05
    device = run(devices, grow)
    devices.update(device.id, actions_again=again)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    lists = daemon._lists[device.id]
    lists.run_in_order([("ends", {"message": "one"}), ("finished", {"message": "two"})])
    lists.run_in_order([("ends", {"message": "three"}), ("finished", {"message": "four"})])
    due = ["one", "three", "four"] if again == "start_over" else ["one", "two", "three", "four"]
    await eventually(lambda: ("four", "done") in notes.ran)
    assert notes.ran == [(one, what) for one in due for what in ("starts", "done")]


async def test_a_program_with_a_finished_method_over_it_ends_its_last_step_once(
    daemon, devices, notes, clock, service, grow
):
    empty = service.add("schedule", "No points", {"kind": "temperature", "difference": True})
    service.lay(grow.id, "plus", empty.id)
    device = run(devices, grow)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await on(daemon, device, clock, days=2, seconds=1)
    await noted(notes, "Step 1, Germinate, ends", "Step 2, Vegetative, begins")
    await on(daemon, device, clock, days=3)
    await noted(notes, "Step 2, Vegetative, ends", "Step 3, Flower, begins")
    await on(daemon, device, clock, days=4)
    await noted(notes, "Step 3, Flower, ends", "It's finished")


async def test_another_program_picked_while_mycodo_was_off(
    daemon, devices, database, builtin, store, notes, clock, grow, service, tmp_path
):
    other = program(service, "Other", [("Seed", 5, 25), ("Leaf", 5, 23), ("Bud", 5, 19)])
    device = run(devices, grow)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    await on(daemon, device, clock, days=3)
    await eventually(lambda: saved(database, device)["program"]["record"]["number"] == 1)
    await daemon.stop()
    devices.update(device.id, options={"program": {"method": other.id}})
    later = Daemon(database, builtin, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.methods.now = lambda *_: clock.now
    await later.start()
    try:
        await shows(later, device, "Day 7 of 15, Leaf, day 2 of 5")
    finally:
        await later.stop()


def test_what_it_records_is_of_the_programs_kind(devices, database, notes, grow, service):
    wet = program(service, "Wet", [("Only", 5, 60)], kind="humidity")
    plain = program(service, "Plain", [("Only", 5, 60)], kind="")
    lamp = program(service, "Lamp", [("Only", 5, True)], kind="", on_off=True)

    def kinds(device):
        value = devices.get(device.id).measurements[3]
        return value.kind, value.storage_unit

    device = run(devices, grow, enabled=False)
    assert kinds(device) == ("temperature", "celsius")
    for method, kind in (
        (lamp, ("boolean", "bool")),
        (plain, ("setpoint", "none")),
        (wet, ("humidity", "percent")),
    ):
        devices.update(device.id, options={"program": {"method": method.id}})
        assert kinds(device) == kind
    # Once it was active, its values are recorded
    devices.update(device.id, enabled=True)
    with pytest.raises(InvalidOptions, match="Tent 1 has recorded values of the kind humidity"):
        devices.update(device.id, options={"program": {"method": grow.id}})
    devices.update(device.id, enabled=False)
    with pytest.raises(InvalidOptions, match="Add another Run a Program for one of the kind temperature"):
        devices.update(device.id, options={"program": {"method": grow.id}})
    with database.read() as session:
        assert session.get(DeviceState, (device.id, RECORDED_KEY)) is not None


# What others read by a run


def in_step(devices, run, method):
    """Put a program in step with the run's own."""
    has = devices.get(run.id).options
    if has["program"] != {"method": method.id}:
        devices.update(run.id, options=has | {"in_step": [{"program": {"method": method.id}}]})


def follower(devices, probe, method, run, name="Heater", **options):
    in_step(devices, run, method)
    options |= {
        "measurement": temperature(probe),
        "setpoint_source": "program",
        "setpoint_program": {"method": method.id},
        "setpoint_run": {"device": run.id},
    }
    device = devices.add("function", "tracks", name=name, options=options)
    return devices.update(device.id, enabled=True)


@pytest.fixture
def heat(service):
    """The temperatures of a grow: as many days a step as it, and one more step than it has."""
    return program(service, "Heat", [("One", 2, 25), ("Two", 3, 23), ("Three", 4, 19)])


async def gives(tracks, value=None, why=""):
    """Wait until the one that follows was told that."""

    def so():
        answer = tracks.answers[-1] if tracks.answers else None
        return answer is not None and (answer.value, why in answer.why) == (value, True)

    with contextlib.suppress(AssertionError):
        await eventually(so)
    assert so(), tracks.answers[-1:]


async def test_one_that_reads_by_a_run_is_where_that_is(
    daemon, devices, database, notes, clock, grow, heat, tracks, probe
):
    tent = run(devices, grow)
    clock.on(hours=1)
    reads = follower(devices, probe, heat, tent)
    await daemon.start()
    await gives(tracks, 25.0)
    # At once when it's moved, though it has no period
    await daemon.command(tent.id, "at_day", {"day": 4})
    await gives(tracks, 23.0)
    answer = tracks.answers[-1]
    assert (answer.stands.name, answer.stands.day, answer.stands.run_day) == ("Two", 2, 4)
    await daemon.command(tent.id, "freeze", {})
    clock.on(days=30)
    daemon._runners[reads.id].look_again()
    await eventually(lambda: tracks.answers[-1].stands.frozen)
    assert tracks.answers[-1].value == 23.0
    await daemon.command(tent.id, "resume", {})
    await daemon.command(tent.id, "next_step", {})
    await gives(tracks, 19.0)
    # It has no place of its own, and can't change the one it reads by
    assert saved(database, reads) == {}
    with pytest.raises(ModuleError, match="read by a run"):
        daemon._runners[reads.id]._context.program("setpoint_program").next_step()


async def test_a_run_that_isnt_running_is_read_by_as_its_saved(
    daemon, devices, database, builtin, store, notes, clock, grow, heat, tracks, probe, tmp_path
):
    tent = run(devices, grow, enabled=False)
    reads = follower(devices, probe, heat, tent)
    await daemon.start()
    await gives(tracks, None, "Waiting for Tent 1")
    devices.update(tent.id, enabled=True)
    await daemon.reload(tent.id)
    await gives(tracks, 25.0)
    await eventually(lambda: saved(database, tent)["program"].get("record"))
    clock.on(days=3)
    await daemon.stop()
    tracks.answers.clear()
    # Its Function can't be started: its place counts all the same
    with database.write() as session:
        session.get(Device, tent.id).module_options_version = 99
    later = Daemon(database, builtin, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.methods.now = lambda *_: clock.now
    await later.start()
    try:
        await gives(tracks, 23.0)
        # Deactivated, it begins anew the next time: until then there's nothing to read by
        devices.update(tent.id, enabled=False)
        await later.reload(tent.id)
        await gives(tracks, None, "Waiting for Tent 1")
        assert later.status_of(reads.id).state == "running"
    finally:
        await later.stop()


async def test_a_run_on_a_date_is_waited_for(daemon, devices, notes, clock, grow, heat, tracks, probe):
    tent = run(devices, grow, starts_on="2026-03-05")
    follower(devices, probe, heat, tent)
    await daemon.start()
    await gives(tracks, None, "Waiting for Tent 1")
    assert tracks.answers[-1].next_change == datetime(2026, 3, 5, tzinfo=UTC)
    clock.on(days=4)
    await daemon.command(tent.id, "freeze", {})
    await gives(tracks, 25.0)


async def test_what_reads_by_a_run_waits_for_the_clock_with_it(unset, devices, notes, grow, heat, tracks, probe):
    """The run began before this start of Mycodo or on a date, and the clock isn't known to be right."""
    tent = run(devices, grow, starts_on="2026-03-01")
    follower(devices, probe, heat, tent, setpoint_wait_for_clock=False)
    await unset.start()
    await gives(tracks, None, "Tent 1 waits for the right time")
    with pytest.raises(ModuleError, match="waits for the right time"):
        await unset.command(tent.id, "next_step", {})
    await unset.clock_is_right()
    await eventually(lambda: tracks.answers[-1].why != "Tent 1 waits for the right time")


async def test_a_run_thats_read_by_isnt_deleted(devices, notes, grow, heat, tracks, probe):
    tent = run(devices, grow)
    reads = follower(devices, probe, heat, tent)
    with pytest.raises(InUse, match="Heater"):
        devices.delete(tent.id)
    # Something that runs no program isn't one to go by
    with pytest.raises(InvalidOptions):
        devices.update(reads.id, options=devices.get(reads.id).options | {"setpoint_run": {"device": reads.id}})
    devices.delete(reads.id)
    devices.delete(tent.id)


async def test_a_module_sees_nothing_of_what_mycodo_keeps(daemon, devices, notes, clock, grow):
    device = run(devices, grow)
    await daemon.start()
    await noted(notes, "Step 1, Germinate, begins")
    context = daemon._runners[device.id]._context
    assert not [key for key in context.run_state if "method" in key]


async def test_what_is_done_while_the_clock_is_wrong_is_moved_alone(unset, devices, database, notes, clock, grow):
    """A run from before this start, on a Pi that starts at the time it was switched off. It doesn't wait, and is
    frozen meanwhile. The clock is put right by three hours: it froze then, and the rest of its place stays."""
    device = run(devices, grow, wait_for_clock=False)
    began = clock.now
    record = calc.place(calc_program(grow), calc.begin(began), began).record
    value = {"method": grow.id, "start": began.isoformat(), "clock_right": True, "by": "before"}
    with database.write() as session:
        key = f"{METHOD_KEY}program"
        session.add(DeviceState(device_id=device.id, key=key, value=value | {"record": record.plain()}))
    await unset.start()
    clock.on(hours=1)
    await unset.command(device.id, "freeze", {})
    froze = clock.now
    await eventually(lambda: saved(database, device)["program"].get("wrong") == ["counting_since", "frozen_since"])
    place = unset._runners[device.id]._context.methods
    unset.methods.clock_was_set(3 * 3600.0, True)
    place.clock_was_set(3 * 3600.0, False)
    await eventually(lambda: "wrong" not in saved(database, device)["program"])
    after = saved(database, device)["program"]["record"]
    assert datetime.fromisoformat(after["frozen_since"]) == froze + timedelta(hours=3)
    assert datetime.fromisoformat(after["began"]) == datetime.fromisoformat(after["entered"]) == began


# Steps that wait for the measurement


@pytest.fixture
def kettle(registry, devices, probe):
    """Its temperature, which the test sets with ``reads()``."""
    devices.update(probe.id, enabled=True)
    cls = registry.find("input", "probe").cls

    def reads(celsius):
        cls.returns = {0: celsius * 1.8 + 32}

    reads(20)
    return SimpleNamespace(reads=reads, measurement=temperature(probe), device=probe, cls=cls)


@pytest.fixture
def computer(monkeypatch):
    """How long the computer has been on, set by the test."""
    now = SimpleNamespace(seconds=1000.0)
    monkeypatch.setattr(uptime, "now", lambda: uptime.Moment("this start", now.seconds))
    return now


def soaks(service, length=0.4, **options):
    """A short mash at 66, and then an hour at 98 by the clock."""
    made = service.add("program", "Mash day", {"kind": "temperature"} | options)
    rows = [
        {"name": "Mash", "length": length, "value": 66, "counts": "near"},
        {"name": "Boil", "length": 3600, "value": 98},
    ]
    return service.set_rows(made.id, rows)


def brew(devices, method, kettle, **options):
    made = run(devices, method, "Brew", enabled=False, measurement=kettle.measurement, **options)
    for which in ("reached", "stands"):
        note = devices.add("action", "notes", name=which, parent_id=made.id, action_list=which)
        devices.update(note.id, enabled=True)
    return devices.update(made.id, enabled=True)


async def later_on(daemon, database, builtin, store, clock, tmp_path):
    """Another start of the daemon."""
    later = Daemon(database, builtin, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.methods.now = lambda *_: clock.now
    await later.start()
    return later


async def test_a_step_waits_for_the_kettle(daemon, devices, database, notes, clock, service, kettle, store):
    device = brew(devices, soaks(service), kettle)
    await daemon.start()
    await shows(daemon, device, "Mash, until it's at 66 °C")
    await noted(notes, "Step 1, Mash, begins")
    # However long that takes, by any clock
    clock.on(hours=5)
    await asyncio.sleep(0.6)
    await shows(daemon, device, "Mash, until it's at 66 °C")
    kettle.reads(65.4)
    await noted(notes, "Step 1, Mash, is at 66 °C", "Step 1, Mash, ends", "Step 2, Boil, begins")
    await shows(daemon, device, "Boil, until ")
    counts = devices.get(device.id).measurements[4]
    assert counts.name == "Its time counts"
    await eventually(lambda: set(store._series.get(counts.id, {}).values()) == {0.0, 1.0})


async def test_it_says_when_there_is_no_measurement(daemon, devices, notes, clock, service, kettle):
    device = brew(devices, soaks(service, length=3600), kettle, max_age=1)
    kettle.reads(66)
    await daemon.start()
    await shows(daemon, device, "Mash, 1 h left")
    kettle.cls.returns = {}
    await eventually(lambda: "no value that's new enough" in daemon.status_of(device.id).message)
    await shows(daemon, device, "Mash, waits for the measurement, 1 h left")
    kettle.reads(66)
    await eventually(lambda: "new enough" not in daemon.status_of(device.id).message)
    await shows(daemon, device, "Mash, 1 h left")


async def test_what_goes_by_it_has_its_value_and_none_after_a_long_cut(
    daemon, devices, database, builtin, store, notes, clock, service, kettle, tracks, tmp_path, computer
):
    method = soaks(service, length=3600)
    device = brew(devices, method, kettle)
    options = {"measurement": kettle.measurement, "setpoint_source": "program"}
    options |= {"setpoint_program": {"method": method.id}, "setpoint_run": {"device": device.id}}
    reader = devices.add("function", "tracks", options=options)
    devices.update(reader.id, enabled=True)
    kettle.reads(66)
    await daemon.start()
    await shows(daemon, device, "Mash, 1 h left")
    await eventually(lambda: tracks.answers and tracks.answers[-1].value == 66.0)
    await daemon.command(device.id, "more_time", {"minutes": 30})
    await shows(daemon, device, "Mash, 1 h 30 min left")
    await daemon.stop()
    notes.ran.clear()
    assert saved(database, device)["program"]["ran"]["run"] == daemon.methods.run

    # Off for longer than it goes on by itself after
    computer.seconds += 7200
    tracks.answers.clear()
    clock.on(hours=2)
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await shows(later, device, 'Mash, stands since Mycodo was off for 2 h, waits for "Resume"')
        await noted(notes, 'Mycodo was off for 2 h. "Resume" goes on with step 1, Mash')
        await eventually(lambda: tracks.answers)
        # Nothing was switched on before that was seen
        assert {answer.what for answer in tracks.answers} == {calc.Is.NOTHING}
        # Until the sensor has measured since this start, it says that it waits for that
        assert "1 h 30 min left" in await later.command(device.id, "resume", {})
        await shows(later, device, "Mash, 1 h 30 min left")
        await eventually(lambda: tracks.answers[-1].value == 66.0)
    finally:
        await later.stop()
    # A short one: it goes on with what it had left
    computer.seconds += 60
    again = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await shows(again, device, "Mash, 1 h 30 min left")
    finally:
        await again.stop()


async def test_a_step_by_the_clock_stands_after_a_long_cut(
    daemon, devices, database, builtin, store, notes, clock, service, kettle, tmp_path, monkeypatch
):
    device = brew(devices, soaks(service, length=0), kettle, goes_on_within=0)
    kettle.reads(66)
    await daemon.start()
    await shows(daemon, device, "Boil, until ")
    clock.on(minutes=20)
    daemon._runners[device.id].look_again()
    await daemon.stop()
    clock.on(hours=3)
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await shows(later, device, "Boil, stands since Mycodo was off")
        said = await later.command(device.id, "resume", {})
        assert said == f"Boil, until {clock.now.astimezone() + timedelta(minutes=40):%Y-%m-%d %H:%M}"
    finally:
        await later.stop()


async def test_its_place_is_written_when_something_happens_and_once_a_minute(
    daemon, devices, database, notes, clock, service, kettle, monkeypatch
):
    device = brew(devices, soaks(service, length=3600), kettle)
    kettle.reads(66)
    await daemon.start()
    await shows(daemon, device, "Mash, 1 h left")
    its = daemon.methods.runs[device.id]
    written = saved(database, device)["program"]["record"]["counted"]
    await asyncio.sleep(0.5)
    # In memory it goes on, and what reads by it finds that
    assert saved(database, device)["program"]["record"]["counted"] == written
    now = daemon.methods.runs[device.id].kept["record"]["counted"]
    assert now > its.kept["record"]["counted"] or now > written + 0.2
    monkeypatch.setattr("mycodo.daemon.methods.SAVED_EVERY", 0.0)
    await eventually(lambda: saved(database, device)["program"]["record"]["counted"] > written)


async def test_a_sensor_with_noise_isnt_written_down_each_time(
    daemon, devices, database, notes, clock, service, kettle, tracks
):
    method = soaks(service, length=3600)
    device = brew(devices, method, kettle)
    options = {"measurement": kettle.measurement, "setpoint_source": "program"}
    options |= {"setpoint_program": {"method": method.id}, "setpoint_run": {"device": device.id}}
    devices.update(devices.add("function", "tracks", options=options).id, enabled=True)
    kettle.reads(66)
    await daemon.start()
    await shows(daemon, device, "Mash, 1 h left")
    await eventually(lambda: tracks.answers and tracks.answers[-1].stands.counting)
    written = saved(database, device)["program"]["record"]
    for celsius in (60, 66, 60, 66):
        kettle.reads(celsius)
        # What goes by it knows at once
        await eventually(lambda now=celsius == 66: tracks.answers[-1].stands.counting is now)
    assert saved(database, device)["program"]["record"] == written


@pytest.mark.parametrize(("off", "resumed"), [(600, False), (7200, False), (7200, True)])
async def test_the_computer_was_off_and_its_clock_is_behind_at_first(
    daemon,
    devices,
    database,
    builtin,
    store,
    notes,
    clock,
    service,
    kettle,
    tracks,
    tmp_path,
    monkeypatch,
    system,
    off,
    resumed,
):
    start = SimpleNamespace(name="one", seconds=1000.0)
    monkeypatch.setattr(uptime, "now", lambda: uptime.Moment(start.name, start.seconds))
    method = soaks(service, length=3600)
    device = brew(devices, method, kettle)
    options = {"measurement": kettle.measurement, "setpoint_source": "program"}
    options |= {"setpoint_program": {"method": method.id}, "setpoint_run": {"device": device.id}}
    devices.update(devices.add("function", "tracks", options=options).id, enabled=True)
    kettle.reads(66)
    await daemon.start()
    await shows(daemon, device, "Mash, 1 h left")
    await eventually(lambda: tracks.answers and tracks.answers[-1].value == 66.0)
    await daemon.stop()
    notes.ran.clear()
    tracks.answers.clear()

    # A Pi without a clock of its own begins at the time it was switched off
    start.name, start.seconds = "two", 20.0
    later = Daemon(database, builtin, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.methods.now = lambda *_: clock.now
    later.clock = system.clock()
    await later.start()
    try:
        await shows(later, device, "Mash, stands since Mycodo was off")
        await asyncio.sleep(0.3)
        assert not notes.ran and {answer.what for answer in tracks.answers} <= {calc.Is.NOTHING}
        if resumed:
            assert "1 h left" in await later.command(device.id, "resume", {})
            await shows(later, device, "Mash, 1 h left")
        clock.on(seconds=off)
        for one in (later.methods, *(runner._context.methods for runner in later._runners.values())):
            if one is not None:
                one.clock_was_set(float(off), one is later.methods)
        await later.clock_is_right()
        if off == 7200 and not resumed:
            await shows(later, device, 'Mash, stands since Mycodo was off for 2 h, waits for "Resume"')
            await noted(notes, 'Mycodo was off for 2 h. "Resume" goes on with step 1, Mash')
            await eventually(lambda: tracks.answers and tracks.answers[-1].what is calc.Is.NOTHING)
        else:
            # None of the time it was off, nor of what the clock was set by, is taken from the hour
            await eventually(lambda: tracks.answers and tracks.answers[-1].value == 66.0)
            await shows(later, device, "Mash, 1 h left")
    finally:
        await later.stop()


@pytest.mark.parametrize("deactivated", [False, True])
async def test_its_place_is_written_as_it_stops_and_not_once_its_deactivated(
    daemon, devices, database, notes, clock, service, kettle, deactivated
):
    device = brew(devices, soaks(service, length=3600), kettle)
    kettle.reads(66)
    await daemon.start()
    await shows(daemon, device, "Mash, 1 h left")
    written = saved(database, device)["program"]["record"]["counted"]
    await eventually(lambda: daemon.methods.runs[device.id].kept["record"]["counted"] > written + 0.1)
    assert saved(database, device)["program"]["record"]["counted"] == written
    if deactivated:
        # Its place is emptied then, and what runs of it still doesn't bring that back
        devices.update(device.id, enabled=False)
        await asyncio.sleep(0.2)
        await daemon.reload(device.id)
    await daemon.stop()
    kept = saved(database, device)
    assert kept == {} if deactivated else kept["program"]["record"]["counted"] > written + 0.1


# What's to do in a step


@pytest.fixture
def boil(service):
    """An hour that waits at its end for the lid, with hops after 10 minutes, and then half an hour."""
    made = service.add("program", "Boil", {"kind": "temperature"})
    tasks = [{"text": "Add the hops", "after": 600}, {"text": "Take the lid off", "of": "end", "waits": True}]
    steps = [
        {"name": "Boil", "length": 3600, "value": 98, "tasks": tasks},
        {"name": "Cool", "length": 1800, "value": 20},
    ]
    return service.set_rows(made.id, steps)


def tells(devices, device):
    note = devices.add("action", "notes", name="to do", parent_id=device.id, action_list="to_do")
    devices.update(note.id, enabled=True)


async def test_whats_to_do_is_told_and_done(daemon, devices, database, registry, service, notes, clock, boil):
    device = run(devices, boil, enabled=False)
    tells(devices, device)
    devices.update(device.id, enabled=True)
    await daemon.start()
    await noted(notes, "Step 1, Boil, begins")
    await on(daemon, device, clock, minutes=10)
    await noted(notes, "To do in step 1, Boil: Add the hops")
    await on(daemon, device, clock, minutes=60)
    await noted(notes, "To do in step 1, Boil: Take the lid off")
    await shows(daemon, device, 'waits until "Take the lid off" is done')
    # The hops have waited longer than the lid
    said = await daemon.command(device.id, "done", {})
    assert said.startswith('"Add the hops" is done') and "waits until" in said
    said = await daemon.command(device.id, "done", {"task": "Take the lid off"})
    assert "Cool, until" in said
    await noted(notes, "Step 1, Boil, ends", "Step 2, Cool, begins")
    assert Places(database, registry, service, lambda: clock.now).of_run(device.id).missed == ()


async def test_what_was_missed_stays_until_its_done(daemon, devices, database, registry, service, notes, clock, boil):
    device = run(devices, boil)
    await daemon.start()
    await noted(notes, "Step 1, Boil, begins")
    places = Places(database, registry, service, lambda: clock.now)
    clock.on(minutes=15)
    await daemon.command(device.id, "next_step", {})
    # A page can ask for the place as the daemon has it, which can be newer than what's saved
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://daemon") as api:
        kept = (await api.get("/runs")).json()
    assert list(kept) == [device.id]
    assert [one.text for one in places.run_now(device.id, kept[device.id]).standing.missed] == ["Add the hops"]
    # Not one of a method that isn't its any more
    assert places.run_now(device.id, {"method": "other"}).standing == places.of_run(device.id)
    # The lid hadn't come yet
    assert [(one.text, one.number, one.name) for one in places.of_run(device.id).missed] == [
        ("Add the hops", 1, "Boil")
    ]
    await daemon.command(device.id, "done", {})
    await eventually(lambda: places.of_run(device.id).missed == ())
    with pytest.raises(ModuleError, match="nothing to do now"):
        await daemon.command(device.id, "done", {})
    # Again, and it's gone with a new start
    await daemon.command(device.id, "previous_step", {})
    clock.on(minutes=15)
    await daemon.command(device.id, "next_step", {})
    await eventually(lambda: places.of_run(device.id).missed)
    await daemon.command(device.id, "start_over", {})
    await eventually(lambda: places.of_run(device.id).missed == ())
    # And when it's finished
    clock.on(minutes=15)
    await daemon.command(device.id, "next_step", {})
    await eventually(lambda: places.of_run(device.id).missed)
    clock.on(hours=1)
    assert places.of_run(device.id).answer.stands.finished and places.of_run(device.id).missed == ()


@pytest.fixture
def feed(service):
    """An hour with something to do at its beginning, again and again."""
    made = service.add("program", "Feed", {"kind": "temperature", "repeat": "forever"})
    return service.set_rows(
        made.id, [{"name": "Feed", "length": 3600, "value": 20, "tasks": [{"text": "Feed them", "after": 60}]}]
    )


async def test_done_is_for_one_round(daemon, devices, database, registry, service, notes, clock, feed):
    """The one that was missed and the one that's due have the same name, and each its own button."""
    device = run(devices, feed)
    await daemon.start()
    await noted(notes, "Step 1, Feed, begins")
    places = Places(database, registry, service, lambda: clock.now)

    def stands():
        found = places.run_now(device.id, daemon.methods.runs[device.id].kept).standing
        return [one.round for one in found.missed], [one.done for one in found.answer.stands.to_do]

    clock.on(minutes=62)
    await daemon.command(device.id, "freeze", {})
    await daemon.command(device.id, "resume", {})
    task = places.of_run(device.id).missed[0].task
    assert stands() == ([1], [False])
    await daemon.command(device.id, "done", {"task": task, "round": 1})
    assert stands() == ([], [False])
    with pytest.raises(ModuleError, match="done already"):
        await daemon.command(device.id, "done", {"task": task, "round": 1})
    clock.on(minutes=60)
    # Without a round it's the one that's due, and then the one that was missed
    await daemon.command(device.id, "done", {"task": task})
    assert stands() == ([2], [True])
    await daemon.command(device.id, "done", {"task": task})
    assert stands() == ([], [True])


async def test_a_step_that_was_missed_and_begins_again_has_it_once(
    daemon, devices, database, registry, service, notes, clock, boil
):
    device = run(devices, boil)
    await daemon.start()
    await noted(notes, "Step 1, Boil, begins")
    places = Places(database, registry, service, lambda: clock.now)
    clock.on(minutes=15)
    await daemon.command(device.id, "next_step", {"step": 1, "round": 1})
    assert [one.text for one in places.of_run(device.id).missed] == ["Add the hops"]
    # Pressed twice, or while the question was open: it's in the next step by now
    for command in ("next_step", "previous_step"):
        with pytest.raises(ModuleError, match="in another step by now"):
            await daemon.command(device.id, command, {"step": 1, "round": 1})
    with pytest.raises(ModuleError, match="in another step by now"):
        await daemon.command(device.id, "next_step", {"step": 2, "round": 2})
    await daemon.command(device.id, "previous_step", {"step": 2, "round": 1})
    assert places.of_run(device.id).missed == ()
    clock.on(minutes=15)
    await daemon.command(device.id, "next_step", {})
    await daemon.command(device.id, "move", {"by": -10, "unit": "minutes"})
    assert places.of_run(device.id).missed == ()


async def test_a_step_that_waits_for_something_goes_on_after_a_restart(
    daemon, devices, database, builtin, store, notes, clock, boil, tmp_path
):
    device = run(devices, boil)
    await daemon.start()
    await on(daemon, device, clock, minutes=70)
    await shows(daemon, device, "waits until")
    await daemon.stop()
    clock.on(hours=3)
    later = Daemon(database, builtin, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.methods.now = lambda *_: clock.now
    await later.start()
    try:
        await shows(later, device, 'waits until "Take the lid off" is done')
        assert "Cool, until" in await later.command(device.id, "done", {"task": "Take the lid off"})
    finally:
        await later.stop()


# A program with other values beside its own, and steps that end in other ways

BREW = {
    "kind": "temperature",
    "others": [{"name": "Hot water", "kind": "temperature"}, {"name": "Kettle full", "on_off": True}],
}


def brew_day(service, *steps, **options):
    return service.set_rows(service.add("program", "Brew day", BREW | options).id, list(steps))


def goes_by(devices, kettle, run, method, **options):
    """One that has its setpoint from a run."""
    in_step(devices, run, method)
    options |= {"measurement": kettle.measurement, "setpoint_source": "program"}
    options |= {"setpoint_program": {"method": method.id}, "setpoint_run": {"device": run.id}}
    device = devices.add("function", "tracks", options=options)
    return devices.update(device.id, enabled=True)


async def test_a_step_waits_for_a_switch_and_then_for_other_water(
    daemon, devices, notes, clock, service, kettle, tracks
):
    fill = {"name": "Fill", "value": None, "counts": "near", "by": "kettle_full", "others": {"kettle_full": True}}
    heat = {"name": "Heat", "value": 66, "counts": "near", "by": "hot_water", "side": "above", "length": 3600}
    method = brew_day(service, fill, heat | {"others": {"hot_water": 78}})
    full = {"measurement": kettle.device.measurements[1].id}
    others = [{"value": "kettle_full", "measurement": full}, {"value": "hot_water", "measurement": kettle.measurement}]
    device = brew(devices, method, SimpleNamespace(measurement=None), others=others)
    goes_by(devices, kettle, device, method, setpoint_value="hot_water")
    kettle.cls.returns = {0: 68.0, 1: 0.0}
    await daemon.start()
    await shows(daemon, device, 'Fill, until "Kettle full" is on')
    await eventually(lambda: tracks.answers and tracks.answers[-1].what is calc.Is.NOTHING)
    kettle.cls.returns = {0: 68.0, 1: 1.0}
    await shows(daemon, device, 'Heat, until "Hot water" is at 78 °C or more')
    messages = ["Step 1, Fill, got what it waited for", "Step 1, Fill, ends", "Step 2, Heat, begins"]
    await noted(notes, "Step 1, Fill, begins", *messages)
    await eventually(lambda: tracks.answers[-1].value == 78.0)
    # In the unit it's measured in: 194 °F is 90 °C, and hotter is no reason to wait
    kettle.cls.returns = {0: 194.0, 1: 1.0}
    await shows(daemon, device, "Heat, 1 h left")
    await noted(notes, 'Step 2, Heat: "Hot water" is at 78 °C or more')


async def test_where_somebody_should_be_there_it_stands_after_the_shortest_time_off(
    daemon, devices, database, builtin, store, notes, clock, service, kettle, tracks, tmp_path, computer
):
    boil = {"name": "Boil", "value": 98, "length": 3600, "attended": True}
    method = brew_day(service, {"name": "Heat", "value": 66, "length": 600}, boil)
    device = brew(devices, method, SimpleNamespace(measurement=None))
    goes_by(devices, kettle, device, method)
    await daemon.start()
    await shows(daemon, device, "Heat, until ")
    await daemon.stop()
    # In a step without that it goes on, by the clock
    computer.seconds += 5
    clock.on(seconds=5)
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    await shows(later, device, "Heat, until ")
    await on(later, device, clock, minutes=20)
    await shows(later, device, "Boil, until ")
    await later.stop()
    notes.ran.clear()
    tracks.answers.clear()
    computer.seconds += 5
    clock.on(seconds=5)
    again = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await shows(again, device, 'Boil, stands since Mycodo was off for 5 s, waits for "Resume"')
        await noted(notes, 'Mycodo was off for 5 s. "Resume" goes on with step 2, Boil')
        await eventually(lambda: tracks.answers)
        assert {answer.what for answer in tracks.answers} == {calc.Is.NOTHING}
        # 10 minutes and 5 seconds of it were over
        said = await again.command(device.id, "resume", {})
        ends = clock.now.astimezone() + timedelta(minutes=49, seconds=55)
        assert said == f"Boil, until {ends:%Y-%m-%d %H:%M}"
        await eventually(lambda: tracks.answers[-1].value == 98.0)
    finally:
        await again.stop()


async def test_it_doesnt_begin_by_itself_where_somebody_should_be_there(
    daemon, devices, database, builtin, store, notes, clock, service, kettle, tracks, tmp_path, computer
):
    lid = [{"text": "Take the lid off"}]
    method = brew_day(service, {"name": "Boil", "value": 98, "length": 3600, "attended": True, "tasks": lid})
    begins = clock.now + timedelta(days=1)
    device = brew(devices, method, SimpleNamespace(measurement=None), starts_on=f"{begins:%Y-%m-%d}")
    goes_by(devices, kettle, device, method)
    tells(devices, device)
    await daemon.start()
    await shows(daemon, device, "Starts ")
    await daemon.stop()
    tracks.answers.clear()
    # Its date comes while Mycodo is off
    gap = begins.replace(hour=0, minute=10, second=0, microsecond=0) - clock.now
    computer.seconds += gap.total_seconds()
    clock.on(seconds=gap.total_seconds())
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await shows(later, device, "Boil, stands since Mycodo was off for ")
        await eventually(lambda: tracks.answers)
        assert {answer.what for answer in tracks.answers} == {calc.Is.NOTHING}
        # Nor do its Actions run, or what's to do in it come
        await noted(notes, 'Mycodo was off for 12 h 10 min. "Resume" goes on with step 1, Boil')
        assert "Boil, until" in await later.command(device.id, "resume", {})
        await eventually(lambda: tracks.answers[-1].value == 98.0)
        await noted(notes, "Step 1, Boil, begins", "To do in step 1, Boil: Take the lid off")
    finally:
        await later.stop()


@pytest.mark.parametrize("known_before", [True, False])
@pytest.mark.parametrize("restarted", ["computer", "only Mycodo"])
async def test_it_doesnt_begin_by_a_clock_that_nothing_sets(
    daemon, devices, database, builtin, store, notes, clock, service, kettle, tracks, tmp_path, monkeypatch, system,
    restarted, known_before
):  # fmt: skip
    """Without a network, with "Wait until the clock is right" off."""
    start = SimpleNamespace(name="one", seconds=1000.0)
    monkeypatch.setattr(uptime, "now", lambda: uptime.Moment(start.name, start.seconds))
    method = brew_day(service, {"name": "Boil", "value": 98, "length": 3600, "attended": True})
    begins = clock.now + timedelta(days=1)
    unmeasured = SimpleNamespace(measurement=None)
    device = brew(devices, method, unmeasured, starts_on=f"{begins:%Y-%m-%d}", wait_for_clock=False)
    goes_by(devices, kettle, device, method)
    if not known_before:
        daemon.clock = system.clock()
    await daemon.start()
    await shows(daemon, device, "Starts ")
    await daemon.stop()
    tracks.answers.clear()
    gap = begins.replace(hour=0, minute=10, second=0, microsecond=0) - clock.now
    clock.on(seconds=gap.total_seconds())
    if restarted == "computer":
        start.name, start.seconds = "two", 20.0
    else:
        start.seconds += gap.total_seconds()
    later = Daemon(database, builtin, store, pending_file=tmp_path / "other.jsonl", write_interval=0.02)
    later.methods.now = lambda *_: clock.now
    later.clock = system.clock()
    await later.start()
    try:
        await shows(later, device, "Boil, stands since Mycodo was off")
        await eventually(lambda: tracks.answers)
        assert {answer.what for answer in tracks.answers} == {calc.Is.NOTHING}
        assert "Boil, until" in await later.command(device.id, "resume", {})
        await eventually(lambda: tracks.answers[-1].value == 98.0)
    finally:
        await later.stop()


async def test_done_while_it_stands_doesnt_begin_the_next_step(
    daemon, devices, database, builtin, store, notes, clock, service, kettle, tracks, tmp_path, computer
):
    empty = [{"text": "It's empty", "ends": True}]
    drain = {"name": "Drain", "value": 60, "length": 3600, "attended": True, "tasks": empty}
    method = brew_day(service, drain, {"name": "Boil", "value": 98, "length": 3600, "attended": True})
    device = brew(devices, method, SimpleNamespace(measurement=None))
    goes_by(devices, kettle, device, method)
    await daemon.start()
    await shows(daemon, device, "Drain, until")
    await noted(notes, "Step 1, Drain, begins")
    await daemon.stop()
    notes.ran.clear()
    tracks.answers.clear()
    computer.seconds += 5
    clock.on(seconds=5)
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await shows(later, device, "Drain, stands since")
        said = await later.command(device.id, "done", {})
        assert said.startswith('"It\'s empty" is done. Drain, stands since Mycodo was off')
        assert {answer.what for answer in tracks.answers} <= {calc.Is.NOTHING}
        assert "Boil, until" in await later.command(device.id, "resume", {})
        await eventually(lambda: tracks.answers[-1].value == 98.0)
        off = 'Mycodo was off for 5 s. "Resume" goes on with step 1, Drain'
        await noted(notes, off, "Step 1, Drain, ends", "Step 2, Boil, begins")
    finally:
        await later.stop()


async def test_more_time_to_wait_for_a_switch(daemon, devices, notes, clock, service, kettle, tracks):
    fill = {"name": "Fill", "value": None, "length": 0, "counts": "near", "by": "kettle_full", "longest": 600}
    method = brew_day(service, fill | {"others": {"kettle_full": True}}, {"name": "Heat", "value": 66, "length": 3600})
    full = {"measurement": kettle.device.measurements[1].id}
    others = [{"value": "kettle_full", "measurement": full}]
    device = brew(devices, method, SimpleNamespace(measurement=None), others=others)
    kettle.cls.returns = {0: 68.0, 1: 0.0}
    await daemon.start()
    await shows(daemon, device, 'Fill, until "Kettle full" is on, at most 10 min more')
    clock.on(minutes=9)
    said = await daemon.command(device.id, "more_time", {"minutes": 5})
    assert said == 'Fill, until "Kettle full" is on, at most 6 min more'
    clock.on(minutes=2)
    kettle.cls.returns = {0: 68.0, 1: 1.0}
    await shows(daemon, device, "Heat, until")


async def test_a_step_that_lasts_the_longest_it_can_stops_and_stays_so(
    daemon, devices, database, builtin, store, notes, clock, service, kettle, tracks, tmp_path, computer
):
    heat = {"name": "Heat", "value": 66, "length": 0, "counts": "near", "longest": 1800}
    method = brew_day(service, heat)
    device = brew(devices, method, kettle)
    goes_by(devices, kettle, device, method)
    await daemon.start()
    await shows(daemon, device, "Heat, until it's at 66 °C, at most 30 min more")
    await eventually(lambda: tracks.answers and tracks.answers[-1].value == 66.0)
    await noted(notes, "Step 1, Heat, begins")
    clock.on(minutes=31)
    await shows(daemon, device, 'Heat, stands since it lasted the longest it can, waits for "Resume"')
    await noted(notes, 'Step 1, Heat, took longer than it can. "Resume" gives it that time once more')
    await eventually(lambda: tracks.answers[-1].what is calc.Is.NOTHING)
    await daemon.stop()
    later = await later_on(daemon, database, builtin, store, clock, tmp_path)
    try:
        await shows(later, device, "Heat, stands since it lasted the longest it can")
        assert "at most 30 min more" in await later.command(device.id, "resume", {})
        kettle.reads(66)
        await shows(later, device, "Finished")
    finally:
        await later.stop()
