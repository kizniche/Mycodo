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

**A step can count by what's measured** instead of the clock: its time goes on only while that's at its value.
Nothing is measured here. ``told()`` in process.py is told what was, and moves such a step on; here it stands at
what it has had until then, however often it's asked.

Nothing here reads a clock. Every moment in a record is in UTC, and the zone of the time that's asked
for says when a day changes (see schedule.py for what the zone has to be).
"""

import dataclasses
import datetime
import functools
import math
from collections.abc import Collection

from mycodo.methods import schedule as by_itself
from mycodo.methods.soak import PLACED, Own, Soak
from mycodo.methods.types import (
    LONGEST,
    MOST_OTHERS,
    MOST_POINTS,
    MOST_TASKS,
    Counted,
    Counts,
    Does,
    End,
    Ended,
    Ends,
    Is,
    MethodError,
    Of,
    Other,
    Overdue,
    Passed,
    Place,
    Program,
    Record,
    Repeat,
    Side,
    Soon,
    Step,
    Task,
    ToDo,
    Value,
    check_year,
)
from mycodo.text import lasts, named

UTC = datetime.UTC
DAY = 86400.0
# The shortest a round that repeats can be, in seconds, unless a step in it waits for the user
SHORTEST_ROUND = 1.0
# How many steps a place is walked through at once. What's left is walked the next time it's asked.
MOST_WALKED = 100_000
# How many steps are looked through at most for what comes soon
MOST_AHEAD = 200


def nominal(step: Step) -> float:
    """How long a step lasts as the program has it, in seconds."""
    return step.length * DAY if step.counted is Counted.DAYS else step.length


def round_length(program: Program) -> float:
    """How long one round lasts as the program has it, in seconds."""
    # Added up one by one, as time_at() and where() add them, so the three agree to the last digit
    return sum(nominal(step) for step in program.steps)


def lengths(program: Program) -> tuple[float, ...]:
    """How long each step lasts as the program has it, in seconds."""
    return tuple(nominal(step) for step in program.steps)


def counts_near(step: Step) -> bool:
    """Whether a step's time counts by what's measured."""
    return step.counts is Counts.NEAR


def by_measurement(program: Program) -> bool:
    """Whether a program has steps that count by what's measured: it needs somebody who measures."""
    return any(counts_near(step) for step in program.steps)


def needs_somebody(program: Program) -> bool:
    """Whether a program has steps in which somebody should be there: it stands after Mycodo was off in one."""
    return any(step.attended for step in program.steps)


def can_stand(program: Program) -> bool:
    """Whether a program can come to stand by itself, until somebody says that it goes on: after Mycodo was off, or
    since a step lasted the longest it can."""
    stops = any(step.longest > 0 and step.then is Overdue.STOP for step in program.steps)
    return stops or by_measurement(program) or needs_somebody(program)


def is_told(program: Program) -> bool:
    """Whether what's measured changes anything of a program: a step waits for it, or it ticks off something to do."""
    return by_measurement(program) or any(task.by is not None for step in program.steps for task in step.tasks)


def attended_since(
    program: Program,
    record: Record,
    since: datetime.datetime,
    now: datetime.datetime,
    day_begins: datetime.time | None = None,
) -> bool:
    """Whether a program was in a step where somebody should be there as Mycodo went off, or came to one since, by the
    clock.

    :param since: when it last ran
    """
    if not needs_somebody(program):
        return False
    before = place(program, record, since, day_begins)
    after = place(program, go_on(before.record), max(now, since), day_begins)
    steps = {before.record.step, after.record.step, *(one.step for one in after.passed)}
    return any(step.attended and step.id in steps for step in program.steps)


def other_of(program: Program, id: str) -> Other | None:
    """One of the values that a program has beside its own."""
    return next((one for one in program.others if one.id == id), None)


def set_by_hand(record: Record, now: datetime.datetime) -> tuple[Own, ...]:
    """The values a user set for the step a record is in, this time only: those that count at a moment. One that's set
    for some time comes after what was set for the rest of the step, and counts before it."""
    if record.finished is not None:
        return ()
    own, at = Soak.of_more(record.more).own, now.timestamp()
    return tuple(one for one in own if one.until is None or at < one.until)


def as_set(program: Program, record: Record, now: datetime.datetime) -> Program:
    """The program with the values that a user set in the step a record is in."""
    own = {one.id: one.value for one in set_by_hand(record, now)}
    if not own:
        return program

    def with_them(step: Step) -> Step:
        others = dict(step.others) | {id: value for id, value in own.items() if id and other_of(program, id)}
        value = own[""] if "" in own and step.does is Does.STAY else step.value
        return dataclasses.replace(step, others=tuple(others.items()), value=value)

    steps = tuple(with_them(step) if step.id == record.step else step for step in program.steps)
    return dataclasses.replace(program, steps=steps)


def waited_value(step: Step) -> Value:
    """The value that has to be measured in a step that waits for one."""
    return dict(step.others).get(step.by) if step.by else step.value


def others_of(program: Program, step: Step) -> dict[str, Value]:
    """What a step gives beside its own value, by the ID of each. None: nothing from here."""
    has = dict(step.others)
    return {one.id: has.get(one.id) for one in program.others}


def is_line(program: Program, index: int) -> bool:
    """Whether a step's value changes in a line. One between two equal values stays, and one of no time jumps."""
    steps, step = program.steps, program.steps[index]
    return (
        step.does is Does.LINE and nominal(step) > 0 and index + 1 < len(steps) and step.value != steps[index + 1].value
    )


def close_enough(program: Program, step: Step) -> float:
    """How far what's measured can be from the value a step waits for, for its time to count, in that value's unit."""
    if step.by:
        other = other_of(program, step.by)
        if other is not None and other.on_off:
            return 0.5
        return (step.near if step.near is not None or other is None else other.near) or 0.0
    return (program.near if step.near is None else step.near) or 0.0


def waits_by(step: Step) -> str:
    """Which value a step waits for and on which side of it, as it's kept. Nothing for the program's own and near it."""
    return f"{step.side.value}:{step.by}" if step.by or step.side is not Side.NEAR else ""


