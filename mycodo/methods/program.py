"""A program by itself: what's wrong with one, where it stands by its own time, and the place it's at.

A program's steps run in order once it's started. Where it stands is kept as a small record, and
``place()`` works out from the record where it stands at a moment, walking it forward through the steps
whose time is over.

**Everything in a step goes by the step's time.** For a step of exact time that's the time counted in
it. A step that's counted in days is over when the day changes after its last day, and its first day
is short when it was entered in the middle of one. Its time is 24 hours for each day it has had before
today, plus the time since the day changed, never more than 24 hours. A line in the step, the program's
own time and what reads by it all go by that one time.

**The program's own time** is the lengths of the steps it has passed, as the program has them, and the
time in the step it's in. It's where the program is, not how old it is: after "next step" three days
early it's three days more. ``where()`` gives the step for such a time, which is how a program is read
that keeps no place of its own.

Nothing here reads a clock. Every moment in a record is in UTC, and the zone of the time that's asked
for says when a day changes (see schedule.py for what the zone has to be).
"""

import dataclasses
import datetime
import functools
import math
from collections.abc import Collection

from mycodo.methods import schedule as by_itself
from mycodo.methods.types import (
    LONGEST,
    MOST_POINTS,
    Counted,
    Does,
    End,
    Ends,
    Is,
    MethodError,
    Passed,
    Place,
    Program,
    Record,
    Repeat,
    Step,
    check_year,
)
from mycodo.text import lasts

UTC = datetime.UTC
DAY = 86400.0
# The shortest a round that repeats can be, in seconds, unless a step in it waits for the user
SHORTEST_ROUND = 1.0
# How many steps a place is walked through at once. What's left is walked the next time it's asked.
MOST_WALKED = 100_000


def nominal(step: Step) -> float:
    """How long a step lasts as the program has it, in seconds."""
    return step.length * DAY if step.counted is Counted.DAYS else step.length


def round_length(program: Program) -> float:
    """How long one round lasts as the program has it, in seconds."""
    # Added up one by one, as time_at() and where() add them, so the three agree to the last digit
    return sum(nominal(step) for step in program.steps)


