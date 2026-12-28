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
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from mycodo import methods as calc
from mycodo.db import Database, DeviceState
from mycodo.methods import Answer, Cycle, Is, Method, Program, Record, Repeat, Schedule
from mycodo.services import MethodService, ServiceError
from mycodo.services.devices import METHOD_KEY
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
# Seconds the system's clock has to jump for what goes by it to be worked out again
CLOCK_JUMP = 2.0

NOT_PICKED = "No method is picked"
NOT_IN_USE = "This method isn't picked in one of the options in use"


def _holds(method: Method) -> set[str]:
    """The IDs of the methods one names, whether or not they're there."""
    named = {entry.method for entry in method.laid}
    if isinstance(method, Program):
        named |= {step.schedule for step in method.steps if step.schedule}
    return named


@dataclass(frozen=True, slots=True)
class Picked:
    """The method that's picked in an option, with every method it holds."""

    id: str
    # None for one that can't be read, with why
    method: Method | None = None
    held: Mapping[str, Method] = field(default_factory=dict)
    fault: str = ""

    @property
    def by_the_time_of_day(self) -> bool:
        """Whether it, or one it holds, goes by a date or a time of day, and not by the time since its start."""
        for one in (self.method, *self.held.values()):
            if isinstance(one, Schedule) and (one.cycle is not Cycle.EVERY or one.start is not None):
                return True
            if isinstance(one, Program) and one.repeat is Repeat.UNTIL:
                return True
        return False


def _moved(kept: dict[str, Any], seconds: float, was_right: bool, right: bool) -> dict[str, Any]:
    """What's kept of a method after the system's clock was set.

    Its moments were "now" when they were written. Those written while the clock was wrong are moved along
    as it's put right. Those written while it was right are right, and stay when a clock that was wrong since
    the system started is put right: the time that Mycodo was off counts. When a clock that was right is set
    to something else, all of them move: what runs goes on where it was.

    :param was_right: whether the clock was right until then
    :param right: whether it is now
    """
    kept = dict(kept)
    record = Record.from_plain(kept["record"]) if isinstance(kept.get("record"), Mapping) else None
    written_right = kept.get("clock_right") is not False
    if seconds and (was_right or not written_right):
        start = _when(kept.get("start"))
        if start is not None:
            kept["start"] = (start + timedelta(seconds=seconds)).isoformat()
        if record is not None:
            record = calc.moved(record, seconds)
    kept["clock_right"] = written_right or right
    if record is not None:
        kept["record"] = dataclasses.replace(record, clock_right=record.clock_right or right).plain()
    return kept