def to_reach(program: Program, index: int) -> tuple[float, ...]:
    """What's to be measured in a step: its value, or a line's two values and its length."""
    step = program.steps[index]
    if is_line(program, index):
        return (float(step.value or 0.0), float(program.steps[index + 1].value or 0.0), nominal(step))
    return (float(waited_value(step) or 0.0),)


def spent(record: Record, now: datetime.datetime) -> float:
    """How long the step a record is in has lasted, in seconds, without the time it stood frozen or cut."""
    soak = Soak.of_more(record.more)
    if soak.spent is not None:
        return soak.spent
    assert record.entered is not None
    return max(((record.frozen_since or now) - record.entered).total_seconds() - soak.stood, 0.0)


def _longest(step: Step, record: Record) -> float | None:
    """The longest a step can last this time, with what a user added to it. None: as long as it takes."""
    return step.longest + max(Soak.of_more(record.more).longer, 0.0) if step.longest > 0 else None


def _too_long_at(step: Step, record: Record) -> datetime.datetime | None:
    """When the step a record is in will have lasted the longest it can, or did. None while it stands, too."""
    longest, soak = _longest(step, record), Soak.of_more(record.more)
    if longest is None or record.entered is None or record.frozen_since is not None or soak.cut:
        return None
    return record.entered + datetime.timedelta(seconds=soak.stood + longest)


def length_now(step: Step, record: Record) -> float:
    """How long the step a record is in lasts this time: its own length, and what a user added to it."""
    if step.counted is Counted.DAYS or step.does is Does.LINE:
        return nominal(step)
    return max(nominal(step) + Soak.of_more(record.more).added, 0.0)


def comes_at(step: Step, task: Task, record: Record) -> float:
    """The step's time at which a task comes, for the step a record is in."""
    return task.after if task.of is Of.BEGIN else max(length_now(step, record) - task.after, 0.0)


def _open(step: Step, record: Record) -> tuple[Task, ...]:
    """The tasks that a step waits for at its end and that aren't done."""
    done = Soak.of_more(record.more).done
    return tuple(task for task in step.tasks if task.waits and task.id not in done)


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
    _check_others(program)
    steps = program.steps
    if len(steps) > MOST_POINTS:
        raise MethodError(f"It has {len(steps)} steps; the most is {MOST_POINTS}")
    seen: dict[str, int] = {}
    tasks: set[str] = set()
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
        _check_tasks(program, step, row, tasks)
        _check_its_others(program, step, row)
        if not (math.isfinite(step.longest) and 0 <= step.longest <= LONGEST):
            raise MethodError(f"Step {row}: the longest it can last is from 0 to 100 years", row)
        if step.attended and step.longest > 0 and step.then is Overdue.NEXT:
            raise MethodError(
                f"Step {row}: somebody should be there, so after its longest time it can only stop, not go on by "
                "itself",
                row,
            )
        if step.does is Does.FOLLOW:
            if not step.schedule:
                raise MethodError(f"Step {row} follows a schedule, and none is picked", row)
            if counts_near(step):
                if not step.by:
                    raise MethodError(f"Step {row} follows a schedule, so its time can't wait for the measurement", row)
                _check_near(program, step, row)
            continue
        by_itself.check_value(program, step.value, f"Step {row}", row)
        if step.does is Does.LINE:
            _check_line(program, index)
        if counts_near(step):
            _check_near(program, step, row)

    if program.near is not None and not (math.isfinite(program.near) and program.near > 0):
        raise MethodError("How far from the value is close enough has to be more than 0")
    if by_measurement(program) and program.laid:
        raise MethodError(
            "It has steps that wait for the measurement, and a method laid over it: what would be measured isn't the "
            "step's value then. Take one of the two away"
        )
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
    if steps and program.repeat is not Repeat.ONCE and sum(_at_most(step) for step in steps) < SHORTEST_ROUND:
        # One that repeats for ever in no time would never be walked to its end
        raise MethodError('A round that repeats lasts at least a second, unless a step in it waits for "Next step"')
    if program.end is End.VALUE:
        by_itself.check_value(program, program.end_value, "The value after its end", None)
        if program.end_value is None:
            raise MethodError("It says a value goes on after its end, and has none")


def _at_most(step: Step) -> float:
    """The longest a step can last by itself, in seconds: without end where it waits, unless it goes on after so
    long."""
    waits = step.ends is Ends.USER or counts_near(step) or any(one.waits for one in step.tasks)
    length = math.inf if waits else nominal(step)
    return min(length, step.longest) if step.longest > 0 and step.then is Overdue.NEXT else length


def _check_others(program: Program) -> None:
    """What the values can't be that a program has beside its own."""
    if len(program.others) > MOST_OTHERS:
        raise MethodError(f"It has {len(program.others)} other values; the most is {MOST_OTHERS}")
    ids, names = set[str](), set[str]()
    for one in program.others:
        if not one.name.strip():
            raise MethodError("Each of its other values needs a name")
        if not one.id or one.id in ids or one.name.strip().casefold() in names:
            raise MethodError(f'Two of its other values are called "{one.name}"')
        ids.add(one.id)
        names.add(one.name.strip().casefold())
        limits = [each for each in (one.lowest, one.highest) if each is not None]
        if one.on_off and (one.kind or limits):
            raise MethodError(f'"{one.name}" is on or off: it has no kind of measurement, no lowest and no highest')
        if not all(math.isfinite(each) for each in limits) or (len(limits) == 2 and limits[0] > limits[1]):
            raise MethodError(f'"{one.name}": its lowest and highest are numbers, the lowest first')
        if one.near is not None and not (math.isfinite(one.near) and one.near > 0):
            raise MethodError(f'"{one.name}": how far from it is close enough has to be more than 0')


def _check_its_others(program: Program, step: Step, row: int) -> None:
    seen = set[str]()
    for id, value in step.others:
        other = other_of(program, id)
        if other is None or id in seen:
            raise MethodError(f"Step {row} has a value that the program doesn't have, or has it twice: {id}", row)
        seen.add(id)
        by_itself.check_value(other, value, f'Step {row}, "{other.name}"', row)


