"""Where what uses a program stands in it: read from what the daemon keeps, for the pages and the daemon.

The daemon writes a place down whenever it moves on (``mycodo.daemon.methods``), so whoever has the database
can say where a run is, also while it isn't running. Nothing here writes.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from datetime import time as time_of_day
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mycodo import methods as calc
from mycodo.db import Database, Device, DeviceState, Reference
from mycodo.methods import Answer, Is, Method, MethodError, Passed, Place, Program, Record
from mycodo.methods.program import MOST_WALKED, round_length
from mycodo.module import uptime
from mycodo.module.program import PROGRAM, RUN_MODULE, Missed
from mycodo.registry import Registry
from mycodo.registry import options as option_tools
from mycodo.registry.options import Chosen
from mycodo.services.devices import METHOD_KEY, ServiceError
from mycodo.services.methods import MethodService
from mycodo.zone import system_zone

NOT_BEGUN = "It hasn't started"

# What's kept of a place


def moment(text: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo is not None else None


def day(text: Any) -> date | None:
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def new_day(chosen: Chosen, kept: Mapping[str, Any]) -> time_of_day | None:
    """The time of day a new day begins at in a program: what's set, or midnight for one that began on a date.
    None: the time of day it began."""
    return chosen.day_begins or (time_of_day() if kept.get("starts") else None)


def record_of(kept: Mapping[str, Any], now: datetime) -> Record:
    record = kept.get("record")
    if isinstance(record, Mapping):
        return Record.from_plain(record)
    right = kept.get("clock_right") is not False
    return calc.begin(moment(kept.get("start")) or now, now=not kept.get("starts"), clock_right=right)


@dataclass(frozen=True, slots=True)
class GoneOn:
    """A place after its program was changed, or another picked."""

    record: Record
    # The steps it passed since its record was written, by the program it had, and those that were over at the
    # change
    passed: tuple[Passed, ...] = ()
    # The step it was in and the one of another program that goes on as that, by their IDs
    carried: tuple[str, str] | None = None

    def kept(self, kept: Mapping[str, Any], method_id: str, steps: int) -> dict[str, Any]:
        """What's to be kept of it now, from what was.

        :param steps: how many steps the program has
        """
        now = passed_too(kept, self.passed, steps) | {"method": method_id, "record": self.record.plain()}
        if self.carried is not None and kept.get("tells"):
            was, goes_on = self.carried
            before = {one: goes_on if other == was else other for one, other in (kept.get("carried") or {}).items()}
            now["carried"] = before | {was: goes_on}
        return now


def passed_too(kept: Mapping[str, Any], passed: Sequence[Passed], steps: int) -> dict[str, Any]:
    """What's kept of a place, with steps it passed besides: for a module that wants to know them, and what was to do
    in them and wasn't done."""
    now = dict(kept)
    if not passed:
        return now
    missed = {one.task: one for one in missed_of(kept)}
    for step in passed:
        for task, text in step.undone:
            # The one of the round before is no longer the one that's missing
            missed.pop(task, None)
            missed[task] = Missed(task, text, step.number + 1, step.name, step.round + 1)
    if missed:
        now["missed"] = [one.plain() for one in missed.values()]
    if kept.get("tells"):
        # After a long time off, those of the last round
        now["passed"] = [*(kept.get("passed") or ()), *(one.plain() for one in passed)][-steps:]
    return now


def missed_of(kept: Mapping[str, Any] | None) -> tuple[Missed, ...]:
    """What was to do in steps that are over and wasn't done, the oldest first."""
    return Missed.listed((kept or {}).get("missed"))


def missed_before(program: Program, record: Record, kept: Mapping[str, Any]) -> dict[str, Any]:
    """What's kept of a place, without what was missed in a step that begins again, or is still to come again, after it
    was put back."""
    missed, round = missed_of(kept), record.round + 1
    if not missed:
        return dict(kept)
    to_come = {task.id for step in program.steps[record.number :] for task in step.tasks}
    left = [one.plain() for one in missed if one.round < round or (one.round == round and one.task not in to_come)]
    return dict(kept) | {"missed": left}


def gone_on(
    was: Method | None,
    was_chosen: Chosen,
    to: Method | None,
    chosen: Chosen,
    kept: Mapping[str, Any],
    now: datetime,
    most: int = MOST_WALKED,
) -> GoneOn | None:
    """The place of something whose program was changed, or for which another was picked, or whose days begin at
    another time: what it had until now by the one before is written down first, or a step that was made
    shorter would have been over before the change. None when nothing of that was changed. Raises MethodError
    when another program can't go on there."""
    if not isinstance(was, Program) or not isinstance(to, Program):
        return None
    if was == to and was_chosen.day_begins == chosen.day_begins:
        return None
    record, begins = record_of(kept, now), new_day(was_chosen, kept)
    if was_chosen.method != chosen.method:
        found = calc.place(was, record, now, begins)
        record = calc.carried(was, record, to, now, begins)
        changed = found.record.step and record.step != found.record.step
        return GoneOn(record, found.passed, (found.record.step, record.step) if changed else None)
    found = calc.place(was, record, now, begins, most=most)
    record = found.record if found.behind else calc.settled(was, found.record, now, begins)
    after = calc.place(to, record, now, new_day(chosen, kept), most=most)
    return GoneOn(after.record, (*found.passed, *after.passed))


