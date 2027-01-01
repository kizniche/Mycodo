"""The log of a program's runs: what happened in each, from its first step to its end.

The daemon says what happened whenever it writes a run's place down (``happened()``, ``mycodo.daemon.methods``), so it's
logged also while nobody looks. What was measured isn't in it: that's stored with the measurements, and a run knows
from when to when each of its steps was.

A run is over when it's finished, and also when it's begun anew, when another program is picked that doesn't go on at
its place, and when its Function is deactivated.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from mycodo import methods as calc
from mycodo.db import Database, Device, ProgramRun, RunEntry
from mycodo.db import Method as MethodRow
from mycodo.methods import Passed, Program, Record
from mycodo.methods.program import nominal
from mycodo.services.devices import NotFound, ServiceError, runs_are_over

# What's kept of a run's place says which run of the log it is, under this
LOG: Final = "log"
# Entries kept of one run: of a program that repeats every minute for a year, the newest
ENTRIES_MOST = 5000
NOTE_MOST = 5000
# In an entry from while the clock wasn't right
CLOCK: Final = "clock"


class What(StrEnum):
    """What an entry is about."""

    BEGINS = "begins"
    ENDS = "ends"
    # What it waited for was reached. It wasn't in the time it should have been.
    REACHED = "reached"
    LATE = "late"
    DONE = "done"
    # It stands at the step's end, until "Next step" or until what's to do is done
    WAITS = "waits"
    FROZEN = "frozen"
    STOPPED = "stopped"
    # It stands since the step lasted the longest it can, or since Mycodo was off
    TOO_LONG = "too_long"
    OFF = "off"
    GOES_ON = "goes_on"
    SET = "set"
    MORE_TIME = "more_time"
    # Put into another step, or to another time of the one it's in
    MOVED = "moved"
    # The program was changed, or another picked that goes on at its place
    PROGRAM = "program"
    FINISHED = "finished"


class Over(StrEnum):
    """How a run was over."""

    FINISHED = "finished"
    AGAIN = "again"
    OFF = "off"


# What puts a run somewhere else
MOVES = ("previous_step", "at_day", "moved")
# Its program is another now, or was changed
PICKED: Final = "program"


@dataclass(frozen=True, slots=True)
class Entry:
    at: datetime
    what: What | str
    # The step's ID, its number and the round, both from 1, and what it's called
    step_id: str = ""
    step: int = 0
    round: int = 0
    name: str = ""
    more: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Said:
    """What the daemon says of a run, to be logged."""

    device_id: str
    run_id: str
    method_id: str
    began: datetime
    entries: tuple[Entry, ...] = ()
    # When it was over, and how. None: it runs
    ended: datetime | None = None
    how: str = ""
    # So many runs of the device are kept. 0: this one isn't logged unless it is already
    keep: int = 0
    # Whether the clock was right then. What's logged by one that wasn't is moved along once it is.
    clock_right: bool = True


@dataclass(frozen=True, slots=True)
class RunInfo:
    id: str
    device_id: str
    method_id: str
    program: str
    settings: Mapping[str, Any]
    began: datetime
    ended: datetime | None
    how: str
    measured: tuple[str, ...]
    note: str
    # How many entries it had, with those that aren't kept any more
    entries: int


def _step(program: Program, record: Record) -> tuple[str, int, int, str]:
    index = min(record.number, len(program.steps) - 1)
    return program.steps[index].id, index + 1, record.round + 1, program.steps[index].name


def _planned(program: Program, record: Record) -> dict[str, Any]:
    """What the program has for a step, as it begins: it can be changed later."""
    step = program.steps[min(record.number, len(program.steps) - 1)]
    planned: dict[str, Any] = {"value": step.value}
    if nominal(step):
        planned["planned"] = nominal(step)
    if others := {name: value for name, value in step.others if value is not None}:
        planned["others"] = others
    return planned


def happened(
    program: Program,
    before: Record | None,
    after: Record,
    passed: Sequence[Passed],
    now: datetime,
    do: str = "",
    given: Mapping[str, Any] | None = None,
    off: float | None = None,
) -> list[Entry]:
    """What happened to a run between two of its places, in its order.

    :param before: None: it began since
    :param do: what a user did for it, as ``mycodo.module.program`` calls it, with what was ``given``
    :param off: for how many seconds Mycodo was off before it went on by itself
    """
    if after.entered is None:
        return []
    if do == PICKED and before is not None:
        # Where it goes on, the step it's in is the one it was in, whatever its ID is now
        before = replace(before, step=after.step, number=after.number, round=after.round)
    given, texts = given or {}, {task.id: task.text for step in program.steps for task in step.tasks}
    was = calc.Soak.of_more(before.more) if before is not None else calc.Soak()
    here, found = _step(program, after), []
    begins = before is None or (before.step, before.round, before.entered) != (after.step, after.round, after.entered)
    there = _step(program, before) if before is not None else here
    if off is not None:
        found.append(Entry(now, What.OFF, *there, {"seconds": off, "went_on": True}))
    by_hand = str(given.get("task") or "") if do == "done" else ""
    if by_hand:
        found.append(Entry(now, What.DONE, *there, {"task": texts.get(by_hand, "")}))
    for one in passed:
        more: dict[str, Any] = {"how": one.ended.value, "reached": one.reached}
        more |= {"entered": one.entered.isoformat()} if one.entered is not None else {}
        more |= {"by": one.by} if one.by else {}
        more |= {"undone": [text for _, text in one.undone]} if one.undone else {}
        found.append(Entry(one.left, What.ENDS, one.step, one.number + 1, one.round + 1, one.name, more))
    if after.finished is not None:
        if before is None or before.finished is None:
            found.append(Entry(after.finished, What.FINISHED))
        return found
    if do == PICKED:
        found.append(Entry(now, What.PROGRAM, *there, {"program": program.name}))
    if do in MOVES:
        found.append(Entry(now, What.MOVED, *there))
    stood = before is not None and (was.cut or before.frozen_since is not None)
    if begins:
        found.append(Entry(after.entered, What.BEGINS, *here, _planned(program, after)))
        was = calc.Soak()
    soak = calc.Soak.of_more(after.more)
    for task in soak.done:
        if task not in was.done and task != by_hand:
            found.append(Entry(now, What.DONE, *here, {"task": texts.get(task, ""), "sensor": True}))
    if soak.reached and not was.reached:
        found.append(Entry(now, What.REACHED, *here))
    if soak.late and not was.late:
        found.append(Entry(now, What.LATE, *here))
    if after.waiting and (begins or before is None or not before.waiting):
        found.append(Entry(now, What.WAITS, *here, {"task": True} if soak.held else {}))
    if do == "set_value":
        found.append(Entry(now, What.SET, *here, _set(program, given)))
    if do == "more_time":
        found.append(Entry(now, What.MORE_TIME, *here, {"seconds": float(given.get("seconds") or 0.0)}))
    stands = soak.cut or after.frozen_since is not None
    if soak.cut and not was.cut:
        what = What.STOPPED if soak.stopped else What.TOO_LONG if soak.too_long else What.OFF
        found.append(Entry(now, what, *here, {"seconds": soak.off} if soak.off is not None else {}))
    elif stands and not stood:
        found.append(Entry(now, What.FROZEN, *here))
    if stood and not stands:
        found.append(Entry(now, What.GOES_ON, *here))
    return found


def _set(program: Program, given: Mapping[str, Any]) -> dict[str, Any]:
    named = str(given.get("value") or "").strip()
    other = next(
        (one for one in program.others if named in (one.id, one.name) or named.lower() == one.name.lower()), None
    )
    more: dict[str, Any] = {"value": other.id if other is not None and named else "", "to": given.get("to")}
    if given.get("back") is True:
        more["back"] = True
    if given.get("seconds"):
        more["seconds"] = float(given["seconds"])
    return more


def _measured(device: Device) -> list[str]:
    """The measurements that a run is told, by its Function's options."""
    options = device.options or {}
    listed = options.get("others")
    rows = [options, *(one for one in (listed if isinstance(listed, list) else ()) if isinstance(one, Mapping))]
    chosen = [one.get("measurement") for one in rows]
    return [str(one["measurement"]) for one in chosen if isinstance(one, Mapping) and one.get("measurement")]