def _check_ticked_by(program: Program, task: Task, which: str, row: int) -> None:
    """What can tick something off by itself: a value that can be measured, at a value it can have."""
    about: Program | Other | None = other_of(program, task.by) if task.by else program
    if about is None:
        raise MethodError(f"{which}: what it's done by isn't one of the program's values", row)
    if not (about.on_off or about.kind):
        raise MethodError(f'{which}: "{about.name}" is a plain number, which nothing measures', row)
    if task.to is None:
        raise MethodError(f'{which}: say what "{about.name or "the measurement"}" is once it\'s done', row)
    if task.side is Side.NEAR:
        raise MethodError(f"{which}: it's done at a value or beyond it, not near it", row)
    by_itself.check_value(about, task.to, which, row)


def _check_tasks(program: Program, step: Step, row: int, ids: set[str]) -> None:
    """
    :param ids: those of the tasks of the steps before it, to which this one's are added
    """
    if len(step.tasks) > MOST_TASKS:
        raise MethodError(f"Step {row} has {len(step.tasks)} things to do; the most is {MOST_TASKS}", row)
    for task in step.tasks:
        if not task.id or task.id in ids:
            raise MethodError(f"Step {row}: something to do in it has no ID, or that of another", row)
        ids.add(task.id)
        if not task.text.strip():
            raise MethodError(f"Step {row}: say what's to do", row)
        which = f'Step {row}, "{task.text}"'
        if not (math.isfinite(task.after) and task.after >= 0):
            raise MethodError(f"{which}: when it comes needs a time of 0 or more", row)
        if task.after > nominal(step):
            side = "after the step's end" if task.of is Of.BEGIN else "before the step's beginning"
            raise MethodError(f"{which} would come {side}: the step lasts {lasts(nominal(step))}", row)
        if task.by is not None:
            _check_ticked_by(program, task, which, row)
        if task.waits and task.ends:
            raise MethodError(f"{which}: the step waits for it, or ends with it, and not both", row)
        if not nominal(step) and step.ends is Ends.TIME and not counts_near(step) and not task.waits:
            raise MethodError(f"{which}: the step lasts no time, so it has to wait until that's done", row)


def _check_near(program: Program, step: Step, row: int) -> None:
    """What a step needs whose time counts by what's measured."""
    begins, other = f"Step {row} waits for the measurement", other_of(program, step.by) if step.by else None
    if step.by and other is None:
        raise MethodError(f"{begins} of a value that the program doesn't have: {step.by}", row)
    if other is not None:
        begins = f'Step {row} waits for "{other.name}"'
        if not (other.on_off or other.kind):
            raise MethodError(f"{begins}, which has to be on or off, or of a kind of measurement, such as °C", row)
        if other.on_off and step.side is not Side.NEAR:
            raise MethodError(f"{begins}, which is on or off: there's no more and no less of that", row)
    elif program.on_off:
        raise MethodError(f"{begins}, and on and off can't be measured", row)
    elif not program.kind or program.difference:
        raise MethodError(f"{begins}: the program's values have to be of a kind of measurement, such as °C", row)
    if step.does is Does.LINE and (step.by or step.side is not Side.NEAR):
        raise MethodError(f"{begins}, and goes in a line: then it can only wait near the program's own value", row)
    if step.counted is Counted.DAYS:
        raise MethodError(f"{begins}, so it's counted in minutes and hours, not by the calendar", row)
    if waited_value(step) is None:
        raise MethodError(f'{begins}, and says "nothing from here"', row)
    given = step.near if step.near is not None else other.near if other is not None else program.near
    # On one side of it, that's only how far it can come back again
    fits = given is None if step.side is not Side.NEAR or (other is not None and other.on_off) else False
    if not fits and (given is None or not (math.isfinite(given) and given > 0)):
        raise MethodError(f"{begins}: say how far from its value is close enough, more than 0", row)
    if not (math.isfinite(step.within) and 0 <= step.within <= LONGEST):
        raise MethodError(f"Step {row}: the time it should be reached in is from 0 to 100 years", row)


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


def beside(program: Program, leads: Place, *, before: bool = False) -> Spot:
    """The step a program is in that goes by the place of another, for one that has steps.

    One whose steps last as long as the other's is in the same step, whatever that waits for: by the time alone a
    step of no time would be over already. Any other goes by the other's time.
    """
    spot = where(program, leads.time, before=before or leads.at_end)
    if leads.what is not Is.VALUE or leads.lengths != lengths(program):
        return spot
    round, over = leads.record.round, limit(program)
    if program.repeat is Repeat.FOR:
        if spot.finished:
            return spot
    elif over is not None and round >= (program.times if program.repeat is Repeat.TIMES else 1):
        return where(program, over)
    return Spot(leads.index, round, min(leads.step_time, nominal(program.steps[leads.index])))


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
    # One that counts by what's measured has only what it was told
    since = 0.0 if counts_near(step) else (until - record.counting_since).total_seconds()
    return min(record.counted + since, length_now(step, record))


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
        counted=_step_time(step, record, at, days) if step.counted is Counted.TIME else record.counted,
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


def left_of_it(program: Program, record: Record, index: int) -> float | None:
    """For one that runs for so long: how much of that it had left as the step began. None for another."""
    if program.repeat is not Repeat.FOR:
        return None
    return program.lasts - time_at(program, index, record.round, 0.0)


def _ends_when_told(program: Program, step: Step, index: int, record: Record) -> tuple[datetime.datetime | None, bool]:
    """When a step that counts by what's measured is over: since it was told last, or it can't be said yet."""
    since, reached = record.counting_since, Soak.of_more(record.more).reached
    left, ends = left_of_it(program, record, index), None
    if reached and record.counted >= length_now(step, record):
        ends = since
    if left is not None:
        if left <= 0 or (left < nominal(step) and record.counted >= left):
            return since, True
        return ends, left == nominal(step)
    if program.repeat is Repeat.UNTIL:
        assert program.until is not None and since is not None
        until = max(program.until.astimezone(UTC), since)
        if ends is None or until <= ends:
            return until, True
    return ends, False


