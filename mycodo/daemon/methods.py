"""The methods that running devices follow: read, kept at their place, and asked at the right moments.

``mycodo.methods`` works out what a method gives and knows no database and no clock. Here is what it
needs for that: the methods picked in a device's options with every method those hold, when the device
began with each, and for a program the record of its place. What's kept is in the device's saved state,
in the part that's emptied when a user deactivates it, under a key that its module neither sees nor
writes.

A device's module asks from a thread of its own, a module in a process of its own at any moment, and
the daemon's loop changes the same places when a method is changed or the system's clock is set. So
each device has a lock, held while a place is read, walked and written, and never while anything is
waited for.
"""

import dataclasses
import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from datetime import time as time_of_day
from functools import partial
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from mycodo import methods as calc
from mycodo.db import Database, DeviceState
from mycodo.methods import Answer, Cycle, Is, Method, MethodError, Passed, Place, Program, Record, Repeat, Schedule
from mycodo.module import ModuleError
from mycodo.module.program import PROGRAM, Missed
from mycodo.registry.options import Chosen
from mycodo.services import MethodService, ServiceError
from mycodo.services.devices import METHOD_KEY
from mycodo.services.places import (
    GoneOn,
    Ran,
    after_off,
    along_with,
    day,
    gone_on,
    missed_before,
    missed_of,
    moment,
    new_day,
    passed_too,
    record_of,
    went_on_after,
)
from mycodo.services.runs import LOG, PICKED, Entry, Over, RunLog, Said, What, happened
from mycodo.zone import system_zone

if TYPE_CHECKING:
    from mycodo.daemon.context import SavedState

logger = logging.getLogger(__name__)

# Seconds until a Function without a period asks again for a value that's on its way along a line
FOLLOWS_EVERY = 15.0
# Steps a place is walked through at one asking at most. It can be asked on the daemon's loop. One that
# isn't at the moment yet is walked on after so many seconds.
STEPS_AT_ONCE, WALK_ON_AFTER = 1000, 1.0
# Seconds after the moment something changes that it's asked: a timer can be a little early
AFTER = 0.01
# Seconds after which the place of a program that's told what's measured is written down at the latest, and how much
# later than a measurement counts for the next telling can come for the time in between to count
SAVED_EVERY, TOLD_LATE = 60.0, 60.0
# Seconds the system's clock has to jump for what goes by it to be worked out again
CLOCK_JUMP = 2.0

NOT_PICKED = "No method is picked"
NOT_IN_USE = "This method isn't picked in one of the options in use"
# What's done with a place, by the name a module asks for it with
CHANGES: dict[str, Callable[[Program, Record, datetime, time_of_day | None], Place]] = {
    "freeze": calc.freeze,
    "resume": calc.resume,
    "next_step": calc.next_step,
    "previous_step": calc.previous_step,
    "stop": calc.stop,
}


# What a module does with its program as it begins another, or stays with it after all
LEAVE, STAY = "leave", "stay"
# So many runs that were over while the clock was wrong are put right with it
BEFORE_MOST = 20


def _holds(method: Method) -> set[str]:
    """The IDs of the methods one names, whether or not they're there."""
    named = {entry.method for entry in method.laid}
    if isinstance(method, Program):
        named |= {step.schedule for step in method.steps if step.schedule}
    return named


@dataclass(frozen=True, slots=True)
class Picked:
    """The method that's picked in an option, with every method it holds."""

    chosen: Chosen
    # None for one that can't be read, with why
    method: Method | None = None
    held: Mapping[str, Method] = field(default_factory=dict)
    fault: str = ""

    @property
    def id(self) -> str:
        return self.chosen.method

    @property
    def by_the_time_of_day(self) -> bool:
        """Whether it, or one it holds, goes by a date or a time of day, and not by the time since its start."""
        for one in (self.method, *self.held.values()):
            if isinstance(one, Schedule) and (one.cycle is not Cycle.EVERY or one.start is not None):
                return True
            if isinstance(one, Program) and one.repeat is Repeat.UNTIL:
                return True
        return False


@dataclass(frozen=True, slots=True)
class RunAsKept:
    """A run that others read by, as it is now, whether or not it's running. Replaced as a whole."""

    name: str
    # Its program, and what's kept of its place. None for either: it hasn't started
    picked: Picked | None = None
    kept: Mapping[str, Any] | None = None
    # By how much the clock had been set in all as this was written: the time it's read at belongs to it
    jumped: float = 0.0
    # Whether it waits until the clock is right
    waits: bool = True


def _moved(kept: dict[str, Any], seconds: float, was_right: bool, right: bool) -> dict[str, Any]:
    """What's kept of a method after the system's clock was set.

    Its moments were "now" when they were written. Those written while the clock was wrong are moved along
    as it's put right. Those written while it was right are right, and stay when a clock that was wrong since
    the system started is put right: the time that Mycodo was off counts. When a clock that was right is set
    to something else, all of them move: what runs goes on where it was. In a place that was written with the
    right clock, what was done to it while the clock was wrong is moved alone.

    :param was_right: whether the clock was right until then
    :param right: whether it is now
    """
    kept = dict(kept)
    record = Record.from_plain(kept["record"]) if isinstance(kept.get("record"), Mapping) else None
    written_right = kept.get("clock_right") is not False
    if right and isinstance(log := kept.get(LOG), Mapping) and "before" in log:
        # The log of those runs is moved along with this one's: see _logs_of
        kept[LOG] = {name: one for name, one in log.items() if name != "before"}
    if seconds and (ran := Ran.of(kept)) is not None and ran.at is not None and (was_right or not ran.right):
        kept["ran"] = dataclasses.replace(ran, at=ran.at + timedelta(seconds=seconds)).plain()
    if seconds and (was_right or not written_right):
        start = moment(kept.get("start"))
        if start is not None and not kept.get("starts"):
            kept["start"] = (start + timedelta(seconds=seconds)).isoformat()
        if record is not None:
            record = calc.moved(record, seconds)
    elif seconds and record is not None and isinstance(kept.get("wrong"), list):
        record = calc.moved(record, seconds, kept["wrong"])
    if right:
        kept.pop("wrong", None)
    kept["clock_right"] = written_right or right
    if record is not None:
        kept["record"] = dataclasses.replace(record, clock_right=record.clock_right or right).plain()
    return kept