class RunLog:
    """The runs that are kept."""

    def __init__(self, database: Database) -> None:
        self._database = database

    # What the daemon writes

    def write(self, said: Said) -> None:
        """Log what's said of a run. The first there is to say of it makes it one, and ends the one before it."""
        with self._database.write() as session:
            run = session.get(ProgramRun, said.run_id)
            if run is None:
                device = session.get(Device, said.device_id) if said.keep > 0 and said.entries else None
                if device is None or not device.enabled:
                    return
                runs_are_over(session, [device.id], said.entries[0].at, Over.AGAIN)
                run = ProgramRun(id=said.run_id, device_id=device.id, began=said.began, method_id="", program="")
                run.measured = _measured(device)
                run.entries = 0
                session.add(run)
                session.flush()
                self._make_room(session, run, said.keep)
            if any(one.what == What.BEGINS for one in said.entries):
                device = session.get(Device, said.device_id)
                gone_by = _measured(device) if device is not None else []
                run.measured = [*run.measured, *(one for one in gone_by if one not in run.measured)]
            if not run.method_id or any(one.what == What.PROGRAM for one in said.entries):
                self._goes_by(run, said.method_id, session.get(MethodRow, said.method_id))
            if run.how != Over.OFF:
                # What was still on its way as its Function was deactivated doesn't have it run again
                run.ended, run.how = said.ended, said.how
            for number, one in enumerate(said.entries, start=run.entries + 1):
                more = dict(one.more) if said.clock_right else {**one.more, CLOCK: False}
                where = {"step_id": one.step_id, "step": one.step, "round": one.round, "name": one.name}
                session.add(RunEntry(run_id=run.id, number=number, at=one.at, what=str(one.what), more=more, **where))
            run.entries += len(said.entries)
            if run.entries > ENTRIES_MOST:
                old = (RunEntry.run_id == run.id) & (RunEntry.number <= run.entries - ENTRIES_MOST)
                session.flush()
                session.execute(delete(RunEntry).where(old).execution_options(synchronize_session=False))

    @staticmethod
    def _goes_by(run: ProgramRun, method_id: str, method: MethodRow | None) -> None:
        """A run keeps the name of the program it began with, also when it goes on with another. What its values are
        called is known of both."""
        if not run.method_id:
            run.method_id = method_id
        if method is None:
            return
        options = dict(method.options or {})
        if run.method_id == method_id:
            run.program = method.name
            first, then = options, run.settings or {}
        else:
            first, then = run.settings or {}, options
        others = {str(one.get("id")): one for one in [*(then.get("others") or ()), *(first.get("others") or ())]}
        run.settings = first | ({"others": list(others.values())} if others else {})

    @staticmethod
    def _make_room(session: Session, run: ProgramRun, keep: int) -> None:
        """The oldest runs of a device go when it has more than are to be kept. Not the one that was added just now,
        which can seem to be the oldest by a clock that's behind."""
        others = select(ProgramRun.id).where(ProgramRun.device_id == run.device_id, ProgramRun.id != run.id)
        listed = session.scalars(others.order_by(ProgramRun.began.desc(), ProgramRun.id)).all()
        if old := listed[keep - 1 :]:
            session.execute(
                delete(ProgramRun).where(ProgramRun.id.in_(old)).execution_options(synchronize_session=False)
            )

    def clock_was_set(self, run_ids: Sequence[str], seconds: float, right: bool) -> None:
        """A clock that was wrong was set by so many seconds: what was logged by it is moved along.

        :param run_ids: the runs that were logged while it was wrong
        :param right: whether it's right now. If not, it can be set once more
        """
        by = timedelta(seconds=seconds)
        with self._database.write() as session:
            for run in session.scalars(select(ProgramRun).where(ProgramRun.id.in_(run_ids))):
                for one in session.scalars(select(RunEntry).where(RunEntry.run_id == run.id)):
                    if one.more.get(CLOCK) is not False:
                        continue
                    if one.what == What.FINISHED and run.ended is not None:
                        run.ended += by
                    if one.number == 1:
                        run.began += by
                    one.at += by
                    more = {name: each for name, each in one.more.items() if name != CLOCK or not right}
                    if "entered" in more:
                        more["entered"] = (datetime.fromisoformat(more["entered"]) + by).isoformat()
                    one.more = more
                if run.how == Over.AGAIN and run.ended is not None:
                    # Another began while the clock was wrong, or this one wouldn't be among them
                    run.ended += by

    # What the pages read and change

    @staticmethod
    def _info(run: ProgramRun) -> RunInfo:
        about = (run.method_id, run.program, run.settings, run.began, run.ended, run.how)
        return RunInfo(run.id, run.device_id, *about, tuple(run.measured), run.note, run.entries)

    def of_device(self, device_id: str, most: int | None = None) -> list[RunInfo]:
        """The runs of a device, the newest first."""
        with self._database.read() as session:
            asked = select(ProgramRun).where(ProgramRun.device_id == device_id)
            rows = session.scalars(asked.order_by(ProgramRun.began.desc(), ProgramRun.id).limit(most))
            return [self._info(run) for run in rows]

    def count(self, device_id: str) -> int:
        with self._database.read() as session:
            counted = select(func.count()).select_from(ProgramRun).where(ProgramRun.device_id == device_id)
            return session.scalar(counted) or 0

    def get(self, run_id: str) -> RunInfo:
        with self._database.read() as session:
            return self._info(self._found(session, run_id))

    def entries(self, run_id: str) -> list[Entry]:
        """What happened in a run, in its order."""
        with self._database.read() as session:
            rows = session.scalars(select(RunEntry).where(RunEntry.run_id == run_id).order_by(RunEntry.number))
            return [Entry(one.at, one.what, one.step_id, one.step, one.round, one.name, one.more) for one in rows]

    def write_note(self, run_id: str, note: str) -> RunInfo:
        if len(note) > NOTE_MOST:
            raise ServiceError(f"A note has {NOTE_MOST} characters at most")
        with self._database.write() as session:
            run = self._found(session, run_id)
            run.note = note.strip()
            session.flush()
            return self._info(run)

    def delete(self, run_id: str) -> None:
        with self._database.write() as session:
            run = self._found(session, run_id)
            if run.ended is None:
                raise ServiceError("It still runs: it can be deleted once it's over")
            session.delete(run)

    @staticmethod
    def _found(session: Session, run_id: str) -> ProgramRun:
        run = session.get(ProgramRun, run_id)
        if run is None:
            raise NotFound("There's no such run")
        return run