def _ends(
    program: Program, step: Step, index: int, record: Record, days: _Days
) -> tuple[datetime.datetime | None, bool]:
    """When the step a record is in is over, and whether the program is over with it. None: that's not known, since
    it counts by what's measured.

    The program can be over in the middle of a step: when it has run for as long as it says, or the
    date it runs until has come.
    """
    assert record.counting_since is not None
    if counts_near(step):
        return _ends_when_told(program, step, index, record)
    length = nominal(step)
    ends = _time_is(step, record, length_now(step, record), days)
    if step.counted is Counted.DAYS:
        # Not by its time, which a day of 23 hours leaves short: when the day changes after its last
        left = int(step.length) - record.days
        ends = days.after(record.counting_since, left) if left > 0 else record.counting_since
    over: datetime.datetime | None = None
    if program.repeat is Repeat.UNTIL:
        assert program.until is not None
        over = max(program.until.astimezone(UTC), record.counting_since)
    lasts_for = left_of_it(program, record, index)
    if lasts_for is not None and lasts_for <= length:
        # Over at the step's end, it's over with what was added to the step, or taken from it
        at_its_end = lasts_for == length and step.counted is Counted.TIME
        over = ends if at_its_end else _time_is(step, record, lasts_for, days)
    if over is not None and over <= ends:
        return over, True
    return ends, False


def _after(program: Program, record: Record, index: int, at: datetime.datetime) -> Record:
    """The record after the step it's in: at the beginning of the next, or over."""
    steps = program.steps
    if index + 1 < len(steps):
        return _begun(program, record, index, index + 1, record.round, at)
    round = record.round + 1
    if program.repeat is Repeat.ONCE or (program.repeat is Repeat.TIMES and round >= program.times):
        return _over_at(record, steps[index], at)
    return _begun(program, record, index, 0, round, at)


def _begun(program: Program, record: Record, index: int, next: int, round: int, at: datetime.datetime) -> Record:
    """The record at the beginning of the next step, or over in the one it's in, where a program that runs for so
    long has nothing left for another."""
    if program.repeat is Repeat.FOR and time_at(program, next, round, 0.0) >= program.lasts:
        return _over_at(record, program.steps[index], at)
    return _entered(record, program.steps[next], next, round, at)


def _over_at(record: Record, last: Step, at: datetime.datetime) -> Record:
    """The record of a program that's over with the step it's in."""
    # It stands at the end of its last step, however that was left: its time is its end
    return dataclasses.replace(
        record,
        finished=at,
        counting_since=at,
        counted=length_now(last, record) if last.counted is Counted.TIME else record.counted,
        days=int(last.length) if last.counted is Counted.DAYS else record.days,
        waiting=False,
        frozen_since=None,
        more=_standing_no_more(record).more(),
    )


def _standing_no_more(record: Record) -> Soak:
    """What's kept of the step without that it stands since Mycodo was off, or since that lasted too long."""
    soak = Soak.of_more(record.more)
    return dataclasses.replace(soak, cut=False, off=None, asks=False, too_long=False, stopped=False, spent=None)


def _rounds_to_skip(program: Program, record: Record, now: datetime.datetime) -> int:
    """How many whole rounds a record at a round's beginning can be moved on by, leaving the last to walk."""
    if any(step.counted is Counted.DAYS or step.ends is Ends.USER or counts_near(step) for step in program.steps):
        return 0
    if any(step.longest > 0 for step in program.steps):
        return 0
    if any(task.waits for step in program.steps for task in step.tasks):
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
# And until when the values count that a user set for some time
OWN = "own"


def moved(record: Record, seconds: float, only: Collection[str] = (*MOMENTS, OWN)) -> Record:
    """The record after the system's clock was set by so many seconds: every moment in it that was "now" as
    it was written is moved along. A beginning that's a date someone set isn't.

    :param only: which of its moments (``MOMENTS`` and ``OWN``)
    """
    along = datetime.timedelta(seconds=seconds)
    there = {name: getattr(record, name) for name in MOMENTS if name in only}
    if not record.began_now:
        there.pop("began", None)
    soak, more = Soak.of_more(record.more), record.more
    if OWN in only and any(one.until is not None for one in soak.own):
        own = [one if one.until is None else dataclasses.replace(one, until=one.until + seconds) for one in soak.own]
        more = dataclasses.replace(soak, own=tuple(own)).more()
    changed = {name: when + along for name, when in there.items() if when is not None}
    return dataclasses.replace(record, more=more, **changed)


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

    A program that waits for "next step" or for a task to be done, is frozen, or stands since Mycodo was off, stands,
    whatever it would end by: one that runs until a date is over when it goes on after that date, not while it stands.
    A step that counts by what's measured stands too, at what it was told, but for that date.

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
    if Soak.of_more(record.more).cut and record.finished is None:
        # The computer was started since, and its clock can be behind until it's set: it stands where it stood
        now = max((now, *(when for when in (record.began, record.counting_since) if when is not None)))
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
        step, soak = steps[index], Soak.of_more(record.more)
        if record.frozen_since is not None or soak.cut:
            break
        if not before and any(task.ends and task.id in soak.done for task in step.tasks):
            # What ends it was done while the program stood, or ends it since the program was changed: it's over now
            if walked >= most:
                behind = True
                break
            walked += 1
            did = next(task.text for task in step.tasks if task.ends and task.id in soak.done)
            had = _step_time(step, record, now, days)
            passed.append(_passed(program, record, index, now, had, ended=Ended.DONE, by=did))
            record = _after(program, dataclasses.replace(record, waiting=False), index, now)
            continue
        longest = _too_long_at(step, record)
        if longest is not None and (now < longest or (before and now == longest)):
            longest = None
        if record.waiting and (before or not soak.held or step.ends is Ends.USER or _open(step, record)):
            if longest is None:
                break
        elif record.waiting:
            # What it waited for was done, or was taken out of the program: it goes on from now
            if walked >= most:
                behind = True
                break
            walked += 1
            did = ", ".join(task.text for task in step.tasks if task.waits and task.id in soak.done)
            passed.append(_passed(program, record, index, now, ended=Ended.DONE, by=did))
            record = _after(program, record, index, now)
            continue
        ends, over = None, False
        if not record.waiting:
            ends, over = _ends(program, step, index, record, days)
        comes = ends is not None and (now > ends or (now == ends and not before))
        if longest is not None and (not comes or ends is None or longest < ends):
            # It lasts longer than it can
            if step.then is Overdue.STOP:
                record, ends = _stopped(step, record, longest, days), None
                break
            if walked >= most:
                behind = True
                break
            walked += 1
            its_time = None if record.waiting else _step_time(step, record, longest, days)
            over_now = _passed(program, record, index, longest, its_time, ended=Ended.LONGEST)
            passed.append(dataclasses.replace(over_now, overdue=True))
            record = _after(program, dataclasses.replace(record, waiting=False), index, longest)
            continue
        if ends is None or not comes:
            break
        if over:
            record = dataclasses.replace(_settled(step, record, ends, days), finished=ends)
            break
        if step.ends is Ends.USER or _open(step, record):
            # It stands at its end until a user says "next step", or did what's to do in it
            more = dataclasses.replace(soak, held=bool(_open(step, record))).more()
            record = dataclasses.replace(_settled(step, record, ends, days), waiting=True, more=more)
            # Once more round, for one that waits there for longer than it can
            continue
        if walked >= most:
            behind = True
            break
        walked += 1
        reached_only = counts_near(step) and nominal(step) == 0
        passed.append(_passed(program, record, index, ends, ended=Ended.REACHED if reached_only else Ended.TIME))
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