def _logs_of(kept: Mapping[str, Any]) -> list[str]:
    """The runs in the log that were written while the clock was wrong, as far as a place knows: its own, and those
    that were over since."""
    log = kept.get(LOG)
    return [str(one) for one in (*(log.get("before") or ()), log["id"])] if isinstance(log, Mapping) else []


def _needs_the_clock(one: Picked, kept: Mapping[str, Any] | None, run: str) -> bool:
    """Whether a method can only be read once the system's clock is right: it goes by a date or the time of
    day, or it began before this start of Mycodo (``run``)."""
    if one.by_the_time_of_day:
        return True
    if kept is None or kept.get("method") != one.id:
        return one.chosen.starts_on is not None
    if isinstance(one.method, Program) and calc.can_stand(one.method):
        record = kept.get("record")
        place = Record.from_plain(record) if isinstance(record, Mapping) else Record()
        step = next((step for step in one.method.steps if step.id == place.step), None)
        if kept.get("here") == run or calc.Soak.of_more(place.more).cut or (step and calc.counts_near(step)):
            # It stands, or its step's time doesn't go by the clock, or did since this start of Mycodo
            return False
    return bool(kept.get("starts")) or kept.get("by") != run


@dataclass(frozen=True, slots=True)
class Seen:
    """The system's clock as the daemon last saw it. Replaced as a whole: modules' threads read it."""

    # How far it is from the clock that never jumps
    apart: float
    # By how much it was set in all since the daemon started
    jumped: float = 0.0
    # Whether it's known to be right
    right: bool = True


class Methods:
    """What the methods of all devices have in common: where they're stored, and what time it is."""

    def __init__(self, database: Database, service: MethodService | None = None) -> None:
        """
        :param service: what reads the methods. None: only the places of ones that were read are kept
        """
        self._database, self._service = database, service
        # This start of the daemon: a place that another one wrote is from before it
        self.run = uuid.uuid4().hex
        # The system's zone, found when it's first needed
        self.zone: tzinfo | None = None
        self.seen = Seen(time.time() - time.monotonic())
        # How often a method was changed or the clock was set: whoever read something and waited for it
        # sees whether it's still so
        self.changes = 0
        # The runs that others read by, by the run's ID, and what's told when one became another than it
        # was by itself. Modules' threads read and write them, each as a whole.
        self.runs: dict[str, RunAsKept] = {}
        self.on_run: Callable[[str], None] = lambda run_id: None
        # What happened in them
        self.log = RunLog(database)

    def now(self, jumped: float | None = None) -> datetime:
        """The time, in the system's zone. When the clock was just set, it's as it was before until the
        daemon has seen that and moved what's kept: a program isn't walked through three days in between.

        :param jumped: by how much the clock had been set in all when the places of the one who asks were
            moved. None: they're moved
        """
        seen, steady, now = self.seen, time.monotonic(), time.time()
        apart = seen.apart if jumped is None else seen.apart - (seen.jumped - jumped)
        if apart != seen.apart or abs(now - steady - apart) > CLOCK_JUMP:
            now = steady + apart
        if self.zone is None:
            self.zone = system_zone()
        return datetime.fromtimestamp(now, self.zone)

    def pick(self, wanted: Mapping[str, Mapping[str, Chosen]]) -> dict[str, dict[str, Picked]]:
        """The methods picked in devices' options, each device's by the option. Reads the database.

        :param wanted: for each device, what's picked in each of its options
        """
        ids = {chosen.method for options in wanted.values() for chosen in options.values()}
        if not ids or self._service is None:
            return {device_id: {} for device_id in wanted}
        every = self._service.every()
        found = {method_id: self._picked(self._service, method_id, every) for method_id in ids}
        return {
            device_id: {
                option: dataclasses.replace(found[chosen.method], chosen=chosen) for option, chosen in options.items()
            }
            for device_id, options in wanted.items()
        }

    def stamp(self) -> str:
        """Another one when any method was changed. Reads the database."""
        return self._service.stamp() if self._service is not None else ""

    @staticmethod
    def _picked(service: MethodService, method_id: str, every: Mapping[str, Method]) -> Picked:
        method, chosen = every.get(method_id), Chosen(method_id)
        if method is None:
            try:
                return Picked(chosen, *service.built(method_id))
            except ServiceError as error:
                return Picked(chosen, fault=str(error))
        held: dict[str, Method] = {}
        look = list(_holds(method))
        while look:
            one = every.get(look.pop())
            if one is not None and one.id not in held and one.id != method_id:
                held[one.id] = one
                look += _holds(one)
        return Picked(chosen, method, held)

    def clock_was_set(self, seconds: float, right: bool) -> None:
        """The system's clock was set by so many seconds, or is known to be right now. Each device has the
        time as it was until its own places are moved."""
        self.changes += 1
        self.seen = Seen(self.seen.apart + seconds, self.seen.jumped + seconds, right)

    def move_saved(self, seconds: float, was_right: bool, right: bool, running: frozenset[str]) -> None:
        """The system's clock was set: move what's saved of the devices that don't run. What a running one
        has is in memory too, and moved there. Writes to the database.

        :param right: whether it was right after that. It can be set once more before this is written
        """
        logged = []
        with self._database.write() as session:
            for row in session.scalars(
                select(DeviceState).where(DeviceState.key.startswith(METHOD_KEY, autoescape=True))
            ):
                if row.device_id not in running and isinstance(row.value, dict):
                    logged += _logs_of(row.value)
                    row.value = _moved(row.value, seconds, was_right, right)
        if logged and not was_right and (seconds or right):
            self.log.clock_was_set(logged, seconds, right)

    # The runs that others read by

    def saved_run(self, run_id: str, name: str, chosen: Chosen | None, waits: bool) -> RunAsKept:
        """A run that isn't running, from what's saved of it. When its program was changed since it was looked
        at last, it stays in its step, and that's written down. Reads and writes the database.

        :param chosen: the program that's picked in it
        """
        jumped = self.seen.jumped
        picked = self.pick({run_id: {PROGRAM: chosen}})[run_id][PROGRAM] if chosen is not None else None
        logs: list[Said] = []
        with self._database.write() as session:
            row = session.get(DeviceState, (run_id, METHOD_KEY + PROGRAM))
            kept = row.value if row is not None and isinstance(row.value, dict) else None
            before = self.runs.get(run_id)
            old = before.picked if before is not None else None
            if row is not None and kept is not None and picked is not None and kept.get("method") == picked.id:
                now, right = self.now(jumped), self.seen.right
                looked = after_off(picked.method, picked.chosen, kept, now, self.run, right)
                if looked is not None:
                    # Before anything reads by it: after a long time off nothing is switched on
                    off = went_on_after(kept, looked, now, right)
                    looked, said = _said(run_id, picked, kept, looked, _newly_passed(kept, looked), now, off=off)
                    logs += [said] if said is not None else []
                    row.value = kept = looked
            if row is not None and kept is not None and picked is not None and old is not None:
                gone = _gone_on(old, picked, kept, self.now(jumped))
                if gone is not None:
                    there = gone.kept(kept, picked.id, _steps(picked.method))
                    do = PICKED if old.method != picked.method else ""
                    there, said = _said(run_id, picked, kept, there, gone.passed, self.now(jumped), do)
                    logs += [said] if said is not None else []
                    row.value = kept = there
        for said in logs:
            self.log.write(said)
        return RunAsKept(name, picked, kept, jumped, waits)

    def run_now(self, run: RunAsKept) -> tuple[Place | None, datetime]:
        """Where a run stands, and the time that belongs to it. None: it hasn't started."""
        now = self.now(run.jumped)
        if run.picked is None or run.kept is None or not isinstance(run.picked.method, Program):
            return None, now
        record = record_of(run.kept, now)
        found = calc.place(run.picked.method, record, now, new_day(run.picked.chosen, run.kept), most=STEPS_AT_ONCE)
        return found, now

    def walked(self, run_id: str, run: RunAsKept, found: Place) -> None:
        """A run was walked through as many steps as it is at once: the next look goes on from there. In
        memory only, when nothing changed it meanwhile: the run itself writes down where it is."""
        if self.runs.get(run_id) is run and run.kept is not None:
            kept = {**run.kept, "record": found.record.plain()}
            self.runs[run_id] = dataclasses.replace(run, kept=kept)


