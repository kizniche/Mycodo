"""The log of a program's runs: what happened between two places of one, and how it's kept."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from mycodo import methods as calc
from mycodo.db import Device, RunEntry
from mycodo.methods import Counts, Ends, Measured, Other, Program, Step, Task
from mycodo.registry import Registry
from mycodo.services import DeviceService, NotFound, ServiceError
from mycodo.services import runs as log
from mycodo.services.runs import Entry, Over, RunLog, Said, happened

BEGAN = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
LID = Task("lid", "Lid off", 300.0)
PUMP = (Other("pump", "Pump", on_off=True),)
MASH = Program(
    id="p",
    kind="temperature",
    near=1.0,
    steps=(
        Step("heat", "Heat", 0.0, value=66.0, counts=Counts.NEAR, within=600.0),
        Step("mash", "Mash", 3600.0, value=66.0, tasks=(LID,)),
        Step("drain", "Drain", 0.0, ends=Ends.USER),
    ),
    others=PUMP,
)


def after(minutes):
    return BEGAN + timedelta(minutes=minutes)


class Brew:
    """A run of a program, with what was logged of it."""

    def __init__(self, program=MASH):
        self.program, self.record, self.entries, self.last = program, None, [], 0

    def _is(self, found, now, do="", given=None):
        entries = happened(self.program, self.record, found.record, found.passed, now, do, given)
        self.record = found.record
        self.entries += entries
        return [(one.what, one.step, dict(one.more)) for one in entries]

    def tell(self, minutes, value=None):
        now = after(minutes)
        measured = Measured(value, now.timestamp()) if value is not None else None
        passed, self.last = (minutes - self.last) * 60.0, minutes
        return self._is(calc.told(self.program, self.record or calc.begin(BEGAN), now, measured, passed), now)

    def does(self, minutes, do, **given):
        now, args = after(minutes), ()
        if do == "set_value":
            found = calc.set_value(self.program, self.record, "pump", True, now, None, seconds=given.get("seconds"))
            return self._is(found, now, do, given)
        if do in ("more_time", "done"):
            args = (given.get("seconds") or given.get("task"),)
        return self._is(getattr(calc, do)(self.program, self.record, *args, now), now, do, given)


def test_a_run_from_its_beginning_to_its_end():
    brew = Brew()
    assert brew.tell(0, 20.0) == [("begins", 1, {"value": 66.0})]
    assert brew.entries[0].at == BEGAN
    assert brew.tell(1, 30.0) == []
    assert brew.tell(11, 50.0) == [("late", 1, {})]
    ended = {"how": "reached", "reached": True, "entered": BEGAN.isoformat()}
    assert brew.tell(20, 66.0) == [("ends", 1, ended), ("begins", 2, {"value": 66.0, "planned": 3600.0})]
    assert brew.tell(22) == []
    assert brew.does(30, "done", task="lid") == [("done", 2, {"task": "Lid off"})]
    assert brew.does(31, "more_time", seconds=300.0) == [("more_time", 2, {"seconds": 300.0})]
    assert brew.does(32, "freeze") == [("frozen", 2, {})]
    assert brew.does(33, "resume") == [("goes_on", 2, {})]
    assert brew.does(34, "stop") == [("stopped", 2, {})]
    assert brew.does(35, "resume") == [("goes_on", 2, {})]
    gone = brew.tell(120)
    assert [(what, step) for what, step, _ in gone] == [("ends", 2), ("begins", 3), ("waits", 3)]
    over = brew.does(121, "next_step")
    assert [(what, step, more.get("how")) for what, step, more in over] == [("ends", 3, "next"), ("finished", 0, None)]
    assert brew.record.finished is not None and brew.tell(130) == []


def test_what_wasnt_done_and_what_a_user_moves():
    brew = Brew()
    brew.tell(0, 66.0)
    brew.tell(1, 66.0)
    assert [(what, step) for what, step, _ in brew.does(20, "next_step")] == [("ends", 2), ("begins", 3), ("waits", 3)]
    assert brew.entries[-3].more["undone"] == ["Lid off"]
    back = brew.does(21, "previous_step")
    assert [(what, step) for what, step, _ in back] == [("moved", 3), ("begins", 2)]


def test_a_sensor_that_ticks_off_and_a_value_thats_set():
    full = Task("full", "Kettle full", by="", to=60.0)
    fill = Step("fill", "Fill", 3600.0, value=50.0, tasks=(full,))
    brew = Brew(Program(id="p", kind="temperature", steps=(fill,), others=PUMP))
    brew.tell(0, 20.0)
    assert brew.tell(1, 61.0) == [("done", 1, {"task": "Kettle full", "sensor": True})]
    said = brew.does(2, "set_value", value="Pump", to=True, seconds=60)
    assert said == [("set", 1, {"value": "pump", "to": True, "seconds": 60.0})]


def test_a_program_thats_changed_goes_on_in_its_step():
    program = Program(id="p", kind="temperature", steps=(Step("new", "Heat more", 7200.0, value=70.0),))
    here = calc.place(MASH, calc.begin(BEGAN), after(1)).record
    now = calc.place(program, calc.begin(BEGAN), after(1)).record
    entries = happened(program, here, now, (), after(1), "program")
    assert [(one.what, one.step, one.name) for one in entries] == [("program", 1, "Heat more")]


# How it's kept


@pytest.fixture
def runs(database):
    return RunLog(database)


@pytest.fixture
def devices(database):
    return DeviceService(database, Registry.with_builtin())


@pytest.fixture
def brew(database, devices):
    device = devices.add("function", "run_program", name="Brew")
    with database.write() as session:
        session.get(Device, device.id).enabled = True
    return device


def said(device, run_id="r1", entries=(("begins", 0),), **more):
    listed = tuple(Entry(after(minutes), what, "heat", 1, 1, "Heat") for what, minutes in entries)
    return Said(device.id, run_id, "p", listed[0].at if listed else BEGAN, listed, **({"keep": 3} | more))


def test_its_written_and_read(runs, brew):
    runs.write(said(brew))
    runs.write(said(brew, entries=(("reached", 5), ("ends", 6))))
    [run] = runs.of_device(brew.id)
    assert (run.id, run.began, run.ended, run.how, run.entries) == ("r1", BEGAN, None, "", 3)
    assert [(one.what, one.at, one.name) for one in runs.entries("r1")] == [
        ("begins", BEGAN, "Heat"),
        ("reached", after(5), "Heat"),
        ("ends", after(6), "Heat"),
    ]
    runs.write(said(brew, entries=(("finished", 7),), ended=after(7), how=Over.FINISHED))
    assert runs.get("r1").ended == after(7) and runs.get("r1").how == "finished"


def test_one_that_begins_ends_the_one_before_and_the_oldest_goes(runs, brew, database):
    for number in range(5):
        runs.write(said(brew, f"r{number}", (("begins", number),)))
    listed = runs.of_device(brew.id)
    assert [(one.id, one.ended, one.how) for one in listed] == [
        ("r4", None, ""),
        ("r3", after(4), "again"),
        ("r2", after(3), "again"),
    ]
    assert runs.count(brew.id) == 3 and len(runs.of_device(brew.id, 1)) == 1
    with database.read() as session:
        assert session.scalar(select(func.count()).select_from(RunEntry)) == 3
    # None are to be kept: another isn't logged, and one that is stays complete
    runs.write(said(brew, "r9", (("begins", 9),), keep=0))
    runs.write(said(brew, "r4", (("reached", 9),), keep=0))
    assert runs.count(brew.id) == 3 and len(runs.entries("r4")) == 2


def test_of_one_with_very_many_the_newest_stay(runs, brew, monkeypatch):
    monkeypatch.setattr(log, "ENTRIES_MOST", 10)
    for number in range(8):
        runs.write(said(brew, entries=(("begins", number), ("ends", number))))
    left = runs.entries("r1")
    assert len(left) == 10 and left[-1].at == after(7) and runs.get("r1").entries == 16


def test_its_over_as_its_function_is_deactivated(runs, brew, devices):
    runs.write(said(brew))
    devices.update(brew.id, enabled=False)
    run = runs.get("r1")
    assert run.how == "off" and run.ended is not None
    # What the daemon had still to write comes after that
    runs.write(said(brew, entries=(("reached", 5),)))
    runs.write(said(brew, "r2"))
    assert runs.get("r1").how == "off" and runs.count(brew.id) == 1
    devices.delete(brew.id)
    assert runs.of_device(brew.id) == []


def test_whats_logged_with_a_wrong_clock_is_moved_as_its_put_right(runs, brew):
    ends = Entry(after(1), "ends", "heat", 1, 1, "Heat", {"entered": BEGAN.isoformat()})
    runs.write(Said(brew.id, "r1", "p", BEGAN, (Entry(BEGAN, "begins"), ends), keep=3, clock_right=False))
    runs.clock_was_set(["r1", "gone"], 1800.0, False)
    runs.clock_was_set(["r1"], 1800.0, True)
    runs.write(said(brew, entries=(("reached", 70),)))
    # Once only, and not what was logged by a clock that was right
    runs.clock_was_set(["r1"], 3600.0, True)
    assert runs.get("r1").began == after(60)
    begins, ended, reached = runs.entries("r1")
    assert (begins.at, ended.at, reached.at) == (after(60), after(61), after(70))
    assert ended.more == {"entered": after(60).isoformat()}


def test_a_note_and_deleting(runs, brew):
    runs.write(said(brew))
    assert runs.write_note("r1", " A bit too hot ").note == "A bit too hot"
    with pytest.raises(ServiceError, match="characters at most"):
        runs.write_note("r1", "x" * 5001)
    with pytest.raises(ServiceError, match="still runs"):
        runs.delete("r1")
    runs.write(said(brew, entries=(("finished", 7),), ended=after(7), how=Over.FINISHED))
    runs.delete("r1")
    with pytest.raises(NotFound):
        runs.get("r1")


def test_it_knows_what_its_values_went_by(runs, brew, database):
    with database.write() as session:
        device = session.get(Device, brew.id)
        others = [{"value": "pump", "measurement": {"measurement": "m2"}}, {"value": "x", "measurement": None}]
        device.options = {"measurement": {"measurement": "m1"}, "others": others}
    runs.write(said(brew))
    assert runs.get("r1").measured == ("m1", "m2")


def test_one_that_begins_by_a_clock_thats_behind_isnt_the_oldest_that_goes(runs, brew):
    for number in range(3):
        at = BEGAN + timedelta(hours=number)
        begins = (Entry(at, "begins", "s", 1, 1, "Step"),)
        runs.write(Said(brew.id, f"old{number}", "p", at, begins, at + timedelta(minutes=5), Over.FINISHED, keep=3))
    at = BEGAN - timedelta(days=365)
    runs.write(Said(brew.id, "new", "p", at, (Entry(at, "begins", "s", 1, 1, "Step"),), keep=3, clock_right=False))
    runs.write(Said(brew.id, "new", "p", at, (Entry(at, "reached", "s", 1, 1, "Step"),), keep=3))
    assert {one.id for one in runs.of_device(brew.id)} == {"old1", "old2", "new"}
    assert len(runs.entries("new")) == 2


def test_the_end_of_a_run_is_moved_with_the_clock_too(runs, brew):
    behind, hour = timedelta(days=100), timedelta(hours=1)
    begins = (Entry(BEGAN, "begins", "s", 1, 1, "Step"),)
    runs.write(Said(brew.id, "before", "p", BEGAN, begins, keep=5))
    # Another began by a clock that was 100 days behind, and it was through before that was put right
    wrong = BEGAN + hour - behind
    runs.write(Said(brew.id, "before", "p", wrong, (), wrong, Over.AGAIN, clock_right=False))
    done = (Entry(wrong, "begins", "s", 1, 1, "Step"), Entry(wrong + hour, "finished"))
    runs.write(Said(brew.id, "then", "p", wrong, done, wrong + hour, Over.FINISHED, keep=5, clock_right=False))
    runs.clock_was_set(["before", "then"], behind.total_seconds(), True)
    then, before = runs.of_device(brew.id)
    assert (before.began, before.ended) == (BEGAN, BEGAN + hour)
    assert (then.began, then.ended) == (BEGAN + hour, BEGAN + 2 * hour)
    # Once is enough
    runs.clock_was_set(["then"], behind.total_seconds(), True)
    assert runs.of_device(brew.id)[0].ended == BEGAN + 2 * hour