def _stopped(step: Step, record: Record, at: datetime.datetime, days: _Days) -> Record:
    """The record of a program that stands from a moment on, since its step has lasted the longest it can."""
    if not record.waiting:
        record = _settled(step, record, at, days)
    more = dataclasses.replace(Soak.of_more(record.more), cut=True, too_long=True, spent=spent(record, at)).more()
    return dataclasses.replace(record, more=more)


def as_if_there(program: Program) -> Program:
    """A program as if what's measured were at each step's value at once, and what's to do were done: that's how it can
    be drawn before it runs. When it will be so, nobody knows."""
    steps = tuple(
        dataclasses.replace(step, counts=Counts.ALWAYS, tasks=(), by="", side=Side.NEAR, longest=0.0)
        for step in program.steps
    )
    return dataclasses.replace(program, steps=steps)


def _was_reached(program: Program, record: Record, index: int) -> bool:
    """Whether what's measured was at the value of the step a record is in, for one that counts by that. A line has
    no such value."""
    near = counts_near(program.steps[index]) and not is_line(program, index)
    return near and Soak.of_more(record.more).reached


def _passed(
    program: Program,
    record: Record,
    index: int,
    left: datetime.datetime,
    had: float | None = None,
    *,
    ended: Ended,
    by: str = "",
) -> Passed:
    """
    :param had: the step's time as it was left. None: it was over, so everything that's to do in it had come
    :param ended: what ended it
    :param by: and what was done for that
    """
    step, reached = program.steps[index], _was_reached(program, record, index)
    done = Soak.of_more(record.more).done
    undone = tuple(
        (task.id, task.text)
        for task in step.tasks
        if task.id not in done and not task.ends and (had is None or has_come(program, record, index, task, had))
    )
    return Passed(step.id, index, record.round, record.entered, left, step.name, reached, undone, ended=ended, by=by)


def has_come(program: Program, record: Record, index: int, task: Task, step_time: float) -> bool:
    """Whether a task of the step a record is in has come, by the step's time."""
    step, soak = program.steps[index], Soak.of_more(record.more)
    if record.waiting or task.id in soak.came:
        return True
    if counts_near(step) and not is_line(program, index) and not soak.reached and not task.ends:
        # With 0 minutes after the beginning it comes when that's reached: add the grain. What ends the step can be
        # done before that, or it wouldn't be another way out of it.
        return False
    return step_time >= comes_at(step, task, record)


def _to_do(
    program: Program, record: Record, index: int, step_time: float, days: _Days, by_the_clock: bool
) -> tuple[ToDo, ...]:
    """What's to do in the step a record is in, in the order it comes."""
    step, found = program.steps[index], []
    done = Soak.of_more(record.more).done
    for task in sorted(step.tasks, key=lambda one: comes_at(step, one, record)):
        due, wanted = has_come(program, record, index, task, step_time), comes_at(step, task, record)
        at = _time_is(step, record, wanted, days) if by_the_clock and not due else None
        left = None if due or step.counted is Counted.DAYS else max(wanted - step_time, 0.0)
        found.append(ToDo(task.id, task.text, due, task.id in done, task.waits, at, left, task.ends, task.again))
    return tuple(found)


def soon(program: Program, found: Place, now: datetime.datetime) -> tuple[tuple[Soon, ...], float | None]:
    """What's to do that comes so soon that it's told of now, and the seconds until there's more of that. None: there
    isn't, or that isn't known yet.

    It looks ahead through steps whose time is known: not past one that waits for something, or for somebody.
    """
    every = [task.heads_up for step in program.steps for task in step.tasks]
    most, index = max(every, default=0.0), found.index
    if most <= 0 or found.what is not Is.VALUE or found.frozen or found.waiting or found.cut or found.behind:
        return (), None
    step, near = program.steps[index], counts_near(program.steps[index])
    if near and not found.counting:
        return (), None
    told: list[Soon] = []
    later: list[float] = []
    if program.repeat is Repeat.UNTIL and program.until is not None:
        over: float | None = (program.until - now).total_seconds()
    else:
        over = program.lasts - found.time if program.repeat is Repeat.FOR else None

    def see(task: Task, at: int, round: int, left: float) -> None:
        # What would come after the program is over never does
        if task.heads_up > 0 and left > 0 and (over is None or left < over):
            its = program.steps[at]
            if left <= task.heads_up:
                told.append(Soon(task.id, task.text, its.id, at + 1, its.name, round + 1, left))
            else:
                later.append(left - task.heads_up)

    tasks, round = {task.id: task for task in step.tasks}, found.record.round
    for one in found.to_do:
        left = one.left if one.left is not None else (one.at - now).total_seconds() if one.at is not None else None
        if left is not None and not (one.due or one.done):
            see(tasks[one.task], index, round, left)
    done: Collection[str] = Soak.of_more(found.record.more).done
    ends = found.left if near else (found.ends - now).total_seconds() if found.ends is not None else None
    for _ in range(MOST_AHEAD):
        if ends is None or _isnt_known(step, done) or (over is not None and ends >= over):
            break
        if ends - most >= min(later, default=ends + 1.0):
            # What comes after that is told of later than something before it
            break
        index, done = index + 1, ()
        if index == len(program.steps):
            index, round = 0, round + 1
            if program.repeat is Repeat.ONCE or (program.repeat is Repeat.TIMES and round >= program.times):
                break
        step = program.steps[index]
        if counts_near(step):
            # What's to do in it comes once its value is reached
            break
        in_days = step.counted is Counted.DAYS
        for task in step.tasks:
            after = task.after if task.of is Of.BEGIN else max(nominal(step) - task.after, 0.0)
            if after == 0 or not in_days:
                see(task, index, round, ends + after)
        ends = None if in_days else ends + nominal(step)
    return tuple(sorted(told, key=lambda one: one.left)), min(later, default=None)