def _happened(record: Record, found: Place) -> bool:
    """Whether something became of a program as it was told what's measured that's to be written down: more than that
    its time went on, or does so again. With a noisy sensor that one changes all the time."""
    before, now = calc.Soak.of_more(record.more), calc.Soak.of_more(found.record.more)
    if (record.step, record.round, record.entered) != (found.record.step, found.record.round, found.record.entered):
        return True
    if record.waiting != found.waiting or (record.finished is None) != (found.record.finished is None):
        return True
    return any(getattr(before, name) != getattr(now, name) for name in ("reached", "line", "late", "cut", "done"))


def _newly_passed(before: Mapping[str, Any], now: Mapping[str, Any]) -> tuple[Passed, ...]:
    """The steps that a place passed between these two, as they're kept for its module."""
    known = list(before.get("passed") or ())
    found = (Passed.from_plain(one) for one in now.get("passed") or () if one not in known)
    return tuple(one for one in found if one is not None)


def _said(
    device_id: str,
    one: Picked,
    kept: Mapping[str, Any],
    now: dict[str, Any],
    passed: Sequence[Passed],
    at: datetime,
    do: str = "",
    given: Mapping[str, Any] | None = None,
    off: float | None = None,
) -> tuple[dict[str, Any], Said | None]:
    """What to log of a run that was at a place and is at another now, as they're kept. Returns the second one, which
    says which run of the log it is, and what's said, or None for nothing."""
    program, log = one.method, kept.get(LOG)
    if not isinstance(program, Program) or not program.steps or not isinstance(now.get("record"), Mapping):
        return now, None
    if not isinstance(log, Mapping):
        # It began before there was a log
        log = {"id": str(uuid.uuid4())}
    record = record_of(now, at)
    before = record_of(kept, at) if log.get("began") and isinstance(kept.get("record"), Mapping) else None
    now = {**now, LOG: dict(log)}
    leaves = bool(log.get("leaves"))
    if do == LEAVE:
        now[LOG]["leaves"] = True
    elif do != PICKED:
        now[LOG].pop("leaves", None)
    if record.began is None or record.began > at or (before is None and _is_over(kept)):
        return now, None
    entries = happened(program, before, record, passed, at.astimezone(UTC), do, given, off)
    if do in (LEAVE, STAY) or (do == PICKED and leaves):
        # On the way to another program, which begins a run of its own: no user did any of that
        entries = [one for one in entries if one.what not in (What.STOPPED, What.GOES_ON, What.PROGRAM)]
    if not entries:
        return now, None
    now[LOG]["began"] = True
    how = Over.FINISHED if record.finished is not None else ""
    return now, Said(device_id, str(log["id"]), one.id, record.began, tuple(entries), record.finished, how)