def whole_days(step: Step) -> int:
    """How many days a step has to show: a step typed in hours counts as its whole days."""
    return int(nominal(step) // DAY)


def day_in(step: Step, step_time: float) -> int:
    """The day in a step at a time in it, from 1, or 0 for a step that has no whole day."""
    days = whole_days(step)
    return min(int(step_time // DAY) + 1, days) if days else 0


def run_day(program: Program, index: int, day: int) -> tuple[int, int]:
    """The day of the run in a step, and of how many: the days of the steps before it and the day in it.

    It's where the run is, not how old it is. A program of minutes and hours has no days: 0 and 0.
    """
    of = sum(whole_days(step) for step in program.steps)
    before = sum(whole_days(step) for step in program.steps[:index])
    return (min(before + max(day, 1), of), of) if of else (0, 0)


def check(program: Program) -> None:
    """Raises MethodError, in words, for a program that can't be used as it is.

    One without steps is no error: it gives no value until it has some. The row of the error is the
    step's number, counted from 1.
    """
    by_itself.check_values(program)
    steps = program.steps
    if len(steps) > MOST_POINTS:
        raise MethodError(f"It has {len(steps)} steps; the most is {MOST_POINTS}")
    seen: dict[str, int] = {}
    for index, step in enumerate(steps):
        row = index + 1
        if not step.id:
            raise MethodError(f"Step {row} has no ID", row)
        if step.id in seen:
            raise MethodError(f"Steps {seen[step.id]} and {row} have the same ID", row)
        seen[step.id] = row
        if not (math.isfinite(step.length) and step.length >= 0):
            raise MethodError(f"Step {row} needs a length of 0 or more", row)
        if nominal(step) > LONGEST:
            raise MethodError(f"Step {row} lasts more than 100 years", row)
        if step.counted is Counted.DAYS and (step.length < 1 or step.length != int(step.length)):
            raise MethodError(f"Step {row} is counted in days, so it lasts a whole number of them, at least 1", row)
        if step.does is Does.FOLLOW:
            if not step.schedule:
                raise MethodError(f"Step {row} follows a schedule, and none is picked", row)
            continue
        by_itself.check_value(program, step.value, f"Step {row}", row)
        if step.does is Does.LINE:
            _check_line(program, index)

    if round_length(program) > LONGEST:
        raise MethodError("Its steps last more than 100 years together")
    if program.repeat is Repeat.TIMES and (program.times < 1 or program.times != int(program.times)):
        raise MethodError("It runs a whole number of times, at least once")
    if program.repeat is Repeat.FOR and not (math.isfinite(program.lasts) and program.lasts > 0):
        raise MethodError("It runs for so long, and that has to be more than 0")
    if program.repeat is Repeat.FOR and program.lasts > LONGEST:
        raise MethodError("It runs for at most 100 years, or until it's stopped")
    if program.repeat is Repeat.UNTIL:
        if program.until is None or program.until.tzinfo is None:
            raise MethodError("It runs until a date, which it needs, with its zone")
        check_year(program.until, "The date it runs until")
    waits = any(step.ends is Ends.USER for step in steps)
    if steps and program.repeat is not Repeat.ONCE and not waits and round_length(program) < SHORTEST_ROUND:
        # One that repeats for ever in no time would never be walked to its end
        raise MethodError('A round that repeats lasts at least a second, unless a step in it waits for "next step"')
    if program.end is End.VALUE:
        by_itself.check_value(program, program.end_value, "The value after its end", None)
        if program.end_value is None:
            raise MethodError("It says a value goes on after its end, and has none")


def _check_line(program: Program, index: int) -> None:
    row = index + 1
    step = program.steps[index]
    if program.on_off:
        raise MethodError(f"Step {row}: on and off can only stay", row)
    if step.value is None:
        raise MethodError(f'Step {row} says "nothing from here", so it can only stay', row)
    if index == len(program.steps) - 1:
        raise MethodError(f"Step {row} is the last, so it can only stay", row)
    to = program.steps[index + 1]
    if to.does is Does.FOLLOW:
        raise MethodError(f"Step {row} goes in a line to step {row + 1}, which follows a schedule", row)
    if to.value is None:
        raise MethodError(f'Step {row} goes in a line to step {row + 1}, which says "nothing from here"', row)


def fault(program: Program) -> str:
    """What's wrong with a program, or nothing. Looked at once, and kept on the program itself."""
    found = program._checked
    if found is None:
        try:
            check(program)
            found = ""
        except MethodError as error:
            found = str(error)
        object.__setattr__(program, "_checked", found)
    return found


@dataclasses.dataclass(frozen=True, slots=True)
class Spot:
    """Where a program stands by its own time."""

    # The step, counted from 0, the round, counted from 0, and the time in the step
    index: int
    round: int
    time: float
    finished: bool = False


def limit(program: Program) -> float | None:
    """The program's own time at which it's over, or None where that doesn't follow from its time."""
    if program.repeat is Repeat.ONCE:
        return round_length(program)
    if program.repeat is Repeat.TIMES:
        return program.times * round_length(program)
    if program.repeat is Repeat.FOR:
        return program.lasts
    return None


def where(program: Program, time: float, *, before: bool = False) -> Spot:
    """The step a program is in at a time of its own, for one that has steps.

    Where one step ends and the next begins it gives the later, or with ``before`` the earlier, at its
    end. A step that lasts 0 is a jump, and isn't given but as a program's last. A program that's over
    stands where a place walked to its end stands: after its last step, or, for one that ran for so
    long, in the step that time came in.
    """
    over = limit(program)
    if over is not None and (time > over or (time == over and not before)):
        if program.repeat is Repeat.FOR:
            return dataclasses.replace(_spot(program, over, True), finished=True)
        last = len(program.steps) - 1
        rounds = program.times if program.repeat is Repeat.TIMES else 1
        return Spot(last, rounds - 1, nominal(program.steps[last]), finished=True)
    return _spot(program, max(time, 0.0), before)


def _spot(program: Program, time: float, before: bool) -> Spot:
    steps = program.steps
    last = len(steps) - 1
    length = round_length(program)
    if length <= 0:
        # Every step is a jump: it stands at the last
        return Spot(last, 0, 0.0)
    round = int(time // length)
    in_round = max(time - round * length, 0.0)
    if before and in_round == 0 and round > 0:
        # From before, a round's beginning is the end of the round before it
        round, in_round = round - 1, length
    here, here_begins, begins = 0, 0.0, 0.0
    for index, step in enumerate(steps):
        # The last step that has begun. Of several that begin at one time (after a jump) the later,
        # or with ``before`` none of them.
        if index and (begins < in_round or (begins == in_round and not before)):
            here, here_begins = index, begins
        begins += nominal(step)
    return Spot(here, round, in_round - here_begins)


def time_at(program: Program, index: int, round: int, step_time: float) -> float:
    """The program's own time in a step: the steps passed as the program has them, and the time in this one."""
    steps = program.steps
    # Added up the way where() adds them, so the two agree where a step begins
    passed = sum(nominal(step) for step in steps[:index])
    return round * round_length(program) + passed + min(max(step_time, 0.0), nominal(steps[index]))


@functools.lru_cache(maxsize=1024)
def day_changes(zone: datetime.tzinfo, begins: datetime.time, day: datetime.date) -> datetime.datetime:
    """When the day changes to a date, in UTC.

    Kept: a place in a step of days asks for about twenty of them, the same ones each time, and a drawing asks for
    thousands of places. A zone's own object is its key, as in schedule.py.
    """
    return by_itself.moment(zone, day, begins)


class _Days:
    """When a day changes: at a time of day by the wall clock of a zone."""

    def __init__(self, zone: datetime.tzinfo, begins: datetime.time) -> None:
        self.zone = zone
        self.begins = begins.replace(tzinfo=None)

    def _change(self, day: datetime.date) -> datetime.datetime:
        return day_changes(self.zone, self.begins, day)

    # A date that a zone leaves out whole (Samoa, 30 December 2011) still has its change here, at the
    # moment the day after begins, so two changes fall on one moment. Counting by dates then counts one
    # more than counting by moments. Left as it is: once, in one zone, and a day's difference.

    def last(self, at: datetime.datetime) -> datetime.datetime:
        """The last change of day that isn't after a moment."""
        day = at.astimezone(self.zone).date()
        # A day ahead too: where the clock is set back, a day's change can come before its own midnight
        for each in (day + datetime.timedelta(days=1), day, day - datetime.timedelta(days=1)):
            found = self._change(each)
            if found <= at:
                return found
        return self._change(day - datetime.timedelta(days=2))

    def after(self, at: datetime.datetime, count: int) -> datetime.datetime:
        """The change of day that's the ``count``th after a moment, from 1."""
        first = self.last(at).astimezone(self.zone).date() + datetime.timedelta(days=1)
        found = self._change(first + datetime.timedelta(days=count - 1))
        return found if found > at else self._change(first + datetime.timedelta(days=count))

    def between(self, begin: datetime.datetime, end: datetime.datetime) -> int:
        """How many times the day changes after one moment and up to another."""
        if end <= begin:
            return 0
        first = self.last(begin).astimezone(self.zone).date()
        last = self.last(end).astimezone(self.zone).date()
        return max((last - first).days, 0)


def _until(record: Record, now: datetime.datetime) -> datetime.datetime:
    """Up to when a record's step counts: now, or since when it's frozen."""
    assert record.counting_since is not None
    return max(record.frozen_since or now, record.counting_since)


def _days_had(record: Record, until: datetime.datetime, days: _Days) -> int:
    assert record.counting_since is not None
    return record.days + days.between(record.counting_since, until)


def _step_time(step: Step, record: Record, until: datetime.datetime, days: _Days) -> float:
    """The step's time at a moment."""
    assert record.counting_since is not None
    if step.counted is Counted.DAYS:
        today = min((until - days.last(until)).total_seconds(), DAY)
        return min(_days_had(record, until, days) * DAY + today, nominal(step))
    return min(record.counted + (until - record.counting_since).total_seconds(), nominal(step))


def _time_is(step: Step, record: Record, wanted: float, days: _Days) -> datetime.datetime:
    """The moment the step's time is a number of seconds, or already was: not before it's counting."""
    since = record.counting_since
    assert since is not None
    if step.counted is not Counted.DAYS:
        return since + datetime.timedelta(seconds=max(wanted - record.counted, 0.0))
    if _step_time(step, record, since, days) >= wanted:
        return since
    whole, rest = divmod(wanted, DAY)
    ahead = int(whole) - record.days
    # The day it's in when it has had that many, and so far into it; a short day ends first
    begins = days.after(since, ahead) if ahead > 0 else days.last(since)
    return min(begins + datetime.timedelta(seconds=rest), days.after(begins, 1))


def _settled(step: Step, record: Record, at: datetime.datetime, days: _Days) -> Record:
    """The record with what's counted in its step up to a moment written into it, counting from there on."""
    since = record.counting_since
    assert since is not None
    at = max(at, since)
    return dataclasses.replace(
        record,
        counted=min(record.counted + (at - since).total_seconds(), nominal(step))
        if step.counted is Counted.TIME
        else record.counted,
        days=_days_had(record, at, days) if step.counted is Counted.DAYS else record.days,
        counting_since=at,
    )


def _entered(record: Record, step: Step, number: int, round: int, at: datetime.datetime) -> Record:
    """The record at the beginning of a step."""
    return dataclasses.replace(
        record,
        step=step.id,
        number=number,
        round=round,
        entered=at,
        counting_since=at,
        counted=0.0,
        days=0,
        waiting=False,
        frozen_since=at if record.frozen_since is not None else None,
        more={},
    )


def _ends(program: Program, step: Step, index: int, record: Record, days: _Days) -> tuple[datetime.datetime, bool]:
    """When the step a record is in is over, and whether the program is over with it.

    The program can be over in the middle of a step: when it has run for as long as it says, or the
    date it runs until has come.
    """
    assert record.counting_since is not None
    length = nominal(step)
    ends = _time_is(step, record, length, days)
    if step.counted is Counted.DAYS:
        # Not by its time, which a day of 23 hours leaves short: when the day changes after its last
        left = int(step.length) - record.days
        ends = days.after(record.counting_since, left) if left > 0 else record.counting_since
    over: datetime.datetime | None = None
    if program.repeat is Repeat.UNTIL:
        assert program.until is not None
        over = max(program.until.astimezone(UTC), record.counting_since)
    elif program.repeat is Repeat.FOR:
        left_of_it = program.lasts - time_at(program, index, record.round, 0.0)
        if left_of_it <= length:
            over = _time_is(step, record, left_of_it, days)
    if over is not None and over <= ends:
        return over, True
    return ends, False


def _after(program: Program, record: Record, index: int, at: datetime.datetime) -> Record:
    """The record after the step it's in: at the beginning of the next, or over."""
    steps = program.steps
    if index + 1 < len(steps):
        return _entered(record, steps[index + 1], index + 1, record.round, at)
    round = record.round + 1
    if program.repeat is Repeat.ONCE or (program.repeat is Repeat.TIMES and round >= program.times):
        # It stands at the end of its last step, however that was left: its time is its end
        last = steps[index]
        return dataclasses.replace(
            record,
            finished=at,
            counting_since=at,
            counted=nominal(last) if last.counted is Counted.TIME else record.counted,
            days=int(last.length) if last.counted is Counted.DAYS else record.days,
            waiting=False,
            frozen_since=None,
        )
    return _entered(record, steps[0], 0, round, at)


def _rounds_to_skip(program: Program, record: Record, now: datetime.datetime) -> int:
    """How many whole rounds a record at a round's beginning can be moved on by, leaving the last to walk."""
    if any(step.counted is Counted.DAYS or step.ends is Ends.USER for step in program.steps):
        return 0
    length = round_length(program)
    assert record.entered is not None
    if length <= 0:
        return 0
    rounds = math.floor((now - record.entered).total_seconds() / length) - 1
    if program.repeat is Repeat.TIMES:
        rounds = min(rounds, program.times - 1 - record.round)
    elif program.repeat is Repeat.FOR:
        rounds = min(rounds, math.ceil(program.lasts / length) - 1 - record.round)
    elif program.repeat is Repeat.UNTIL:
        assert program.until is not None
        left = (program.until.astimezone(UTC) - record.entered).total_seconds()
        rounds = min(rounds, math.ceil(left / length) - 1)
    return max(rounds, 0)


def begin(at: datetime.datetime, *, now: bool = True, clock_right: bool = True) -> Record:
    """The record of a program that begins at a moment: now, or a date that's set."""
    if at.tzinfo is None:
        raise ValueError("A time needs its zone")
    return Record(began=at.astimezone(UTC), began_now=now, clock_right=clock_right)


# The moments in a record
MOMENTS = ("began", "entered", "counting_since", "frozen_since", "finished")


def moved(record: Record, seconds: float, only: Collection[str] = MOMENTS) -> Record:
    """The record after the system's clock was set by so many seconds: every moment in it that was "now" as
    it was written is moved along. A beginning that's a date someone set isn't.

    :param only: which of its moments (``MOMENTS``)
    """
    along = datetime.timedelta(seconds=seconds)
    there = {name: getattr(record, name) for name in MOMENTS if name in only}
    if not record.began_now:
        there.pop("began", None)
    return dataclasses.replace(record, **{name: when + along for name, when in there.items() if when is not None})


def place(
    program: Program,
    record: Record,
    at: datetime.datetime,
    day_begins: datetime.time | None = None,
    *,
    before: bool = False,
    whole_rounds: bool = True,
    most: int = MOST_WALKED,
) -> Place:
    """Where a program stands at a moment, from its record.

    ``at`` has its zone. ``day_begins`` is the time of day a new day begins at, for steps that are
    counted in days: a run's setting, or without one the time of day the program began. The record
    comes back walked forward, with the steps it passed, and is to be written down when it differs.

    A program that was changed is handled here: the record's step is found by its ID and stays, also
    under another number. When it was taken out, the step that's now at its number begins, or the
    program is over when there's none. Those two happen at the moment that's asked, so the record is
    to be written down then: asked again later without that, they'd happen again, later. Another
    program picked in this one's stead isn't a changed one: ``carried()`` makes its record.

    A program that waits for "next step" or is frozen stands, whatever it would end by: one that runs
    until a date is over when it goes on after that date, not while it stands.

    At the moment a step ends it's in the next, or with ``before`` still in that one, at its end, and a
    program that begins or is over at that moment hasn't or isn't yet.

    Whole rounds of steps of exact time are passed by dividing, and the last of them step by step, so
    a round of a minute after a year off is walked quickly and its steps are still listed.
    ``whole_rounds`` off walks every step, for a drawing, and ``most`` is through how many steps at most.
    A place that isn't at the moment after that many says so (``behind``), and gives no value: its
    record is to be written down and walked on.
    """
    if at.tzinfo is None:
        raise ValueError("A time needs its zone")
    now = at.astimezone(UTC)
    wrong = fault(program)
    if wrong:
        return Place(record, what=Is.NO_VALUE, why=wrong)
    steps = program.steps
    if not steps:
        return Place(record, what=Is.NO_VALUE, why="It has no steps yet")
    if record.began is None or now < record.began or (before and now == record.began):
        return Place(record, what=Is.NOT_STARTED, why="It hasn't started")
    days = _Days(at.tzinfo, day_begins or record.began.astimezone(at.tzinfo).time())

    passed: list[Passed] = []
    ends: datetime.datetime | None = None
    if record.entered is None or record.counting_since is None:
        record = _entered(record, steps[0], 0, 0, record.began)
    behind = False
    walked = 0
    while True:
        # It ends: each time around it stops, or walks one step more, of ``most`` at most
        ends = None
        if record.finished is not None:
            break
        index = next((number for number, step in enumerate(steps) if step.id == record.step), None)
        if index is None:
            # The step was taken out, or it's another program: the step that's now at its number
            if record.number >= len(steps):
                record = dataclasses.replace(record, finished=now, waiting=False, frozen_since=None)
                break
            if walked >= most:
                behind = True
                break
            walked += 1
            record = _entered(record, steps[record.number], record.number, record.round, now)
            continue
        if index != record.number:
            record = dataclasses.replace(record, number=index)
        if record.waiting or record.frozen_since is not None:
            break
        step = steps[index]
        ends, over = _ends(program, step, index, record, days)
        if now < ends or (before and now == ends):
            break
        if over:
            record = dataclasses.replace(_settled(step, record, ends, days), finished=ends)
            break
        if step.ends is Ends.USER:
            # It stands at its end until a user says "next step"
            record = dataclasses.replace(_settled(step, record, ends, days), waiting=True)
            break
        if walked >= most:
            behind = True
            break
        walked += 1
        passed.append(Passed(step.id, index, record.round, record.entered, ends, step.name))
        record = _after(program, record, index, ends)
        if whole_rounds and record.finished is None and record.number == 0:
            skipped = _rounds_to_skip(program, record, now)
            if skipped:
                moved = ends + datetime.timedelta(seconds=skipped * round_length(program))
                record = _entered(record, steps[0], 0, record.round + skipped, moved)

    found = _stands(program, record, tuple(passed), now, days)
    if behind:
        why = "It was off for so long that it's still being brought up to now"
        return dataclasses.replace(found, what=Is.NO_VALUE, why=why, ends=None, steady_until=None, behind=True)
    return found


def _stands(program: Program, record: Record, passed: tuple[Passed, ...], now: datetime.datetime, days: _Days) -> Place:
    """The place a record that's walked forward says."""
    steps = program.steps
    index = min(record.number, len(steps) - 1)
    step = steps[index]
    until = _until(record, now)
    if record.finished is not None or record.waiting:
        # It stands where its time was written down
        assert record.counting_since is not None
        until = record.counting_since
    step_time = _step_time(step, record, until, days)
    if record.finished is not None and program.repeat is Repeat.FOR:
        # It ran for so long and no longer: a step of days entered in the middle of one begins some
        # hours along, which can be past that
        step_time = min(step_time, max(program.lasts - time_at(program, index, record.round, 0.0), 0.0))
    day = 0
    if step.counted is Counted.DAYS:
        day = min(_days_had(record, until, days) + 1, int(step.length))
    else:
        day = day_in(step, step_time)
    time = time_at(program, index, record.round, step_time)
    over = limit(program)
    if over is not None:
        # Finished, it's at its end to the last part of a second: what reads by it says finished too.
        # And never past it before that: it can wait at the end of its last step.
        time = over if record.finished is not None else min(time, over)
    running = record.finished is None and not record.waiting and record.frozen_since is None
    ends = _ends(program, step, index, record, days)[0] if running else None
    steady = ends
    full = False
    if ends is not None and step.counted is Counted.DAYS:
        steady = min(ends, days.after(until, 1))
        full = (until - days.last(until)).total_seconds() >= DAY
    return Place(
        record,
        passed,
        what=Is.FINISHED if record.finished is not None else Is.VALUE,
        index=index,
        step_time=step_time,
        day=day,
        ends=ends,
        time=time,
        steady_until=steady,
        day_is_full=full,
        frozen=record.frozen_since is not None,
        waiting=record.waiting,
    )


def over_in(program: Program, record: Record) -> Passed | None:
    """The step a program was in when it was over, as one it passed. ``place()`` lists only those that were
    over before that, or with it. None while it isn't over, for one that was over as it was to enter a step,
    and when that step isn't there any more."""
    if record.finished is None or record.entered is None or record.entered >= record.finished:
        return None
    index = next((number for number, step in enumerate(program.steps) if step.id == record.step), None)
    if index is None:
        return None
    return Passed(record.step, index, record.round, record.entered, record.finished, program.steps[index].name)


def _days_of(record: Record, at: datetime.datetime, day_begins: datetime.time | None) -> _Days:
    assert record.began is not None and at.tzinfo is not None
    return _Days(at.tzinfo, day_begins or record.began.astimezone(at.tzinfo).time())


def _runs(found: Place) -> bool:
    return found.what is Is.VALUE


def _then(
    passed: tuple[Passed, ...],
    program: Program,
    record: Record,
    at: datetime.datetime,
    day_begins: datetime.time | None,
) -> Place:
    """The place of a record that a command changed, with the steps passed before it and after."""
    found = place(program, record, at, day_begins)
    return dataclasses.replace(found, passed=(*passed, *found.passed))


def freeze(program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None) -> Place:
    """The place with the program's time standing from a moment on."""
    found = place(program, record, at, day_begins)
    if not _runs(found) or found.frozen:
        return found
    frozen, now = found.record, at.astimezone(UTC)
    if not found.waiting:
        # With what it had up to now written down: from here on only this moment counts
        frozen = _settled(program.steps[found.index], frozen, now, _days_of(frozen, at, day_begins))
    assert frozen.counting_since is not None
    frozen = dataclasses.replace(frozen, frozen_since=max(now, frozen.counting_since))
    return _then(found.passed, program, frozen, at, day_begins)


def resume(program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None) -> Place:
    """The place with the program's time going on from a moment. A change of day while it stood doesn't count."""
    found = place(program, record, at, day_begins)
    if not _runs(found) or not found.frozen:
        return found
    now = at.astimezone(UTC)
    assert found.record.frozen_since is not None and found.record.began is not None
    days = _Days(at.tzinfo or UTC, day_begins or found.record.began.astimezone(at.tzinfo).time())
    step = program.steps[found.index]
    going = _settled(step, dataclasses.replace(found.record, frozen_since=None), found.record.frozen_since, days)
    going = dataclasses.replace(going, counting_since=max(now, found.record.frozen_since))
    return _then(found.passed, program, going, at, day_begins)


def next_step(
    program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None
) -> Place:
    """The place at the beginning of the step after the one it's in, entered at a moment."""
    found = place(program, record, at, day_begins)
    if not _runs(found):
        return found
    now = at.astimezone(UTC)
    step = program.steps[found.index]
    left = Passed(step.id, found.index, found.record.round, found.record.entered, now, step.name)
    after = _after(program, dataclasses.replace(found.record, waiting=False), found.index, now)
    return _then((*found.passed, left), program, after, at, day_begins)


def previous_step(
    program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None
) -> Place:
    """The place at the beginning of the step before the one it's in, and in the first step at its own."""
    found = place(program, record, at, day_begins)
    if not _runs(found):
        return found
    index = max(found.index - 1, 0)
    back = _entered(found.record, program.steps[index], index, found.record.round, at.astimezone(UTC))
    return _then(found.passed, program, back, at, day_begins)


def _to_go_on(program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None) -> Place:
    """The place of a program that's to be put somewhere else. Raises MethodError for one that isn't running."""
    found = place(program, record, at, day_begins)
    if found.what is Is.FINISHED:
        raise MethodError('It\'s finished. "Start over" begins it again')
    if not _runs(found):
        raise MethodError(found.why)
    return found


def _put(
    program: Program, found: Place, index: int, round: int, now: datetime.datetime, counted: float, days: int
) -> Record:
    """The record of a place put into a step, with what it has had of it. In the step it was in, that was
    entered when it was: a cycle that counts from it goes on as it did."""
    record = _entered(found.record, program.steps[index], index, round, now)
    if (index, round) == (found.index, found.record.round):
        record = dataclasses.replace(record, entered=found.record.entered, more=found.record.more)
    return dataclasses.replace(record, counted=counted, days=days)


def at_day(
    program: Program, record: Record, day: int, at: datetime.datetime, day_begins: datetime.time | None = None
) -> Place:
    """The place on a day of the run, counted from 1, in the round it's in: in the step that day falls in, on
    that day of it, at the time of day it is now.

    Raises MethodError, in words, for a day it doesn't have, and for a program without days.
    """
    found = _to_go_on(program, record, at, day_begins)
    of = sum(whole_days(step) for step in program.steps)
    if not of:
        raise MethodError("This program has no days. Move it by a time")
    if not 1 <= day <= of:
        raise MethodError(f"It has {of} day{'' if of == 1 else 's'}")
    index, left = 0, day - 1
    while left >= whole_days(program.steps[index]):
        left -= whole_days(program.steps[index])
        index += 1
    now, counted, days = at.astimezone(UTC), 0.0, left
    if program.steps[index].counted is Counted.TIME:
        # As far into that day as the day is now, and not into the one after it: a day can have 25 hours
        today = (now - _days_of(found.record, at, day_begins).last(now)).total_seconds()
        counted, days = left * DAY + min(today, DAY - 1), 0
    put = _put(program, found, index, found.record.round, now, counted, days)
    return _then(found.passed, program, put, at, day_begins)


def shifted(
    program: Program,
    record: Record,
    at: datetime.datetime,
    day_begins: datetime.time | None = None,
    *,
    seconds: float = 0.0,
    days: int = 0,
) -> tuple[Place, str]:
    """The place moved along by a time or by whole days, or back with less than 0, and in words what of that
    was left over.

    Two hours more is two hours further into the step, which then ends two hours sooner. Past a step's end
    it goes on in the next, and before its beginning in the one before.

    A step that's counted in days has no hours to be moved by: it's moved by whole days. Moved by a time
    out of another step it stops there, at that step's beginning, or on its last day when it's moved back.
    By days it goes on in it with the whole days that are left. It stops at the program's beginning, and at
    the end of a step that waits for the user; past the program's end it's over.

    Raises MethodError, in words, for what can't be done.
    """
    if bool(seconds) == bool(days) or not math.isfinite(seconds) or abs(seconds) + abs(days) * DAY > LONGEST:
        raise MethodError("It's moved by a time or by days, 100 years at most")
    found = _to_go_on(program, record, at, day_begins)
    steps, amount = program.steps, seconds or days * DAY
    index, round = found.index, found.record.round
    step = steps[index]
    if step.counted is Counted.DAYS and seconds:
        raise MethodError("This step is counted in days. Move it by whole days: 1 day, 2 days")
    if found.waiting and amount > 0:
        raise MethodError('It waits at the end of its step. "Next step" is what it goes on with')

    # Where it is in its step: the days it has had, or the time
    position = (found.day - 1) * DAY if step.counted is Counted.DAYS else found.step_time
    position += amount
    over = waits = False
    # What's left over, and why it stopped where it did, when that isn't a step counted in days
    left, stopped = 0.0, ""
    for walked in range(MOST_WALKED + 1):
        if walked == MOST_WALKED:
            raise MethodError("That's too far to move it at once")
        step = steps[index]
        length = nominal(step)
        if position < 0:
            if index == 0 and round == 0:
                left, position = -position, 0.0
                stopped = "It's at its beginning"
                break
            index, round = (index - 1, round) if index else (len(steps) - 1, round - 1)
            step = steps[index]
            if step.counted is Counted.TIME:
                position += nominal(step)
            else:
                back = max(math.floor(-position / DAY), 1) if days else 1
                left += max(-position - back * DAY, 0.0) if days else -position
                position = nominal(step) - back * DAY
                if not days:
                    break
        elif position >= length:
            if step.ends is Ends.USER:
                left, position, waits = position - length, length, True
                stopped = f'It\'s at the end of step {index + 1}, which waits for "next step"'
                break
            position -= length
            if index + 1 == len(steps) and (
                program.repeat is Repeat.ONCE or (program.repeat is Repeat.TIMES and round + 1 >= program.times)
            ):
                over = True
                break
            index, round = (index + 1, round) if index + 1 < len(steps) else (0, round + 1)
            if steps[index].counted is Counted.DAYS:
                whole = math.floor(position / DAY) if days else 0
                left, position = left + position - whole * DAY, whole * DAY
                if not days:
                    break
        else:
            break

    now = at.astimezone(UTC)
    in_days = steps[index].counted is Counted.DAYS
    put = _put(program, found, index, round, now, 0.0 if in_days else position, int(position // DAY) if in_days else 0)
    if over:
        put = _after(program, put, index, now)
    elif waits:
        put = dataclasses.replace(put, waiting=True)
    said = ""
    if left > 0 and not over:
        where_it_is = stopped or f"Step {index + 1} is counted in days"
        said = f"{where_it_is}: {lasts(left)} {'was' if left == DAY else 'were'} left over"
    return _then(found.passed, program, put, at, day_begins), said


def carried(
    program: Program, record: Record, to: Program, at: datetime.datetime, day_begins: datetime.time | None = None
) -> Record:
    """The record of a place for another program picked in the first one's stead.

    The place is kept by the step's number and the time in it: day 6 of the third step is day 6 of
    the other program's third step, whatever that step's ID is. When it was entered stays too. In a
    step that's shorter than the time in it, the step is over at that moment, as for one made shorter.
    One that waited at its step's end doesn't wait any more: the other program's step says whether it does.

    Raises MethodError, in words, for a program that has no step of that number. A program that hasn't
    started or is over stays so: "start over" is the command for those.
    """
    found = place(program, record, at, day_begins)
    old = found.record
    if found.what in (Is.NOT_STARTED, Is.FINISHED) or old.entered is None:
        return old
    if old.number >= len(to.steps):
        has = f"only {len(to.steps)}" if to.steps else "none"
        raise MethodError(f"It's in step {old.number + 1}, and that program has {has}")
    step = to.steps[old.number]
    if found.what is Is.NO_VALUE:
        # Where it is can't be said by the program it had: the step of its number, as it was written down
        return dataclasses.replace(old, step=step.id)
    assert old.counting_since is not None and old.began is not None
    now = at.astimezone(UTC)
    # Up to when its time counted: where it stands, or now
    until = old.counting_since if old.waiting else old.frozen_since or max(now, old.counting_since)
    in_days = step.counted is Counted.DAYS
    days = 0
    if in_days:
        days = int(found.step_time // DAY)
        if program.steps[found.index].counted is Counted.DAYS:
            zone = _Days(at.tzinfo or UTC, day_begins or old.began.astimezone(at.tzinfo).time())
            days = _days_had(old, until, zone)
    return dataclasses.replace(
        old,
        step=step.id,
        counted=0.0 if in_days else found.step_time,
        days=days,
        counting_since=old.frozen_since or max(now, old.counting_since),
        waiting=False,
    )


def settled(program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None) -> Record:
    """The record with what's counted up to a moment written into it.

    For before a program is changed: a step that's then shorter than the time in it is over at the
    change, not at some moment before it, and the step after it begins then.
    """
    found = place(program, record, at, day_begins)
    if not _runs(found) or found.frozen or found.waiting:
        return found.record
    assert found.record.began is not None
    days = _Days(at.tzinfo or UTC, day_begins or found.record.began.astimezone(at.tzinfo).time())
    return _settled(program.steps[found.index], found.record, at.astimezone(UTC), days)