def _isnt_known(step: Step, done: Collection[str]) -> bool:
    """Whether a step can end at another time than its length says: it waits for somebody, or can be over before."""
    return step.ends is Ends.USER or any(task.ends or (task.waits and task.id not in done) for task in step.tasks)


def _stands(program: Program, record: Record, passed: tuple[Passed, ...], now: datetime.datetime, days: _Days) -> Place:
    """The place a record that's walked forward says."""
    program = as_set(program, record, now)
    steps = program.steps
    index = min(record.number, len(steps) - 1)
    step = steps[index]
    soak = Soak.of_more(record.more)
    until = _until(record, now)
    if record.finished is not None or record.waiting or soak.cut:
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
    runs = record.finished is None
    running = runs and not record.waiting and record.frozen_since is None and not soak.cut
    ends = _ends(program, step, index, record, days)[0] if running else None
    # The time of one that counts by what's measured goes on when that's told, not by the clock
    steady = None if counts_near(step) else ends
    full = False
    left = None
    if runs and step.counted is Counted.TIME:
        left = length_now(step, record) - step_time
        if (lasts_for := left_of_it(program, record, index)) is not None:
            left = min(left, lasts_for - step_time)
    if ends is not None and step.counted is Counted.DAYS:
        steady = min(ends, days.after(until, 1))
        full = (until - days.last(until)).total_seconds() >= DAY
    longest, longest_at = _longest(step, record) if runs else None, _too_long_at(step, record) if runs else None
    if steady is not None and longest_at is not None:
        steady = min(steady, longest_at)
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
        counting=running and (soak.on or not counts_near(step)),
        # A step of no time has no end to be at, but where it waits, or as the last: the ones before it are passed
        at_end=runs
        and step_time >= nominal(step)
        and (nominal(step) > 0 or record.waiting or counts_near(step) or (over is not None and time >= over)),
        lengths=lengths(program),
        left=None if left is None else max(left, 0.0),
        reached=_was_reached(program, record, index),
        away=soak.away is not None and counts_near(step),
        late=soak.late and counts_near(step),
        cut=soak.cut and runs,
        off=soak.off if runs else None,
        too_long=soak.cut and soak.too_long and runs,
        stopped=soak.cut and soak.stopped and runs,
        own=tuple(dict.fromkeys(one.id for one in set_by_hand(record, now))),
        longest_at=longest_at,
        longest_left=None if longest is None else max(longest - spent(record, now), 0.0),
        attended=step.attended and runs,
        to_do=_to_do(program, record, index, step_time, days, running and not counts_near(step)) if runs else (),
        waits_for=tuple(task.text for task in _open(step, record)) if runs and record.waiting else (),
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
    # It can be over in the middle of it, and then not everything that's to do in it had come. Its moment and its time
    # were rounded, each for itself.
    in_days = program.steps[index].counted is Counted.DAYS
    had = record.days * DAY if in_days else record.counted + 0.001
    return _passed(program, record, index, record.finished, had, ended=Ended.PROGRAM)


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
    if not _runs(found) or found.frozen or found.cut:
        return found
    frozen, now = found.record, at.astimezone(UTC)
    if not found.waiting:
        # With what it had up to now written down: from here on only this moment counts
        frozen = _settled(program.steps[found.index], frozen, now, _days_of(frozen, at, day_begins))
    assert frozen.counting_since is not None
    # What a user set before that is off like the rest, where somebody should be there
    soak = Soak.of_more(frozen.more)
    own = tuple(dataclasses.replace(one, anyway=False) for one in soak.own)
    more = dataclasses.replace(soak, own=own).more()
    frozen = dataclasses.replace(frozen, frozen_since=max(now, frozen.counting_since), more=more)
    return _then(found.passed, program, frozen, at, day_begins)


def resume(program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None) -> Place:
    """The place with the program's time going on from a moment, after a freeze and after Mycodo was off. A change
    of day while it stood doesn't count."""
    found = place(program, record, at, day_begins)
    if not _runs(found) or not (found.frozen or found.cut):
        return found
    now, soak = at.astimezone(UTC), Soak.of_more(found.record.more)
    assert found.record.entered is not None
    # What stopped since it lasted too long gets its longest time once more
    had = 0.0 if soak.too_long else spent(found.record, now)
    stood = max((now - found.record.entered).total_seconds() - had, 0.0)
    more = dataclasses.replace(soak.going_on(), stood=stood).more()
    if found.cut:
        # What it had until then is written down in it, frozen or not
        assert found.record.counting_since is not None
        since = found.record.counting_since if found.waiting else max(now, found.record.counting_since)
        going = dataclasses.replace(found.record, frozen_since=None, counting_since=since, more=more)
        return _then(found.passed, program, going, at, day_begins)
    assert found.record.frozen_since is not None and found.record.began is not None
    days = _Days(at.tzinfo or UTC, day_begins or found.record.began.astimezone(at.tzinfo).time())
    step = program.steps[found.index]
    going = _settled(step, dataclasses.replace(found.record, frozen_since=None), found.record.frozen_since, days)
    going = dataclasses.replace(going, counting_since=max(now, found.record.frozen_since), more=more)
    return _then(found.passed, program, going, at, day_begins)