# After Mycodo was off


# When something ran last is written down once a minute, so a time off that's shorter than this, in seconds, can be a
# restart of a moment
OFF_LEAST = 120.0


@dataclass(frozen=True, slots=True)
class Ran:
    """When something that has a program with steps that wait for the measurement ran last, as it's kept under
    ``ran``: by the time the computer is on, and by the clock."""

    # Which start of the daemon it was
    run: str
    up: Any
    at: datetime | None
    # Whether the clock was right then
    right: bool

    @classmethod
    def now(cls, run: str, now: datetime, right: bool) -> "Ran":
        return cls(run, uptime.now().plain(), now, right)

    @classmethod
    def of(cls, kept: Mapping[str, Any]) -> "Ran | None":
        ran = kept.get("ran")
        if not isinstance(ran, Mapping):
            return None
        return cls(str(ran.get("run") or ""), ran.get("up"), moment(ran.get("at")), ran.get("right") is True)

    def plain(self) -> dict[str, Any]:
        at = self.at.astimezone(UTC).isoformat() if self.at is not None else None
        return {"run": self.run, "up": self.up, "at": at, "right": self.right}


def _off(ran: Ran, now: datetime, right: bool) -> float | None:
    """Seconds since something ran last. None: that isn't known."""
    off = uptime.since(ran.up)
    if off is None and ran.at is not None and ran.right and right:
        off = max((now - ran.at).total_seconds(), 0.0)
    return off


def went_on_after(kept: Mapping[str, Any], looked: Mapping[str, Any], now: datetime, right: bool) -> float | None:
    """For how many seconds Mycodo was off while a program ran that went on by itself after that. None for one that
    stands, or stood or hadn't begun before, and where it isn't known or is too short to tell from a restart.

    :param kept: its place before, and ``looked`` as ``after_off`` gave it
    """
    ran, before, after = Ran.of(kept), record_of(kept, now), record_of(looked, now)
    if ran is None or calc.Soak.of_more(before.more).cut or calc.Soak.of_more(after.more).cut:
        return None
    if before.began is None or before.finished is not None or ran.at is None or ran.at < before.began:
        return None
    off = _off(ran, now, right)
    return off if off is not None and off >= OFF_LEAST else None


def after_off(
    program: Method | None, chosen: Chosen, kept: Mapping[str, Any], now: datetime, run: str, right: bool
) -> dict[str, Any] | None:
    """What's to be kept of a place after Mycodo was off, for a program with steps that wait for the measurement:
    after a short while it goes on, and after a longer one it stands until somebody says so. How long it was is
    known by the time the computer is on. When that was started again too, by the clock, once that's right; until
    then it stands as well. In a step where somebody should be there it stands however short that was, also when it
    came to one meanwhile, or began then: at its beginning. None when there's nothing to say of it: it was looked at
    already.

    :param run: this start of the daemon
    :param right: whether the clock is right now
    """
    ran = Ran.of(kept)
    if ran is None or not isinstance(program, Program):
        return None
    if not (calc.by_measurement(program) or calc.needs_somebody(program)):
        return None
    record, zone = record_of(kept, now), now.tzinfo
    soak = calc.Soak.of_more(record.more)
    if ran.run == run and not soak.asks:
        return None
    looked = dict(kept) | {"ran": replace(ran, run=run).plain()}
    if soak.cut and not soak.asks:
        # It stood already
        return looked
    off = _off(ran, now, right)
    asks = off is None and ran.at is not None and ran.right
    if asks and soak.asks:
        return None
    since, begins = (ran.at or now).astimezone(zone), new_day(chosen, kept)
    began = record.began
    if began is not None and since < began:
        # It hadn't begun. When it hasn't yet by a clock that isn't right, it's looked at again once that's right.
        # When it has, it stands now: what doesn't wait for the clock reads it already.
        if not right and now < began:
            return None
        if not calc.attended_since(program, record, since, now, begins):
            return looked
        since = began.astimezone(zone)
    # One that goes by the clock alone goes on whatever time it was
    goes_on = not asks and (not calc.by_measurement(program) or (off is not None and off < chosen.goes_on_within))
    if goes_on and not calc.attended_since(program, record, since, now, begins):
        return looked | {"record": calc.go_on(record).plain()}
    found = calc.cut(program, record, since, off, begins, asks=asks)
    return passed_too(looked, found.passed, len(program.steps)) | {"record": found.record.plain()}