def _is_over(kept: Mapping[str, Any] | None) -> bool:
    record = (kept or {}).get("record")
    return isinstance(record, Mapping) and bool(record.get("finished"))


def _over(device_id: str, kept: Mapping[str, Any] | None, now: datetime) -> Said | None:
    """That a run is over as another begins. None for one that was over already, or never began."""
    log = (kept or {}).get(LOG)
    if kept is None or not isinstance(log, Mapping) or not log.get("began") or _is_over(kept):
        return None
    at = now.astimezone(UTC)
    return Said(device_id, str(log["id"]), str(kept.get("method") or ""), at, (), at, Over.AGAIN)


def _counts(record: Record) -> bool:
    return calc.Soak.of_more(record.more).on


def _steps(method: Method | None) -> int:
    return len(method.steps) if isinstance(method, Program) else 0


def _gone_on(old: Picked, new: Picked, kept: Mapping[str, Any], now: datetime) -> GoneOn | None:
    return gone_on(old.method, old.chosen, new.method, new.chosen, kept, now, STEPS_AT_ONCE)


class DeviceMethods:
    """The methods of one running device."""

    def __init__(
        self,
        methods: Methods,
        state: "SavedState",
        log: "logging.Logger | logging.LoggerAdapter[logging.Logger]",
        period: Callable[[], float | None],
        chosen: Callable[[], Mapping[str, Chosen]] = dict,
        run: Callable[[], tuple[str, str, bool]] | None = None,
        keep: Callable[[], int] = int,
    ) -> None:
        """
        :param keep: how many of its runs are logged
        :param period: seconds between two runs of the device, or None
        :param chosen: the method in each of its options, also in those that aren't in use
        :param run: for a run that others read by: its ID, its name and whether it waits for the clock
        """
        self._methods, self._state, self._log = methods, state, log
        self._period, self._chosen, self._run, self._log_of = period, chosen, run, keep
        self._lock = threading.Lock()
        # The clock as it was when this device's places were last moved: they and the time belong together
        self._jumped, self._right = methods.seen.jumped, methods.seen.right
        # True once the device was taken out of service: what still runs of it saves no place any more
        self._closed = False
        self._picked: dict[str, Picked] = {}
        # Whether others see what's kept as it's written. Not while its methods are replaced: they'd read a
        # program at a place that belongs to another.
        self._shares = True
        # When each that was asked wants to be asked again
        self._again: dict[str, datetime] = {}
        # For a program that's told what's measured, by the clock that never jumps: when it was told last, and when
        # its place was written down last
        self._told: dict[str, float] = {}
        self._saved: dict[str, float] = {}
        # The options whose module wants to know which steps were passed
        self._tells = {option for option in self._places() if (self._kept(option) or {}).get("tells")}

    def _now(self) -> datetime:
        return self._methods.now(self._jumped)

    def close(self) -> None:
        """The device is being stopped. A call of its module that outlasts that doesn't write its place over
        the one of the device that's started after it, nor after what's saved of it was emptied."""
        with self._lock:
            for option, one in self._picked.items():
                if not isinstance(one.method, Program) or not calc.can_stand(one.method):
                    continue
                kept = self._kept(option)
                if kept is None or kept.get("here") != self._methods.run:
                    continue
                # Until when it ran, and the time since it was written last
                stands = calc.Soak.of_more(record_of(kept, self._now()).more).cut
                self._keep(option, kept if stands else kept | {"ran": self._ran()}, changes=True)
            self._closed = True

    # Which methods it has

    @property
    def picked(self) -> dict[str, Picked]:
        return dict(self._picked)

    def use(self, picked: Mapping[str, Picked], last: Mapping[str, Picked] | None = None) -> bool:
        """These are its methods from now on, by the option each is picked in. One that wasn't picked there
        before begins now. One that was and has been changed goes on at its place, and so does one whose
        option wasn't in use for a while: a setpoint that was a number for an hour. Returns whether anything
        is another than before.

        :param last: the methods it has places in, for one that wasn't running: as they are now
        """
        with self._lock:
            self._shares, now, before = False, self._now(), self._picked
            # Those that are the same stay the ones they are: the new ones aren't kept beside them
            picked = {option: before[option] if before.get(option) == one else one for option, one in picked.items()}
            for option in list(before):
                if option not in picked:
                    self._again.pop(option, None)
            for option, one in picked.items():
                if one.chosen.by:
                    # Its place is the run's. When it doesn't go by that any more it begins then.
                    if self._kept(option) is not None:
                        self._keep(option, None)
                    continue
                kept, old = self._kept(option), before.get(option) or (last or {}).get(option)
                another = kept is not None and kept.get("method") != one.id
                if another and one.chosen.keeps_place and old is not None:
                    kept = self._go_on(option, old, one, now)
                if kept is None or kept.get("method") != one.id:
                    self._begin(option, one, now, one.chosen.starts_on)
                    continue
                on = one.chosen.starts_on.isoformat() if one.chosen.starts_on else ""
                if not self._has_begun(kept, now):
                    starts = one.chosen.starts_on if on != kept.get("on", "") else day(kept.get("starts"))
                    if on != kept.get("on", "") or kept.get("start") != self._begins(one, now, starts).isoformat():
                        self._begin(option, one, now, starts)
                        continue
                elif on != kept.get("on", ""):
                    # It has begun: "Start over" is what begins it on that date
                    self._keep(option, kept := {**kept, "on": on})
                if kept.get("clock_right") is False and self._right:
                    # The clock was set while Mycodo was off: by how much isn't known
                    self._log.info(
                        "Its method%s began while the system's clock wasn't right, which it is now: its times are "
                        "from before that",
                        f" {one.method.name}" if one.method is not None else "",
                    )
                    self._keep(option, kept := _moved(kept, 0.0, False, True))
                if option not in before and not another:
                    self._look_after_off(option, one, kept, now)
                if before.get(option) is not None and not another:
                    self._go_on(option, before[option], one, now)
            chosen = self._chosen()
            for option in self._places():
                was = chosen.get(option)
                if option not in picked and (was is None or (self._kept(option) or {}).get("method") != was.method):
                    self._keep(option, None)
            self._picked, self._shares = picked, True
            self._share()
        self._tell()
        return self._picked != before

    def _look_after_off(self, option: str, one: Picked, kept: Mapping[str, Any], now: datetime) -> bool:
        """See whether a program that waits for the measurement goes on by itself after Mycodo was off, and write
        that down. Returns whether there was something to see."""
        looked = after_off(one.method, one.chosen, kept, now, self._methods.run, self._right)
        if looked is None:
            return False
        off = went_on_after(kept, looked, now, self._right)
        self._keep(option, self._logged(option, one, kept, looked, _newly_passed(kept, looked), off=off))
        return True

    def _go_on(self, option: str, old: Picked, new: Picked, now: datetime) -> dict[str, Any] | None:
        """A program was changed, or another picked that goes on at its place: it stays in its step with the
        time it had in it. Returns what's kept now."""
        kept = self._kept(option) or {}
        try:
            gone = _gone_on(old, new, kept, now)
        except MethodError as error:
            # Refused as a user saved it, unless the programs were changed since. A module begins it from its start.
            self._log.info("The program that's picked begins from its start: %s", error)
            return kept
        if gone is not None:
            now_kept = gone.kept(kept, new.id, _steps(new.method))
            kept = self._logged(option, new, kept, now_kept, gone.passed, PICKED if old.method != new.method else "")
            self._keep(option, kept)
        return kept

    # What's logged of a run

    def _logged(
        self,
        option: str,
        one: Picked,
        kept: Mapping[str, Any],
        now: dict[str, Any],
        passed: Sequence[Passed],
        do: str = "",
        given: Mapping[str, Any] | None = None,
        off: float | None = None,
    ) -> dict[str, Any]:
        """Have logged what happened to a run between two of its places, as they're kept. Returns the second one."""
        if self._run is None or option != PROGRAM:
            return now
        now, said = _said(self._run()[0], one, kept, now, passed, self._now(), do, given, off)
        if said is not None:
            self._write_down(dataclasses.replace(said, keep=self._log_of(), clock_right=self._right))
        return now

    def _write_down(self, said: Said) -> None:
        self._state.after(lambda: self._methods.log.write(said))

    def start_over(self, which: str = "") -> bool:
        """Begin again with the method of an option, or of every one in a list of that ID. Returns whether
        there was one."""
        with self._lock:
            now, found = self._now(), False
            for option, one in self._picked.items():
                # One that's read by a run has no place of its own
                if not one.chosen.by and (not which or option == which or option.startswith(f"{which}.")):
                    self._begin(option, one, now)
                    found = True
        self._tell()
        return found

    # What's kept

    def _places(self) -> list[str]:
        """The options it has a place for, also those that aren't in use."""
        return [key.removeprefix(METHOD_KEY) for key in self._state if key.startswith(METHOD_KEY)]

    def _kept(self, option: str) -> dict[str, Any] | None:
        kept = self._state.get(METHOD_KEY + option)
        return kept if isinstance(kept, dict) else None

    def _keep(self, option: str, kept: dict[str, Any] | None, changes: bool = False) -> None:
        """
        :param changes: only when there's a place still: it's emptied as the device is deactivated
        """
        if self._closed:
            return
        self._saved[option] = time.monotonic()
        writing = self._state.save(METHOD_KEY + option, kept, gone=kept is None, changes=changes)
        # Not waited for: whoever waits for the lock can be the daemon's loop
        writing.add_done_callback(self._state.written)
        self._share()

    def _share(self) -> None:
        """For a run: what others read by is as it is now."""
        if self._run is not None and self._shares and not self._closed:
            run_id, name, waits = self._run()
            now = RunAsKept(name, self._picked.get(PROGRAM), self._kept(PROGRAM), self._jumped, waits)
            self._methods.runs[run_id] = now

    def renamed(self) -> None:
        """Its name, or whether it waits for the clock, is another now: what reads by it says so."""
        with self._lock:
            self._share()
        self._tell()

    def _tell(self) -> None:
        """For a run: it's somewhere else than it would have come to by itself, so what reads by it is run."""
        if self._run is not None and not self._closed:
            self._methods.on_run(self._run()[0])

    @staticmethod
    def _begins(one: Picked, now: datetime, starts: date | None) -> datetime:
        """When a method begins: now, or on a date at the time a new day begins at, or at midnight."""
        if starts is None or now.tzinfo is None:
            return now.astimezone(UTC)
        return calc.day_changes(now.tzinfo, one.chosen.day_begins or time_of_day(), starts)

    def _begin(self, option: str, one: Picked, now: datetime, starts: date | None = None) -> None:
        """
        :param starts: the date it begins on. None: now
        """
        self._again.pop(option, None)
        kept: dict[str, Any] = {
            "method": one.id,
            "start": self._begins(one, now, starts).isoformat(),
            # A date is one whatever the clock says
            "clock_right": self._right or starts is not None,
            "by": self._methods.run,
        }
        if starts is not None:
            kept["starts"] = starts.isoformat()
        if one.chosen.starts_on is not None:
            kept["on"] = one.chosen.starts_on.isoformat()
        if option in self._tells:
            kept["tells"] = True
        if self._run is not None and option == PROGRAM:
            if (said := _over(self._run()[0], self._kept(option), now)) is not None:
                self._write_down(said)
            kept[LOG] = {"id": str(uuid.uuid4())}
            if not self._right and (over := _logs_of(self._kept(option) or {})):
                # What's logged of them by this clock is moved along once it's right
                kept[LOG]["before"] = over[-BEFORE_MOST:]
        self._keep(option, kept)

    def _start(self, kept: Mapping[str, Any]) -> datetime:
        return moment(kept.get("start")) or self._now().astimezone(UTC)

    def _has_begun(self, kept: Mapping[str, Any], now: datetime) -> bool:
        return not kept.get("starts") or self._start(kept) <= now

    # What a method gives

    def option_of(self, option: Any) -> str | None:
        """The option a method is asked by: its ID, what's chosen in it, or the method's ID."""
        named = str(getattr(option, "method", option))
        if named in self._picked:
            return named
        return next((path for path, one in self._picked.items() if one.id == named), None)

    def answer(self, option: Any) -> Answer:
        """What the method that's picked in an option gives now."""
        if option is None:
            return Answer(Is.NO_VALUE, why=NOT_PICKED)
        with self._lock:
            path = self.option_of(option)
            if path is None:
                return Answer(Is.NO_VALUE, why=NOT_IN_USE)
            return self._asked(path)

    def _asked(self, path: str) -> Answer:
        one, now, kept = self._picked[path], self._now(), self._kept(path)
        if one.method is None:
            return Answer(Is.NO_VALUE, why=one.fault)
        behind = False
        if one.chosen.by:
            answer, behind = self._by_a_run(one, one.method)
        elif kept is None:
            # Deactivated in this moment
            return Answer(Is.NOT_STARTED, why="It hasn't started")
        elif isinstance(one.method, Program):
            found = self._walk(path, one.method, one, kept, now)
            answer, behind = calc.value(one.method, now, place=found, methods=one.held), found.behind
        else:
            answer = calc.value(one.method, now, self._start(kept), methods=one.held)
            if not self._has_begun(kept, now):
                answer = Answer(Is.NOT_STARTED, why="It hasn't started", next_change=self._start(kept))
        soonest = [answer.next_change] if answer.next_change is not None else []
        if answer.moving and self._period() is None:
            soonest.append(now + timedelta(seconds=FOLLOWS_EVERY))
        if behind:
            soonest.append(now + timedelta(seconds=WALK_ON_AFTER))
        if soonest:
            self._again[path] = min(soonest)
        else:
            self._again.pop(path, None)
        return answer

    def _by_a_run(self, one: Picked, method: Method) -> tuple[Answer, bool]:
        """What a method gives that's read by a run, at the run's place, and whether that isn't at the moment
        yet. Nothing is written: the place is the run's."""
        run = self._methods.runs.get(one.chosen.by)
        name = run.name if run is not None else "the run it's read by"
        if run is None or run.picked is None or run.kept is None:
            return Answer(Is.NOT_STARTED, why=f"Waiting for {name}"), False
        needs = _needs_the_clock(run.picked, run.kept, self._methods.run) or one.by_the_time_of_day
        if run.waits and needs and not self._methods.seen.right:
            return Answer(Is.NOT_STARTED, why=f"{name} waits for the right time"), False
        if not isinstance(run.picked.method, Program):
            return Answer(Is.NO_VALUE, why=f"{name}: {run.picked.fault or 'it has no program'}"), False
        found, now = self._methods.run_now(run)
        assert found is not None
        if found.behind:
            self._methods.walked(one.chosen.by, run, found)
        if found.what is Is.NOT_STARTED:
            return Answer(Is.NOT_STARTED, why=f"Waiting for {name}", next_change=moment(run.kept.get("start"))), False
        return along_with(method, run.picked.method, found, now, one.held), found.behind

    # A program's place

    def _walk(self, option: str, program: Program, one: Picked, kept: dict[str, Any], now: datetime) -> Place:
        """Where a program stands, written down when that's somewhere else than before."""
        record = record_of(kept, now)
        found = calc.place(program, record, now, new_day(one.chosen, kept), most=STEPS_AT_ONCE)
        if found.record != record or "record" not in kept:
            self._put(option, program, kept, found)
        return found

    def _put(
        self,
        option: str,
        program: Program,
        kept: dict[str, Any],
        found: Place,
        do: str = "",
        given: Mapping[str, Any] | None = None,
    ) -> None:
        """Write a place down, with the steps it passed for a module that wants to know them."""
        self._keep(option, self._with(option, program, kept, found, do, given))

    def _with(
        self,
        option: str,
        program: Program,
        kept: dict[str, Any],
        found: Place,
        do: str = "",
        given: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """What's kept of a program that's at a place now, which is logged where it's a run's.

        :param do: what a user did for it, with what was ``given``
        """
        now = passed_too(kept, found.passed, len(program.steps))
        now = missed_before(program, found.record, now) | {"record": found.record.plain()}
        if calc.can_stand(program):
            now["here"] = self._methods.run
            if not found.cut:
                now["ran"] = self._ran()
        one = self._picked.get(option)
        return now if one is None else self._logged(option, one, kept, now, found.passed, do, given)

    def _ran(self) -> dict[str, Any]:
        return Ran.now(self._methods.run, self._now(), self._right).plain()

    def waits_for(self, option: Any) -> dict[str, str]:
        """What steps of the program in an option wait for, and what ticks off something to do in them: the kind of
        measurement of each such value, or nothing for one that has none, by the value's ID. The program's own is under
        ""."""
        with self._lock:
            path = self.option_of(option) if option else None
            method = self._picked[path].method if path is not None else None
        if not isinstance(method, Program):
            return {}
        found = {}
        ticks = {task.by for step in method.steps for task in step.tasks if task.by is not None}
        for value in ticks | {step.by for step in method.steps if calc.counts_near(step)}:
            other = calc.other_of(method, value) if value else method
            if other is not None:
                found[value] = other.kind
        return found

    def _tell_it(self, option: str, program: Program, one: Picked, given: Mapping[str, Any]) -> bool:
        """Tell a program what's measured, or only that it's run. Its place is kept in memory each time, where what
        reads by it finds it, and written down when something happened to it and once in a while. Returns whether what
        reads by it has to know: something did, or its time counts now, or doesn't any more."""
        kept, now, steady = self._kept(option) or {}, self._now(), time.monotonic()
        last, self._told[option] = self._told.get(option), steady
        passed = steady - last if last is not None else None
        if passed is not None and passed > float(given.get("max_age") or 0.0) + TOLD_LATE:
            # What was in between isn't known
            passed = None
        came = given.get("measured") or {}
        measured = {id: calc.Measured(float(value), float(at)) for id, (value, at) in came.items()}
        record = record_of(kept, now)
        begins = new_day(one.chosen, kept)
        found = calc.told(program, record, now, measured, passed, begins, most=STEPS_AT_ONCE)
        happened = _happened(record, found)
        if found.record != record or "record" not in kept:
            kept = self._with(option, program, kept, found)
            self._state.hold(METHOD_KEY + option, kept)
            self._share()
        due = steady - self._saved.get(option, float("-inf")) >= SAVED_EVERY
        # While it stands, when it ran last stays: how long Mycodo was off goes by that
        if happened or (due and found.what is Is.VALUE and not found.cut):
            self._keep(option, kept if found.cut else kept | {"ran": self._ran()}, changes=True)
        return happened or _counts(record) != _counts(found.record)

    def program(self, option: Any, do: str, given: Mapping[str, Any]) -> dict[str, Any]:
        """What a module asks of a program at its own place, or does with it (see ``mycodo.module.program``).
        Returns plain data. Raises ModuleError for what can't be done."""
        tells = False
        with self._lock:
            path = self.option_of(option) if option else None
            if path is None:
                raise ModuleError(NOT_IN_USE if option else NOT_PICKED)
            one = self._picked[path]
            said, method = "", one.method
            if method is not None and not isinstance(method, Program):
                raise ModuleError(f"{method.name} is a schedule: it has no steps")
            if one.chosen.by and do != "answer":
                raise ModuleError("It's read by a run: that's what is changed")
            if self._run is not None and self._run()[2] and not self._right and self._waits(path, one):
                # Walked on with this clock, it would pass steps that aren't over
                raise ModuleError("It waits for the right time")
            if do == "answer":
                return {"answer": self._asked(path).plain()}
            kept, now = self._kept(path), self._now()
            if method is None or kept is None:
                raise ModuleError(one.fault or "It hasn't started")
            if do == "look":
                if calc.can_stand(method) or calc.is_told(method):
                    tells = self._tell_it(path, method, one, given)
                    kept = self._kept(path) or kept
                looked = self._look(path, method, kept)
            elif do == "start_over":
                self._begin(path, one, now, day(given.get("on")))
            else:
                said = self._change(path, method, one, kept, now, do, given)
            answer = self._asked(path).plain() if do != "look" else {}
        if do == "look":
            if tells:
                # What reads by it knows nothing of when that is
                self._tell()
            return looked
        self._tell()
        return {"answer": answer, "said": said}

    def _look(self, option: str, program: Program, kept: dict[str, Any]) -> dict[str, Any]:
        """Where a program stands, with the steps passed since this was asked last. From the first time on
        they're kept until it's asked and known where it stands."""
        if option not in self._tells:
            self._tells.add(option)
            self._keep(option, {**kept, "tells": True})
        answer = self._asked(option)
        found: dict[str, Any] = {"answer": answer.plain()}
        if answer.stands is None:
            return found
        kept = dict(self._kept(option) or {})
        told = {name: kept.pop(name) for name in ("passed", "carried") if name in kept}
        if told:
            self._keep(option, kept)
        over_in = calc.over_in(program, record_of(kept, self._now()))
        if not answer.stands.finished:
            again = {task.id: task.again for step in program.steps for task in step.tasks}
            missed = (dataclasses.replace(one, again=again.get(one.task, 0.0)) for one in missed_of(kept))
            found["missed"] = [one.plain() for one in missed]
        return found | told | ({"over_in": over_in.plain()} if over_in is not None else {})

    def _change(
        self,
        option: str,
        program: Program,
        one: Picked,
        kept: dict[str, Any],
        now: datetime,
        do: str,
        given: Mapping[str, Any],
    ) -> str:
        """Do something with a place. Returns what of a move was left over."""
        found = self._walk(option, program, one, kept, now)
        kept = self._kept(option) or kept
        if found.behind:
            raise ModuleError("It's still being worked out where it is: try again in a moment")
        if found.what is Is.FINISHED:
            raise ModuleError('It\'s finished. "Start over" begins it again')
        if found.what is not Is.VALUE and not (found.frozen or found.waiting):
            raise ModuleError(found.why or "It hasn't started")
        record, begins, said = found.record, new_day(one.chosen, kept), ""
        stands_in, wanted = (found.index + 1, record.round + 1), given.get("round")
        if do == "done":
            task, missed = str(given.get("task") or ""), missed_of(kept)
            here = next((one for one in found.to_do if one.task == task and wanted in (None, stands_in[1])), None)
            its = [one for one in missed if one.task == task and wanted in (None, one.round)]
            if its and (here is None or here.done or not here.due):
                # That of a step before, or of the round before
                self._keep(option, {**kept, "missed": [one.plain() for one in missed if one not in its]})
                self._did_later(option, one, kept, its)
                return said
            if here is None:
                raise ModuleError("That isn't to do any more")
        elif given.get("step", stands_in[0]) != stands_in[0] or (wanted or stands_in[1]) != stands_in[1]:
            raise ModuleError("It's in another step by now")
        if found.cut and not self._right:
            record = self._by_this_clock(record, now)
        try:
            if do == "at_day":
                done = calc.at_day(program, record, int(given["day"]), now, begins)
            elif do == "moved":
                seconds, days = float(given.get("seconds") or 0.0), int(given.get("days") or 0)
                done, said = calc.shifted(program, record, now, begins, seconds=seconds, days=days)
            elif do == "more_time":
                done = calc.more_time(program, record, float(given.get("seconds") or 0.0), now, begins)
            elif do == "done":
                done = calc.done(program, record, str(given.get("task") or ""), now, begins)
            elif do == "set_value":
                done = self._set_value(program, record, now, begins, given)
            elif do == LEAVE and not (found.frozen or found.cut):
                done = calc.stop(program, record, now, begins)
            elif do == STAY and given.get("goes_on"):
                done = calc.resume(program, record, now, begins)
            elif do in (LEAVE, STAY):
                done = calc.place(program, record, now, begins)
            elif do in CHANGES:
                done = CHANGES[do](program, record, now, begins)
            else:
                raise ModuleError(f"There's nothing called {do[:40]} to do with a program")
        except MethodError as error:
            raise ModuleError(str(error)) from None
        if not self._right and kept.get("clock_right") is not False:
            # Its place was written with the right clock, and this wasn't
            before = found.record
            changed = {name for name in calc.MOMENTS if getattr(done.record, name) != getattr(before, name)}
            changed |= {calc.OWN} if do == "set_value" else set()
            kept = {**kept, "wrong": sorted(changed | set(kept.get("wrong") or ()))}
        self._put(option, program, kept, done, do, given)
        return said

    def _did_later(self, option: str, one: Picked, kept: Mapping[str, Any], missed: Sequence[Missed]) -> None:
        """Something that was to do in a step that's over was done."""
        now, log = self._now().astimezone(UTC), kept.get(LOG)
        if self._run is None or option != PROGRAM or not isinstance(log, Mapping) or not log.get("began"):
            return
        more = {"later": True}
        did = tuple(
            Entry(now, What.DONE, "", each.number, each.round, each.name, {"task": each.text} | more) for each in missed
        )
        said = Said(self._run()[0], str(log["id"]), one.id, now, did, clock_right=self._right)
        self._write_down(said)

    @staticmethod
    def _set_value(
        program: Program, record: Record, now: datetime, begins: time_of_day | None, given: Mapping[str, Any]
    ) -> Place:
        """One of the program's values as a user wants it in this step: found by its ID or its name."""
        named, value, seconds = str(given.get("value") or "").strip(), given.get("to"), given.get("seconds")
        same = [one.id for one in program.others if named in (one.id, one.name) or named.lower() == one.name.lower()]
        if named and not same:
            raise MethodError(f'The program has no value called "{named[:60]}"')
        to = value if isinstance(value, bool) else float(value) if isinstance(value, int | float) else None
        seconds = float(seconds) if seconds is not None else None
        which, back = same[0] if named else "", given.get("back") is True
        return calc.set_value(program, record, which, to, now, begins, seconds=seconds, back=back)

    @staticmethod
    def _by_this_clock(record: Record, now: datetime) -> Record:
        """The record of a place from before the computer was started, by a clock that's behind since: its moments
        are moved to before now, or the time of the step would stand until the clock has come that far."""
        there = [when for when in (getattr(record, name) for name in calc.MOMENTS) if when is not None]
        ahead = max(((when - now).total_seconds() for when in there), default=0.0)
        return calc.moved(dataclasses.replace(record, began_now=True), -ahead) if ahead > 0 else record

    # When it's asked

    def begin_run(self) -> None:
        """A run begins, and asks what it wants to know anew."""
        self._again.clear()

    def due_in(self) -> float | None:
        """Seconds until one that was asked since then gives something else. Below 0 when that's past: a time
        that was always a moment ahead would never come."""
        times = list(self._again.values())
        return (min(times) - self._now()).total_seconds() + AFTER if times else None

    def needs_the_clock(self, picked: Mapping[str, Picked] | None = None) -> bool | None:
        """Whether one of its methods can only be read once the system's clock is right: it goes by the time of
        day, or it began before this start of Mycodo. One that begins now doesn't wait. None: it has none.

        :param picked: those that it's about to have, when that's others
        """
        picked = self._picked if picked is None else picked
        if not picked:
            return None
        return any(self._waits(option, one) for option, one in picked.items())

    def _waits(self, option: str, one: Picked) -> bool:
        # What's read by a run waits with that, and says so
        return not one.chosen.by and _needs_the_clock(one, self._kept(option), self._methods.run)

    def clock_was_set(self, seconds: float, was_right: bool) -> None:
        """The system's clock was set by so many seconds, or is known to be right now. The time this device
        goes by and its places change together: a module that asks at any moment has both as they were, or
        both as they are now."""
        with self._lock:
            self._jumped, self._right = self._jumped + seconds, self._methods.seen.right
            for option in self._places():
                kept = self._kept(option)
                if kept is not None and (seconds or kept.get("clock_right") is False or kept.get("wrong")):
                    logs = _logs_of(kept)
                    self._keep(option, kept := _moved(kept, seconds, was_right, self._right))
                    if logs and not was_right and (seconds or self._right):
                        self._state.after(partial(self._methods.log.clock_was_set, logs, seconds, self._right))
                if kept is not None and (one := self._picked.get(option)) is not None:
                    self._look_after_off(option, one, kept, self._now())
            self._share()