def cut(
    program: Program,
    record: Record,
    since: datetime.datetime,
    off: float | None,
    day_begins: datetime.time | None = None,
    *,
    asks: bool = False,
) -> Place:
    """The place after Mycodo was off, for one that isn't to go on by itself: it stands where it was then, and
    gives nothing, until ``resume()`` or a command that puts it elsewhere. One that's frozen or waits stands too.

    :param since: when it last ran
    :param off: for how many seconds Mycodo was off. None: that isn't known
    :param asks: that's to be found out yet. ``go_on()`` takes it away when it turns out short enough
    """
    found = place(program, record, since, day_begins)
    if not _runs(found) or found.behind:
        return found
    stands, had = found.record, spent(found.record, since.astimezone(UTC))
    if not (found.frozen or found.waiting or found.cut):
        days = _days_of(stands, since, day_begins)
        stands = _settled(program.steps[found.index], stands, since.astimezone(UTC), days)
    more = dataclasses.replace(Soak.of_more(stands.more), cut=True, off=off, asks=asks, spent=had).more()
    return _then(found.passed, program, dataclasses.replace(stands, more=more), since, day_begins)


def stop(program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None) -> Place:
    """The place of a program that a user stopped: it stands, and gives nothing, until ``resume()`` or a command that
    puts it elsewhere. One that's frozen or waits stands too, and so does one that stood already.

    Raises MethodError for one that isn't running.
    """
    found = _to_go_on(program, record, at, day_begins)
    soak = Soak.of_more(found.record.more)
    if not found.cut:
        cut_now = cut(program, found.record, at, None, day_begins)
        found = dataclasses.replace(cut_now, passed=(*found.passed, *cut_now.passed))
    elif not soak.asks:
        return found
    # One that would have gone on by itself once it's known for how long Mycodo was off doesn't
    more = dataclasses.replace(Soak.of_more(found.record.more), stopped=True, asks=False).more()
    return _then(found.passed, program, dataclasses.replace(found.record, more=more), at, day_begins)


def set_value(
    program: Program,
    record: Record,
    id: str,
    value: Value,
    at: datetime.datetime,
    day_begins: datetime.time | None = None,
    *,
    seconds: float | None = None,
    back: bool = False,
) -> Place:
    """The place with one of the program's values as a user wants it in this step, this time only. The program stays as
    it is, and the next step has its own again.

    :param id: the value's, or nothing for the program's own
    :param value: None: it gives nothing, so what goes by it is off
    :param seconds: for how long. None: until the step is over
    :param back: as the program says again
    Raises MethodError, in words, for what can't be done.
    """
    found = _to_go_on(program, record, at, day_begins)
    if found.cut:
        raise MethodError('It stands, and gives nothing: press "Resume" first')
    step, now = program.steps[found.index], at.astimezone(UTC)
    about: Program | Other | None = other_of(program, id) if id else program
    if about is None:
        raise MethodError("The program has no such value")
    name = f'"{about.name}"' if id else "It"
    soak = Soak.of_more(found.record.more)
    kept = tuple(one for one in soak.own if one.until is None or now.timestamp() < one.until)
    # One for some time is over then, and what was set for the rest of the step counts again
    lasts = not back and seconds is not None
    kept = tuple(one for one in kept if one.id != id or (lasts and one.until is None))
    if not back:
        if not id and step.does is not Does.STAY:
            how = "changes in a line" if step.does is Does.LINE else "follows a schedule"
            raise MethodError(f"The value of this step {how}, so it can't be set to another one")
        if value is None and counts_near(step) and step.by == id:
            raise MethodError(f"{name} can't be off: the step waits for it")
        if value is not None:
            _within_its_limits(about, value, name)
            by_itself.check_value(about, value, name, None)
        if seconds is not None and not (math.isfinite(seconds) and 0 < seconds <= LONGEST):
            raise MethodError("Say for how long: more than 0 seconds, and 100 years at most")
        until = None if seconds is None else now.timestamp() + seconds
        kept = (*kept, Own(id, value, until, anyway=found.frozen))
    if counts_near(step) and step.by == id:
        # What it waits for is another value now: that's to be measured first
        soak = dataclasses.replace(soak, fits=False, on=False)
    more = dataclasses.replace(soak, own=kept).more()
    return _then(found.passed, program, dataclasses.replace(found.record, more=more), at, day_begins)


def _within_its_limits(about: Program | Other, value: Value, name: str) -> None:
    if isinstance(value, bool) or value is None:
        return
    if about.lowest is not None and value < about.lowest:
        raise MethodError(f"{name} is below the program's lowest")
    if about.highest is not None and value > about.highest:
        raise MethodError(f"{name} is above the program's highest")


def go_on(record: Record) -> Record:
    """The record of a program that goes on after Mycodo was off for a short while: as if it hadn't been. The time
    of a step that goes by the clock went on meanwhile, and what's measured has to be seen again."""
    return dataclasses.replace(record, more=Soak.of_more(record.more).going_on().more())