def along_with(method: Method, runs: Method | None, place: Place, now: datetime, held: Mapping[str, Method]) -> Answer:
    """What a method gives that's read by a run.

    :param runs: the run's own program. The same one is at the run's very place: a step of no time that waits to be
        reached can't be found by the program's time
    """
    if method == runs:
        return calc.value(method, now, place=place, methods=held)
    return calc.value(method, now, by=place, methods=held)


# Where each stands


@dataclass(frozen=True, slots=True)
class Standing:
    """Where a device stands in a program that's picked in one of its options."""

    device_id: str
    device_name: str
    # The option, as ``methods_chosen()`` names it, and the program
    option: str
    method_id: str
    answer: Answer
    # The run it's read by, when it is by one
    run_id: str = ""
    run_name: str = ""
    # How far it is through a round of the program, in seconds as the program has them. None: it's nowhere in it
    along: float | None = None
    # It's read by a run, and in another step or on another day of it than the run is
    apart: bool = False
    # What was to do in the steps before and wasn't done, until it's over
    missed: tuple[Missed, ...] = ()


@dataclass(frozen=True, slots=True)
class RunNow:
    """A run as it is now, with what its program is drawn from."""

    program: Program
    held: Mapping[str, Method]
    now: datetime
    # None for both while it isn't active, and the place also before anything is known of it
    standing: Standing | None = None
    place: Place | None = None
    day_begins: time_of_day | None = None


@dataclass(frozen=True, slots=True)
class _One:
    """A method that's picked in an option of an active device, and what's kept of its place."""

    device: Device
    option: str
    chosen: Chosen
    method: Method
    held: Mapping[str, Method]
    kept: Mapping[str, Any] | None