def _when(text: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo is not None else None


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

    def pick(self, wanted: Mapping[str, Mapping[str, str]]) -> dict[str, dict[str, Picked]]:
        """The methods picked in devices' options, each device's by the option. Reads the database.

        :param wanted: for each device, the ID of the method picked in each of its options
        """
        ids = {method_id for options in wanted.values() for method_id in options.values()}
        if not ids or self._service is None:
            return {device_id: {} for device_id in wanted}
        every = self._service.every()
        found = {method_id: self._picked(self._service, method_id, every) for method_id in ids}
        return {
            device_id: {option: found[method_id] for option, method_id in options.items()}
            for device_id, options in wanted.items()
        }

    def stamp(self) -> str:
        """Another one when any method was changed. Reads the database."""
        return self._service.stamp() if self._service is not None else ""

    @staticmethod
    def _picked(service: MethodService, method_id: str, every: Mapping[str, Method]) -> Picked:
        method = every.get(method_id)
        if method is None:
            try:
                return Picked(method_id, *service.built(method_id))
            except ServiceError as error:
                return Picked(method_id, fault=str(error))
        held: dict[str, Method] = {}
        look = list(_holds(method))
        while look:
            one = every.get(look.pop())
            if one is not None and one.id not in held and one.id != method_id:
                held[one.id] = one
                look += _holds(one)
        return Picked(method_id, method, held)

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
        with self._database.write() as session:
            for row in session.scalars(
                select(DeviceState).where(DeviceState.key.startswith(METHOD_KEY, autoescape=True))
            ):
                if row.device_id not in running and isinstance(row.value, dict):
                    row.value = _moved(row.value, seconds, was_right, right)


class DeviceMethods:
    """The methods of one running device."""

    def __init__(
        self,
        methods: Methods,
        state: "SavedState",
        log: "logging.Logger | logging.LoggerAdapter[logging.Logger]",
        period: Callable[[], float | None],
        chosen: Callable[[], Mapping[str, str]] = dict,
    ) -> None:
        """
        :param period: seconds between two runs of the device, or None
        :param chosen: the ID of the method in each of its options, also in those that aren't in use
        """
        self._methods, self._state, self._log = methods, state, log
        self._period, self._chosen = period, chosen
        self._lock = threading.Lock()
        # The clock as it was when this device's places were last moved: they and the time belong together
        self._jumped, self._right = methods.seen.jumped, methods.seen.right
        # True once the device was taken out of service: what still runs of it saves no place any more
        self._closed = False
        self._picked: dict[str, Picked] = {}
        # When each that was asked wants to be asked again
        self._again: dict[str, datetime] = {}

    def _now(self) -> datetime:
        return self._methods.now(self._jumped)

    def close(self) -> None:
        """The device is being stopped. A call of its module that outlasts that doesn't write its place over
        the one of the device that's started after it, nor after what's saved of it was emptied."""
        with self._lock:
            self._closed = True

    # Which methods it has

    @property
    def picked(self) -> dict[str, Picked]:
        return dict(self._picked)

    def use(self, picked: Mapping[str, Picked]) -> bool:
        """These are its methods from now on, by the option each is picked in. One that wasn't picked there
        before begins now. One that was and has been changed goes on at its place, and so does one whose
        option wasn't in use for a while: a setpoint that was a number for an hour. Returns whether anything
        is another than before."""
        with self._lock:
            now, before = self._now(), self._picked
            # Those that are the same stay the ones they are: the new ones aren't kept beside them
            picked = {option: before[option] if before.get(option) == one else one for option, one in picked.items()}
            for option in list(before):
                if option not in picked:
                    self._again.pop(option, None)
            for option, one in picked.items():
                kept = self._kept(option)
                if kept is None or kept.get("method") != one.id:
                    self._begin(option, one, now)
                    continue
                if kept.get("clock_right") is False and self._right:
                    # The clock was set while Mycodo was off: by how much isn't known
                    self._log.info(
                        "Its method%s began while the system's clock wasn't right, which it is now: its times are "
                        "from before that",
                        f" {one.method.name}" if one.method is not None else "",
                    )
                    self._keep(option, _moved(kept, 0.0, False, True))
                old = before.get(option)
                if old is not None and old.method != one.method:
                    self._go_on(option, old, one, now)
            chosen = self._chosen()
            for option in self._places():
                if option not in picked and (self._kept(option) or {}).get("method") != chosen.get(option, ""):
                    self._keep(option, None)
            self._picked = picked
            return self._picked != before

    def _go_on(self, option: str, old: Picked, new: Picked, now: datetime) -> None:
        """A program was changed: it stays in its step with the time it had in it. What it had by the one
        before is written down first, or a step that was made shorter would have been over before the change."""
        if not isinstance(old.method, Program) or not isinstance(new.method, Program):
            return
        kept = self._kept(option) or {}
        record = self._record(kept)
        found = calc.place(old.method, record, now, most=STEPS_AT_ONCE)
        record = found.record if found.behind else calc.settled(old.method, found.record, now)
        record = calc.place(new.method, record, now, most=STEPS_AT_ONCE).record
        self._keep(option, {**kept, "record": record.plain()})

    def start_over(self, which: str = "") -> bool:
        """Begin again with the method of an option, or of every one in a list of that ID. Returns whether
        there was one."""
        with self._lock:
            now, found = self._now(), False
            for option, one in self._picked.items():
                if not which or option == which or option.startswith(f"{which}."):
                    self._begin(option, one, now)
                    found = True
            return found

    # What's kept

    def _places(self) -> list[str]:
        """The options it has a place for, also those that aren't in use."""
        return [key.removeprefix(METHOD_KEY) for key in self._state if key.startswith(METHOD_KEY)]

    def _kept(self, option: str) -> dict[str, Any] | None:
        kept = self._state.get(METHOD_KEY + option)
        return kept if isinstance(kept, dict) else None

    def _keep(self, option: str, kept: dict[str, Any] | None) -> None:
        if self._closed:
            return
        writing = self._state.save(METHOD_KEY + option, kept, gone=kept is None)
        # Not waited for: whoever waits for the lock can be the daemon's loop
        writing.add_done_callback(self._state.written)

    def _begin(self, option: str, one: Picked, now: datetime) -> None:
        self._again.pop(option, None)
        self._keep(
            option,
            {
                "method": one.id,
                "start": now.astimezone(UTC).isoformat(),
                "clock_right": self._right,
                "by": self._methods.run,
            },
        )

    def _start(self, kept: Mapping[str, Any]) -> datetime:
        return _when(kept.get("start")) or self._now().astimezone(UTC)

    def _record(self, kept: Mapping[str, Any]) -> Record:
        record = kept.get("record")
        if isinstance(record, Mapping):
            return Record.from_plain(record)
        return calc.begin(self._start(kept), clock_right=kept.get("clock_right") is not False)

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
            one, now, kept = self._picked[path], self._now(), self._kept(path)
            if one.method is None:
                return Answer(Is.NO_VALUE, why=one.fault)
            if kept is None:
                # Deactivated in this moment
                return Answer(Is.NOT_STARTED, why="It hasn't started")
            behind = False
            if isinstance(one.method, Program):
                record = self._record(kept)
                found = calc.place(one.method, record, now, most=STEPS_AT_ONCE)
                if found.record != record or "record" not in kept:
                    self._keep(path, {**kept, "record": found.record.plain()})
                answer, behind = calc.value(one.method, now, place=found, methods=one.held), found.behind
            else:
                answer = calc.value(one.method, now, self._start(kept), methods=one.held)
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
        for option, one in picked.items():
            kept = self._kept(option)
            goes_on = kept is not None and kept.get("method") == one.id and kept.get("by") != self._methods.run
            if goes_on or one.by_the_time_of_day:
                return True
        return False

    def clock_was_set(self, seconds: float, was_right: bool) -> None:
        """The system's clock was set by so many seconds, or is known to be right now. The time this device
        goes by and its places change together: a module that asks at any moment has both as they were, or
        both as they are now."""
        with self._lock:
            self._jumped, self._right = self._jumped + seconds, self._methods.seen.right
            for option in self._places():
                kept = self._kept(option)
                if kept is not None and (seconds or kept.get("clock_right") is False):
                    self._keep(option, _moved(kept, seconds, was_right, self._right))