def more_time(
    program: Program,
    record: Record,
    seconds: float,
    at: datetime.datetime,
    day_begins: datetime.time | None = None,
) -> Place:
    """The place with so much more time for the step it's in, this time only, or less, down to what it has had. One
    that waits at its step's end goes on for that time, and waits again then. A step that can last only so long can
    last as much longer; while it still waits for its value or its switch, that's all it gets.

    Raises MethodError, in words, for what can't be done.
    """
    found = _to_go_on(program, record, at, day_begins)
    step, now = program.steps[found.index], at.astimezone(UTC)
    if not math.isfinite(seconds) or not 0 < abs(seconds) <= LONGEST:
        raise MethodError("Say how much more time, or less with a minus: 100 years at most")
    if step.counted is Counted.DAYS:
        raise MethodError("This step is counted in days. Put it on another day instead")
    if step.does is Does.LINE:
        raise MethodError("This step's value changes in a line, and would jump. Freeze it to have it wait")
    had = Soak.of_more(found.record.more)
    if max(nominal(step) + had.added, step.longest + had.longer) + seconds > LONGEST:
        raise MethodError("A step lasts 100 years at most")
    # The longest can only be made as short as what it has lasted already
    over = min(max(spent(found.record, now) - step.longest, 0.0), max(had.longer, 0.0))
    if step.longest > 0 and counts_near(step) and not found.reached:
        added, longer = had.added, max(max(had.longer, 0.0) + seconds, over)
        if longer == had.longer:
            raise MethodError("It still waits, and was given no more time that could be taken away")
    else:
        added = max(had.added + seconds, found.step_time - nominal(step))
        if added == had.added:
            raise MethodError("It has had its time already: there's none to take away")
        longer = had.longer + added - had.added if step.longest > 0 else 0.0
        longer = max(longer, over) if over > 0 else longer
    record = found.record
    if not (found.frozen or found.cut):
        record = _settled(step, record, now, _days_of(record, at, day_begins))
    # What had come stays so, also where it comes so long before the end and that's later now
    came = tuple(one.task for one in found.to_do if one.due)
    more = dataclasses.replace(had, added=added, longer=longer, came=came, held=False).more()
    record = dataclasses.replace(record, waiting=False, more=more)
    return _then(found.passed, program, record, at, day_begins)


def done(
    program: Program, record: Record, task: str, at: datetime.datetime, day_begins: datetime.time | None = None
) -> Place:
    """The place with a task of the step it's in done, also before its moment. A step that waited for it at its end is
    over then, unless something keeps it there: another task, the user, or a freeze. One that ends with it is over, as
    with ``next_step()``. While the program stands it's only ticked off: the step is over once that goes on.

    Raises MethodError, in words, for one that isn't in this step.
    """
    found = _to_go_on(program, record, at, day_begins)
    if all(one.id != task for one in program.steps[found.index].tasks):
        raise MethodError("That isn't to do in the step it's in")
    soak = Soak.of_more(found.record.more)
    if task in soak.done:
        return found
    more = dataclasses.replace(soak, done=(*soak.done, task)).more()
    after = dataclasses.replace(found.record, more=more)
    if found.cut:
        # It stands until somebody says that it goes on, and is over then
        return _then(found.passed, program, after, at, day_begins)
    ends = next((one for one in program.steps[found.index].tasks if one.id == task and one.ends), None)
    if ends is not None:
        now = at.astimezone(UTC)
        left = _passed(program, after, found.index, now, found.step_time, ended=Ended.DONE, by=ends.text)
        after = _after(program, dataclasses.replace(after, waiting=False), found.index, now)
        return _then((*found.passed, left), program, after, at, day_begins)
    return _then(found.passed, program, after, at, day_begins)


def next_step(
    program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None
) -> Place:
    """The place at the beginning of the step after the one it's in, entered at a moment."""
    found = place(program, record, at, day_begins)
    if not _runs(found):
        return found
    now = at.astimezone(UTC)
    left = _passed(program, found.record, found.index, now, found.step_time, ended=Ended.NEXT)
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
    record, soak = _entered(found.record, program.steps[index], index, round, now), Soak()
    if (index, round) == (found.index, found.record.round):
        record = dataclasses.replace(record, entered=found.record.entered)
        soak = _standing_no_more(found.record)
        # It's in the step again: what was ticked off that ends it, while the program stood, is to be done again
        ending = {task.id for task in program.steps[index].tasks if task.ends}
        soak = dataclasses.replace(soak, done=tuple(one for one in soak.done if one not in ending))
        if program.steps[index].longest > 0 and record.entered is not None:
            # A user put it there: its longest time begins then
            soak = dataclasses.replace(soak, stood=max((now - record.entered).total_seconds(), 0.0))
    if counts_near(program.steps[index]) and is_line(program, index):
        # A user said where on it: it isn't put to where the measurement is
        soak = dataclasses.replace(soak, line=PLACED, of=to_reach(program, index))
    return dataclasses.replace(record, counted=counted, days=days, more=soak.more())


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
    the end of a step that waits for the user or for something to be done; past the program's end it's over.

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
    if found.waits_for and amount > 0:
        raise MethodError(f"It waits at the end of its step until {named(found.waits_for)} is done")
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
        here = (index, round) == (found.index, found.record.round)
        length = length_now(step, found.record) if here else nominal(step)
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
            tasks = _open(step, found.record) if here else tuple(one for one in step.tasks if one.waits)
            if step.ends is Ends.USER or tasks:
                left, position, waits = position - length, length, True
                until = f"until {named([one.text for one in tasks])} is done" if tasks else 'for "next step"'
                stopped = f"It's at the end of step {index + 1}, which waits {until}"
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
        held = bool(_open(steps[index], put))
        more = dataclasses.replace(Soak.of_more(put.more), held=held).more()
        put = dataclasses.replace(put, waiting=True, more=more)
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
        return dataclasses.replace(old, step=step.id, more=Soak.of_more(old.more).only_cut().more())
    assert old.counting_since is not None and old.began is not None
    now = at.astimezone(UTC)
    # Up to when its time counted: where it stands, or now
    stands = old.waiting or found.cut
    until = old.counting_since if stands else old.frozen_since or max(now, old.counting_since)
    in_days = step.counted is Counted.DAYS
    more = Soak.of_more(old.more).only_cut().more()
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
        counting_since=old.counting_since if found.cut else old.frozen_since or max(now, old.counting_since),
        waiting=False,
        more=more,
    )


def settled(program: Program, record: Record, at: datetime.datetime, day_begins: datetime.time | None = None) -> Record:
    """The record with what's counted up to a moment written into it.

    For before a program is changed: a step that's then shorter than the time in it is over at the
    change, not at some moment before it, and the step after it begins then.
    """
    found = place(program, record, at, day_begins)
    if not _runs(found) or found.frozen or found.waiting or found.cut:
        return found.record
    assert found.record.began is not None
    days = _Days(at.tzinfo or UTC, day_begins or found.record.began.astimezone(at.tzinfo).time())
    return _settled(program.steps[found.index], found.record, at.astimezone(UTC), days)