class Places:
    def __init__(
        self,
        database: Database,
        registry: Registry,
        methods: MethodService,
        now: Callable[[], datetime] = lambda: datetime.now(system_zone()),
    ) -> None:
        self._database, self._registry, self._methods, self._now = database, registry, methods, now

    def of_method(self, method_id: str) -> list[Standing]:
        """Where each active device stands that has this program picked."""
        now = self._now()
        with self._database.read() as session:
            return [self._stands(session, one, now) for one in self._that_pick(session, method_id)]

    def after(self, method_id: str, changed: Method, held: Mapping[str, Method]) -> list[tuple[Standing, Standing]]:
        """Where each of those stands now, and where it would once the program is changed to that. Also what
        reads another program by a run of this one: it goes by the run's time, which is another one then.

        :param changed: the program as it would be, and in ``held`` every method it would hold
        """
        now, found = self._now(), []
        with self._database.read() as session:
            picking = self._that_pick(session, method_id)
            for one in picking:
                then = replace(one, method=changed, held=held)
                if not one.chosen.by:
                    then = replace(then, kept=self._kept_after(one, changed, now))
                by = changed if one.chosen.by else None
                found.append((self._stands(session, one, now), self._stands(session, then, now, by)))
            for run in picking:
                if run.device.module != RUN_MODULE:
                    continue
                for one in self._that_read_by(session, run.device.id):
                    if one.chosen.method != method_id and isinstance(one.method, Program):
                        found.append((self._stands(session, one, now), self._stands(session, one, now, changed)))
        return found

    @staticmethod
    def _kept_after(one: _One, changed: Method, now: datetime) -> Mapping[str, Any] | None:
        """What would be kept of a place once its program is changed to that."""
        gone = gone_on(one.method, one.chosen, changed, one.chosen, one.kept, now) if one.kept is not None else None
        return one.kept if gone is None else {**(one.kept or {}), "record": gone.record.plain()}

    def of_run(self, run_id: str) -> Standing | None:
        """Where a run stands. None for one that isn't active, or isn't one."""
        found = self.run_now(run_id)
        return found.standing if found is not None else None

    def run_now(self, run_id: str, kept: Mapping[str, Any] | None = None) -> RunNow | None:
        """A run as it is now. None for a device that isn't one, or has no program.

        :param kept: what the daemon keeps of its place. What's in the database can be a minute behind for a step
            that counts by what's measured.
        """
        now = self._now()
        with self._database.read() as session:
            device = session.get(Device, run_id)
            chosen = self._chosen(device).get(PROGRAM) if device is not None and device.module == RUN_MODULE else None
            one = self._one(session, device, PROGRAM, chosen) if device is not None and chosen is not None else None
            if one is None or not isinstance(one.method, Program):
                return None
            program = one.method
            if not one.device.enabled:
                return RunNow(program, one.held, now, day_begins=one.chosen.day_begins)
            if kept is not None and kept.get("method") == one.chosen.method:
                one = replace(one, kept=kept)
            begins = new_day(one.chosen, one.kept or {})
            return RunNow(program, one.held, now, self._stands(session, one, now), self._place(one, now), begins)

    def readers(self, run_id: str) -> list[Standing]:
        """Where each active device stands that reads a method by this run. One that reads a schedule by it
        stands nowhere: that has no steps."""
        now = self._now()
        with self._database.read() as session:
            return [self._stands(session, one, now) for one in self._that_read_by(session, run_id)]

    # How

    @staticmethod
    def _owners(session: Session, points_there: Any) -> list[Device]:
        picks = select(Reference.from_device_id).where(points_there, Reference.from_device_id.is_not(None))
        wanted = select(Device).where(Device.id.in_(picks), Device.enabled).order_by(Device.position, Device.name)
        return list(session.scalars(wanted))

    def _chosen(self, device: Device) -> dict[str, Chosen]:
        module = self._registry.find(device.kind, device.module)
        return option_tools.methods_chosen(module.options, device.options) if module is not None else {}

    def _one(self, session: Session, device: Device, option: str, chosen: Chosen) -> _One | None:
        try:
            method, held = self._methods.built(chosen.method)
        except ServiceError:
            return None
        row = session.get(DeviceState, (device.id, METHOD_KEY + option))
        kept = row.value if row is not None and isinstance(row.value, dict) else None
        # Another was picked since: the daemon begins with it, or carries its place over
        kept = kept if kept is not None and kept.get("method") == chosen.method else None
        return _One(device, option, chosen, method, held, kept)

    def _that_pick(self, session: Session, method_id: str) -> list[_One]:
        found = []
        for device in self._owners(session, Reference.to_method_id == method_id):
            for option, chosen in self._chosen(device).items():
                one = self._one(session, device, option, chosen) if chosen.method == method_id else None
                if one is not None and isinstance(one.method, Program):
                    found.append(one)
        return found

    def _that_read_by(self, session: Session, run_id: str) -> list[_One]:
        found = []
        for device in self._owners(session, Reference.to_device_id == run_id):
            for option, chosen in self._chosen(device).items():
                one = self._one(session, device, option, chosen) if chosen.by == run_id else None
                if one is not None:
                    found.append(one)
        return found

    def _run(self, session: Session, run_id: str) -> _One | None:
        device = session.get(Device, run_id)
        if device is None or not device.enabled or device.module != RUN_MODULE:
            return None
        chosen = self._chosen(device).get(PROGRAM)
        return self._one(session, device, PROGRAM, chosen) if chosen is not None else None

    @staticmethod
    def _place(one: _One, now: datetime) -> Place | None:
        if one.kept is None or not isinstance(one.method, Program):
            return None
        return calc.place(one.method, record_of(one.kept, now), now, new_day(one.chosen, one.kept))

    def _stands(self, session: Session, one: _One, now: datetime, changed: Method | None = None) -> Standing:
        """
        :param changed: the program its run would have
        """
        by, name, apart, place = one.chosen.by, "", False, None
        if by:
            row, run = session.get(Device, by), self._run(session, by)
            name = row.name if row is not None else ""
            if run is not None and changed is not None and run.chosen.method == changed.id and run.kept is not None:
                run = replace(run, method=changed, kept=self._kept_after(run, changed, now))
            place = self._place(run, now) if run is not None else None
            if place is None or place.what is Is.NOT_STARTED:
                answer = Answer(Is.NOT_STARTED, why=f"Waiting for {name}")
            else:
                answer = along_with(one.method, run.method if run is not None else None, place, now, one.held)
                its = calc.value(run.method, now, place=place, methods=run.held).stands if run is not None else None
                stands = answer.stands
                if stands is not None and its is not None:
                    where = [(at.number, at.round, at.day, at.finished) for at in (stands, its)]
                    apart = where[0] != where[1]
        else:
            place = self._place(one, now)
            answer = Answer(Is.NOT_STARTED, why=NOT_BEGUN)
            if place is not None:
                answer = calc.value(one.method, now, place=place, methods=one.held)
        along, length = None, round_length(one.method) if isinstance(one.method, Program) else 0.0
        if place is not None and answer.stands is not None and not answer.stands.finished and length > 0:
            along = max(place.time - (answer.stands.round - 1) * length, 0.0)
        # Those of a run are the run's
        missed = missed_of(one.kept) if not by and answer.stands is not None and not answer.stands.finished else ()
        picked = one.chosen.method
        return Standing(one.device.id, one.device.name, one.option, picked, answer, by, name, along, apart, missed)


__all__ = [
    "MethodError",
    "Places",
    "Ran",
    "RunNow",
    "Standing",
    "after_off",
    "along_with",
    "day",
    "gone_on",
    "missed_before",
    "missed_of",
    "moment",
    "new_day",
    "record_of",
]
