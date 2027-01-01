"""What the widgets of a program show: where a run of it is, its steps, what's to do, and its drawing.

What was comes from the run's own records: the value the program had, and the step it was in. What's to come is worked
out from where it is now, as if nothing holds it up: a step that waits for the measurement, for something to be done or
for "Next step" goes on at once. So the drawing moves on while the program waits, and says "at the earliest".
"""

import dataclasses
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from datetime import time as time_of_day
from typing import Any, cast

from mycodo import methods as calc
from mycodo.measurements import Function, MeasurementStore, Point, StoreError
from mycodo.methods import (
    Counted,
    Does,
    Ends,
    Is,
    Passed,
    Place,
    Program,
    Record,
    Repeat,
    Side,
    Soak,
    Step,
    ToDo,
    TooMuchToDraw,
    words,
)
from mycodo.methods.program import nominal, round_length, time_at
from mycodo.services import DeviceInfo
from mycodo.services.methods import MethodInfo
from mycodo.services.places import RunNow
from mycodo.text import are_done, lasts, named
from mycodo.units import UnitError, Units
from mycodo.web import graphs
from mycodo.web.daemon import DaemonClient, DaemonDown, DaemonRefused
from mycodo.web.drawing import TOO_MUCH, Values
from mycodo.web.methods import OtherValue, Shown, goal_of, others_of
from mycodo.widgets import SECONDS, SPAN_MOST

logger = logging.getLogger("mycodo.web")
DAY = 86400.0
# How many steps to come are looked at, at most
MOST_AHEAD = 1000
# The channels of the Function that runs a program (mycodo.builtin.functions.run_program)
STEP, VALUE = 1, 3
# A drawing shows this much at least, in seconds
LEAST = 60.0


@dataclass(frozen=True)
class Stretch:
    """A step in the drawing: from when to when, and its number from 1."""

    begin: datetime
    end: datetime
    number: int
    round: int = 0
    # The one it's in
    now: bool = False


@dataclass(frozen=True)
class Task:
    """Something to do."""

    id: str
    text: str
    # When it comes, and in how long: about, for one in a step to come. None: it has come, or that isn't known
    at: datetime | None = None
    left: str = ""
    # It's in the step of now, and has come, was done, or is waited for
    here: bool = False
    due: bool = False
    done: bool = False
    waits: bool = False
    # The step is over once it's done
    ends: bool = False
    # What ticks it off by itself, in words
    once: str = ""
    # The step it's in: its number from 1, and what it's called. And the round, from 1.
    number: int = 0
    step: str = ""
    round: int = 1
    # In a step to come, whose beginning nobody knows for sure
    about: bool = False


@dataclass(frozen=True)
class StepLine:
    """A step as it's listed."""

    number: int
    name: str
    value: str
    # Its other values, in words
    others: str = ""
    # over, now, or nothing for one to come
    state: str = ""
    lasts: str = ""
    # That's what it waits for, and no time
    until: bool = False
    # It can last longer: it waits for something
    at_least: bool = False
    left: str = ""
    # How much of it is over, in percent
    part: int | None = None


@dataclass(frozen=True)
class Settable:
    """One of the program's values, which a user can have be something else in the step it's in."""

    # Its ID, nothing for the program's own, and what it's called
    id: str
    name: str
    on_off: bool
    symbol: str = ""
    # What it's at now, in words, and as its field has it
    at: str = ""
    number: str = ""
    on: bool = False
    # A user set it, until when in words
    by_hand: bool = False
    until: str = ""


@dataclass(frozen=True)
class Ahead:
    """What's to come of a run, if nothing holds it up."""

    # The program and the record that's drawn from now on
    program: Program
    record: Record
    # The step it's in, and those to come
    steps: Sequence[Stretch] = ()
    # When it's over. None: it goes on without end, or it isn't known
    finishes: datetime | None = None


@dataclass(frozen=True)
class Needed:
    """What somebody is needed for next."""

    # Something to do, by its text, or nothing where it's one of the two below
    task: str = ""
    # "Next step" is waited for, or somebody should be there while a step lasts
    next_step: bool = False
    attended: bool = False
    step: str = ""
    # In how long, in words. Nothing: now
    left: str = ""
    # Something before it can take longer
    earliest: bool = False


@dataclass
class ShownProgram:
    """A run as its widgets show it."""

    method: str
    # inactive, not_started, running, finished, or problem
    state: str
    # All of it in a line, where there's no step to show
    says: str = ""
    step: str = ""
    value: str = ""
    others: str = ""
    # What's left of the step, or its day, and why its time stands
    left: str = ""
    day: int = 0
    days: int = 0
    why: str = ""
    # What has to be done for the step to go on, in words, where that's what it waits for
    waits_on: str = ""
    # What it gives now, by the ID of each of its values ("" for its own): the number and the kind it's stored as
    gives: dict[str, tuple[float, str]] = field(default_factory=dict)
    late: bool = False
    # How long until the step has lasted the longest it can
    at_most: str = ""
    number: int = 0
    of: int = 0
    round: int = 1
    next: str = ""
    last: bool = False
    ends: datetime | None = None
    ends_in: str = ""
    # Not today or so: its day is said too
    ends_far: bool = False
    # Something can hold it up until then
    earliest: bool = False
    # A step can be over before its time, once something is done
    about: bool = False
    frozen: bool = False
    cut: bool = False
    # It waits for "Next step" and nothing else, so nothing is cut short by it
    waits_for_you: bool = False
    steps: list[StepLine] = field(default_factory=list)
    due: list[Task] = field(default_factory=list)
    later: list[Task] = field(default_factory=list)
    done: list[Task] = field(default_factory=list)
    missed: list[Task] = field(default_factory=list)
    # Its steps have something to do, or had
    has_tasks: bool = False
    # What a user can set in this step, and why the program's own value isn't among it
    settable: list[Settable] = field(default_factory=list)
    not_settable: str = ""
    # What "Resume" goes on with, in words. Something comes on then, so it's asked first.
    goes_on: str = ""
    comes_on: bool = False
    # The program's ID, which what's set in it is meant for
    method_id: str = ""
    # What somebody is needed for next, and that it's for nothing any more
    needed: Needed | None = None
    not_needed: bool = False

    @property
    def by_hand(self) -> str:
        """What a user set in this step, in words."""
        return ", ".join(
            f"{one.name} {one.at}{one.until and f' for {one.until} more'}" for one in self.settable if one.by_hand
        )


def _named(program: Program, index: int) -> str:
    return program.steps[index].name or f"Step {index + 1}"


def _holds_up(step: Step) -> bool:
    """Whether a step can last longer than its length."""
    return calc.counts_near(step) or step.ends is Ends.USER or any(task.waits for task in step.tasks)


def _lasts(step: Step, others: Sequence[OtherValue]) -> str:
    """How long a step lasts: a time, or what it waits for where that's all there is."""
    if nominal(step):
        return lasts(nominal(step))
    if step.ends is Ends.USER:
        return 'until "Next step"'
    by = next((one for one in others if one.id == step.by), None) if calc.counts_near(step) else None
    if by is not None:
        to = calc.waited_value(step)
        if isinstance(to, bool):
            return f'until "{by.name}" is {words.switched(to)}'
        return f'until "{by.name}" is at {words.beyond(by.shown.values.text(to), step.side)}'
    if calc.counts_near(step):
        return "until it's reached"
    waits = [task for task in step.tasks if task.waits]
    return f"until {are_done([task.text for task in waits])}" if waits else ""


def _others(
    step: Step,
    others: Sequence[OtherValue],
    given: Mapping[str, Any] | None = None,
    by_hand: Mapping[str, str] | None = None,
) -> str:
    """What a step has of the program's other values, in words: "Hot water 75 °C, Pump on". Not a switch it waits
    for: that's said with what it waits for.

    :param given: what the program gives now, for the step it's in. It's less than the step has while it stands, or
        while it's frozen where somebody should be there.
    :param by_hand: what to say after a value that a user set, by its ID
    """
    waited, said = step.by if calc.counts_near(step) else None, []
    has = {which: value for which, value in step.others if which != waited or not isinstance(value, bool)}
    for one in others:
        value, note = has.get(one.id), (by_hand or {}).get(one.id, "")
        if value is not None or note:
            off = value is None or (given is not None and given.get(one.id) is None)
            said.append(f"{one.name} {'off' if off else one.shown.values.text(value)}{note}")
    return ", ".join(said)


def _over(program: Program, line: StepLine) -> StepLine:
    """A step that's over: what it waited for isn't said any more."""
    length = line.lasts if nominal(program.steps[line.number - 1]) else ""
    return dataclasses.replace(line, state="over", lasts=length, until=False)


def _value(run: RunNow, index: int, values: Values) -> str:
    """What a step is at: 66 °C, 66 to 76 °C, or the schedule it follows."""
    step = run.program.steps[index]
    if step.does is Does.FOLLOW:
        held = run.held.get(step.schedule)
        return held.name if held is not None else ""
    if step.value is None and any(value is not None for _, value in step.others):
        # Its others say what it does
        return ""
    if step.value is None and run.program.others and not calc.is_line(run.program, index):
        return "all off"
    if calc.is_line(run.program, index):
        goes_to = values.text(run.program.steps[index + 1].value)
        begins = values.text(step.value)
        same = values.symbol and begins.endswith(f" {values.symbol}")
        return f"{begins.removesuffix(f' {values.symbol}') if same else begins} to {goes_to}"
    return values.text(step.value)


def _unheld(run: RunNow, place: Place) -> tuple[Program, Record]:
    """The program and the record of a run as they'd be if everything it waits for were there now."""
    steps = tuple(dataclasses.replace(step, ends=Ends.TIME) for step in calc.as_if_there(run.program).steps)
    program, record = dataclasses.replace(run.program, steps=steps), place.record
    step, soak = run.program.steps[place.index], Soak.of_more(record.more)
    now = run.now.astimezone(UTC)
    if place.frozen or place.cut:
        # With what it waits for: without it, it would pass steps here that nobody lists
        record = calc.resume(run.program, record, run.now, run.day_begins).record
        soak = Soak.of_more(record.more)
    if record.waiting:
        # It's at its end, and goes on from now
        record = dataclasses.replace(record, more=dataclasses.replace(soak, held=True).more())
    elif calc.counts_near(step) and step.counted is Counted.TIME:
        # Its time is what it was told, and goes on by the clock from now on
        record = dataclasses.replace(record, counted=place.step_time, counting_since=now)
    return program, record


def _stretch(one: Passed) -> Stretch:
    return Stretch(one.entered or one.left, one.left, one.number + 1, one.round)


def _finishes(program: Program, here: Place, since: datetime, day_begins: time_of_day | None) -> datetime | None:
    """When a program is over if nothing holds it up. None: it goes on without end, or for longer than can be said."""
    if program.repeat is Repeat.FOREVER:
        return None
    if program.repeat is Repeat.UNTIL:
        return program.until
    all_of_it = {Repeat.TIMES: program.times * round_length(program), Repeat.FOR: program.lasts}
    room = 2 * DAY if any(step.counted is Counted.DAYS for step in program.steps) else 60.0
    long = min(all_of_it.get(program.repeat, round_length(program)) + _added(here.record) + room, SPAN_MOST)
    end = calc.place(program, here.record, since + timedelta(seconds=long), day_begins, most=MOST_AHEAD)
    return end.record.finished if end.what is Is.FINISHED else None


def _added(record: Record) -> float:
    """How much longer the step it's in lasts than the program says: what a user added to it."""
    return max(Soak.of_more(record.more).added, 0.0)


def ahead(run: RunNow, until: datetime | None = None) -> Ahead:
    """What's to come of a run: of the round it's in, or up to a moment."""
    begins_now = run.place is None
    if run.place is None or run.place.what is Is.NOT_STARTED:
        # As it would go if it began now, or as it goes from the date it begins on
        steps = tuple(dataclasses.replace(step, ends=Ends.TIME) for step in calc.as_if_there(run.program).steps)
        program = dataclasses.replace(run.program, steps=steps)
        record = run.place.record if run.place is not None else calc.begin(run.now)
        since = run.now if begins_now else max(run.now, record.began or run.now)
    elif run.place.what is not Is.VALUE:
        return Ahead(run.program, run.place.record)
    else:
        (program, record), since = _unheld(run, run.place), run.now
    first = calc.place(program, record, since, run.day_begins)
    if first.what is not Is.VALUE:
        return Ahead(program, record, finishes=first.record.finished)
    length = 2 * round_length(program) + _added(first.record)
    room = timedelta(hours=3) if any(step.counted is Counted.DAYS for step in program.steps) else timedelta(minutes=1)
    try:
        far = max(until, since) if until is not None else since + timedelta(seconds=min(length, SPAN_MOST)) + room
        then = calc.place(program, first.record, far, run.day_begins, whole_rounds=until is None, most=MOST_AHEAD)
        finishes = _finishes(program, first, since, run.day_begins)
    except (OverflowError, ValueError):
        return Ahead(program, record)
    listed = [_stretch(one) for one in (*first.passed, *then.passed)]
    if then.what is Is.FINISHED and (last := calc.over_in(program, then.record)) is not None:
        # One that a date ends. One that ended with the program is among those it passed
        if not listed or (listed[-1].number, listed[-1].round) != (last.number + 1, last.round):
            listed.append(_stretch(last))
    elif then.what is Is.VALUE and then.record.entered is not None:
        end = min(then.ends, far) if then.ends is not None and until is not None else then.ends or far
        listed.append(Stretch(then.record.entered, end, then.index + 1, then.record.round))
    here = run.place
    if here is not None and here.what is Is.VALUE:
        # The step it's in is the first, since it was entered, and up to now where it only waits
        at = (here.index + 1, here.record.round)
        ends = since
        if listed and (listed[0].number, listed[0].round) == at:
            ends = listed.pop(0).end
        listed.insert(0, Stretch(here.record.entered or since, ends, *at, now=True))
    if until is None:
        # Of this round
        listed = [one for one in listed if one.round == listed[0].round]
    return Ahead(program, first.record, tuple(listed), finishes)


def _tasks_ahead(run: RunNow, steps: Sequence[Stretch]) -> list[Task]:
    """What's to do in the steps to come, with about when."""
    found, program = [], run.program
    until = program.until if program.repeat is Repeat.UNTIL else None
    for one in steps:
        if one.now or not 1 <= one.number <= len(program.steps):
            continue
        index = one.number - 1
        step, name = program.steps[index], _named(program, index)
        # The program can be over in the middle of it
        whole = _runs_for(program, index, one.round, nominal(step)) and (until is None or one.end < until)
        for task in step.tasks:
            after = task.after if task.of is calc.Of.BEGIN else nominal(step) - task.after
            at = one.begin + timedelta(seconds=after)
            if task.of is calc.Of.END and whole:
                at = one.end - timedelta(seconds=task.after)
            if _runs_for(program, index, one.round, after) and (until is None or at <= until):
                found.append(
                    Task(
                        task.id,
                        task.text,
                        at,
                        waits=task.waits,
                        ends=task.ends,
                        number=one.number,
                        step=name,
                        about=True,
                    )
                )
    return sorted(found, key=lambda one: one.at or run.now)


def _runs_for(program: Program, index: int, round: int, step_time: float) -> bool:
    """Whether a program is still running when a step has had so much time: one that runs for so long can be over in the
    middle of it."""
    return program.repeat is not Repeat.FOR or time_at(program, index, round, step_time) <= program.lasts + 0.001


def _to_do_here(run: RunNow) -> list[ToDo]:
    """What's to do in the step it's in, without what would come after the program is over."""
    stands, place, program = run.standing.answer.stands if run.standing else None, run.place, run.program
    if stands is None or place is None or stands.finished:
        return []
    until = program.until if program.repeat is Repeat.UNTIL else None
    after = {
        task.id: calc.comes_at(program.steps[place.index], task, place.record)
        for task in program.steps[place.index].tasks
    }
    found = []
    for one in stands.to_do:
        at = one.at or (run.now + timedelta(seconds=one.left) if one.left is not None else None)
        late = until is not None and at is not None and at > until
        runs = _runs_for(program, place.index, place.record.round, after.get(one.task, 0.0))
        if one.due or one.done or (runs and not late):
            found.append(one)
    return found


def _once(program: Program, task: ToDo, step: Step, units: Units, info: MethodInfo) -> str:
    """What ticks off something to do by itself, in words: "Kettle full" is on."""
    by = next((one for one in step.tasks if one.id == task.task), None)
    if by is None or by.by is None:
        return ""
    other = next((one for one in others_of(units, info) if one.id == by.by), None)
    about, name = (other.shown, f'"{other.name}"') if other is not None else (Shown.of_method(units, info), "it")
    if isinstance(by.to, bool):
        return f"{name} is {words.switched(by.to)}"
    return f"{name} is at {words.beyond(about.values.text(by.to), by.side)}"


def _settable(units: Units, info: MethodInfo, run: RunNow, answer: calc.Answer) -> tuple[list[Settable], str]:
    """What a user can have be something else in the step a run is in, and why its own value can't be."""
    place, program = run.place, run.program
    if place is None or place.cut:
        return [], ""
    set_now = {one.id: one for one in calc.set_by_hand(place.record, run.now)}
    step, has = program.steps[place.index], calc.others_of(program, program.steps[place.index])

    def one(id: str, name: str, shown: Shown, wants: calc.Value, gives: calc.Value) -> Settable:
        by_hand = set_now.get(id)
        until = by_hand.until - run.now.timestamp() if by_hand is not None and by_hand.until is not None else None
        return Settable(
            id,
            name,
            shown.on_off,
            shown.symbol,
            shown.values.text(gives) if gives is not None else "off",
            shown.text(wants),
            gives is True,
            by_hand is not None,
            words.time_left(until) if until is not None else "",
        )

    found, why = [], ""
    if step.does is Does.STAY:
        shown = Shown.of_method(units, info)
        gives = answer.value if answer.what is Is.VALUE else None
        found.append(one("", shown.kind_name if shown.kind else "Value", shown, step.value, gives))
    else:
        why = "changes in a line" if step.does is Does.LINE else "follows a schedule"
    # A switch that steps wait for says what is so: nothing goes by what the program has of it
    sensors = {each.by for each in program.steps} | {task.by for each in program.steps for task in each.tasks}
    found += [
        one(other.id, other.name, other.shown, has[other.id], answer.others.get(other.id))
        for other in others_of(units, info)
        if not (other.shown.on_off and other.id in sensors)
    ]
    return found, f"The value of this step {why}, so it can't be set to another one." if why else ""


def _goes_on(units: Units, info: MethodInfo, run: RunNow) -> str:
    """What a run that's frozen or stands goes on with, in words: Boil: 98 °C, Pump on. 40 min left."""
    assert run.place is not None
    going = calc.resume(run.program, run.place.record, run.now, run.day_begins)
    if going.what is not Is.VALUE:
        return "Then the program is over."
    then = dataclasses.replace(run, program=calc.as_set(run.program, going.record, run.now))
    step = then.program.steps[going.index]
    gives = [_value(then, going.index, Shown.of_method(units, info).values), _others(step, others_of(units, info))]
    stands = calc.value(run.program, run.now, place=going, methods=run.held).stands
    left = f". {words.time_left(stands.left)} left" if stands is not None and stands.left else ""
    has = ", ".join(one for one in gives if one)
    return f"It goes on with {_named(run.program, going.index)}{f': {has}' if has else ''}{left}."


async def set_by_form(
    daemon: DaemonClient, units: Units, info: MethodInfo, run_id: str, form: Mapping[str, Any], by: str
) -> str:
    """Have values of the step a run is in be something else, as its form has them. Gives what's wrong.

    :param form: ``set`` is the button: what's to be done, and the ID of the value. Without a value it's every number
        that was typed.
    """
    others = {one.id: one for one in others_of(units, info)}

    def about(which: str) -> tuple[Shown, str] | None:
        if not which:
            return Shown.of_method(units, info), "The value"
        return (others[which].shown, f'"{others[which].name}"') if which in others else None

    def typed(name: str) -> str:
        value = form.get(name)
        return value.strip() if isinstance(value, str) else ""

    if typed("method") and typed("method") != info.id:
        return "Another program was begun meanwhile: look at it again"
    do, colon, which = typed("set").partition(":")
    ids = [which]
    if do == "number" and not colon:
        ids = [one for one in ("", *others) if typed(f"number.{one}") != typed(f"was.{one}")]
        if not ids:
            return "No other number was typed"
    asked = []
    for one in ids:
        found = about(one)
        if found is None or do not in ("on", "off", "nothing", "program", "number"):
            return "The program was changed meanwhile: look at it again"
        given: dict[str, Any] = {"value": one, "how": do}
        shown, name = found
        if do == "number":
            if typed(f"symbol.{one}") != shown.symbol:
                return "It's shown in another unit now: look at it again"
            number = shown.typed_number(typed(f"number.{one}"))
            if number is None:
                return f"{name} needs a number"
            given["number"] = number
        given |= {part: int(typed(part)) for part in ("step", "round") if typed(part).isdecimal()}
        if typed("for").isdecimal() and do != "program":
            given["seconds"] = float(typed("for"))
        asked.append(given)
    try:
        for given in asked:
            await daemon.command(run_id, "set_value", given, by=by)
    except DaemonDown:
        return "The daemon isn't running, so nothing can be set."
    except DaemonRefused as error:
        return str(error)
    return ""


def _in(moment: datetime, now: datetime) -> str:
    return words.time_left(max((moment - now).total_seconds(), 0.0))


def shown(units: Units, run: RunNow, info: MethodInfo) -> ShownProgram:
    """A run as its widgets show it."""
    values, others = Shown.of_method(units, info).values, others_of(units, info)
    # Its steps as they are now, with what a user set in the one it's in
    if run.place is not None and run.place.record.step:
        run = dataclasses.replace(run, program=calc.as_set(run.program, run.place.record, run.now))
    program = run.program
    listed = [
        StepLine(
            index + 1,
            _named(program, index),
            _value(run, index, values),
            _others(step, others),
            lasts=_lasts(step, others),
            until=not nominal(step),
            at_least=nominal(step) > 0 and _holds_up(step),
        )
        for index, step in enumerate(program.steps)
    ]
    found = ShownProgram(info.name, "inactive", steps=listed, of=len(listed), method_id=info.id)
    standing, place = run.standing, run.place
    if standing is None:
        return found
    answer, stands = standing.answer, standing.answer.stands
    goal = goal_of(units, info, answer)
    found.says = words.says(answer, goal)
    if stands is None or place is None:
        found.state = "not_started" if answer.what is Is.NOT_STARTED else "problem"
        return found
    found.number, found.round = stands.number, stands.round
    found.missed = [
        Task(one.task, one.text, number=one.number, step=one.name, round=one.round) for one in standing.missed
    ]
    found.has_tasks = bool(found.missed) or any(step.tasks for step in program.steps)
    if stands.finished:
        found.state = "finished"
        found.steps = [_over(program, one) for one in listed]
        return found
    index = stands.number - 1
    found.state, found.step, found.value = "running", _named(program, index), listed[index].value
    found.settable, found.not_settable = _settable(units, info, run, answer)
    notes = {one.id: f" (by hand{one.until and f', {one.until} more'})" for one in found.settable if one.by_hand}
    found.value = f"{found.value or 'off'}{notes['']}" if "" in notes else found.value
    found.others = _others(program.steps[index], others, answer.others, notes)
    listed[index] = dataclasses.replace(listed[index], others=found.others)
    # Not for a step that only takes its time: it's over before that
    if stands.longest_left is not None and _holds_up(program.steps[index]) and not (stands.cut or stands.frozen):
        found.at_most = words.time_left(stands.longest_left)
    found.day, found.days = stands.day, stands.days
    found.frozen, found.cut, found.late = stands.frozen, stands.cut, stands.late and not stands.reached
    found.waits_for_you = stands.waiting and not stands.waits_for
    if found.frozen or found.cut:
        found.goes_on = _goes_on(units, info, run)
        found.comes_on = found.cut or bool(answer.off)
    found.why = words.waits(stands, goal)
    found.waits_on = named(stands.waits_for) if stands.waits_for and not (stands.cut or stands.frozen) else ""
    kinds = {"": str(info.settings.get("kind") or "")} | {one.id: one.shown.kind for one in others}
    for which, value in {"": answer.value, **answer.others}.items():
        if value is not None and not isinstance(value, bool) and kinds.get(which):
            found.gives[which] = float(value), kinds[which]
    had = place.step_time
    if stands.left is not None:
        found.left = words.time_left(stands.left) if stands.left else ""
        whole = had + stands.left
    else:
        whole = nominal(program.steps[index])
    part = round(100 * min(had / whole, 1.0)) if whole > 0 else None
    now_line = dataclasses.replace(listed[index], state="now", left=found.left, part=part)
    found.steps = [
        now_line if at == index else _over(program, one) if at < index else one for at, one in enumerate(listed)
    ]

    to_come = ahead(run)
    after = [one for one in to_come.steps if not one.now]
    if after:
        found.next = _named(program, after[0].number - 1)
    elif program.repeat is not Repeat.ONCE and (
        to_come.finishes is None or (to_come.steps and to_come.finishes > to_come.steps[-1].end + timedelta(seconds=1))
    ):
        found.next = _named(program, 0)
    else:
        found.last = True
    if to_come.finishes is not None:
        found.ends, found.ends_in = to_come.finishes, _in(to_come.finishes, run.now)
        found.ends_far = (to_come.finishes - run.now).total_seconds() > DAY / 2
        # Where a date ends it, that's what it ends at
        by_date = program.repeat is Repeat.UNTIL and to_come.finishes == program.until
        rounds = program.repeat is not Repeat.ONCE
        still = program.steps if rounds else program.steps[index:]
        # A step without a length can't be over sooner than it's drawn
        found.about = not by_date and any(task.ends for step in still if nominal(step) for task in step.tasks)
        found.earliest = not (by_date or found.about) and (bool(found.why) or any(_holds_up(step) for step in still))
    for one in _to_do_here(run):
        task = Task(
            one.task,
            one.text,
            one.at,
            words.time_left(one.left) if one.left else _in(one.at, run.now) if one.at is not None else "",
            here=True,
            due=one.due,
            done=one.done,
            waits=one.waits,
            ends=one.ends,
            once=_once(program, one, program.steps[index], units, info),
            number=stands.number,
            step=found.step,
            round=stands.round,
        )
        (found.done if one.done else found.due if one.due else found.later).append(task)
    for ahead_of in _tasks_ahead(run, to_come.steps):
        at = ahead_of.at
        # Without a time where it comes as the next step begins: how long that is isn't known when this one waits
        soon = at is None or (at - run.now).total_seconds() < 1
        found.later.append(ahead_of if soon or at is None else dataclasses.replace(ahead_of, left=_in(at, run.now)))
    if not (found.cut or found.frozen):
        found.needed = _needed(run, found, to_come)
        if found.needed is None or found.needed.task not in stands.waits_for:
            # Something else is to do as well: both are said then
            found.waits_on = ""
        # In the rounds to come it's as in this one
        found.not_needed = found.needed is None and (
            program.repeat is Repeat.ONCE or not any(_needs_somebody(step) for step in program.steps)
        )
    return found


def _needs_somebody(step: Step) -> bool:
    return step.attended or step.ends is Ends.USER or bool(step.tasks)


def _needed(run: RunNow, found: ShownProgram, to_come: Ahead) -> Needed | None:
    """What somebody is needed for next in this round: something to do, "Next step", or to be there while a step
    lasts. None: nothing."""
    program, now = run.program, run.now
    step = program.steps[found.number - 1]
    if found.due:
        return Needed(task=found.due[0].text, step=found.step)
    if found.waits_for_you:
        return Needed(next_step=True, step=found.step)
    if step.attended:
        return Needed(attended=True, step=found.step)
    # When each is at the earliest, the step it's in, and whether that's the step of now
    comes: list[tuple[datetime, Needed, int, bool]] = []
    for one in _to_do_here(run):
        if not (one.due or one.done) and (one.at is not None or one.left is not None):
            at = one.at or now + timedelta(seconds=one.left or 0.0)
            comes.append((at, Needed(task=one.text, step=found.step), found.number, True))
    for task in _tasks_ahead(run, to_come.steps):
        if task.at is not None:
            comes.append((task.at, Needed(task=task.text, step=task.step), task.number, False))
    for one_step in to_come.steps:
        its, name = program.steps[one_step.number - 1], _named(program, one_step.number - 1)
        if its.attended and not one_step.now:
            comes.append((one_step.begin, Needed(attended=True, step=name), one_step.number, False))
        if its.ends is Ends.USER:
            comes.append((one_step.end, Needed(next_step=True, step=name), one_step.number, one_step.now))
    if not comes:
        return None
    # Of two at the same time, what's to do says more than that somebody should be there
    at, needed, number, here = min(comes, key=lambda one: (one[0], one[1].attended))
    before = program.steps[found.number - 1 : number - 1]
    waits = bool(found.why) or (not here and any(_holds_up(one) for one in before))
    if not here and calc.counts_near(program.steps[number - 1]) and needed.task:
        # It comes once its step has reached its value
        waits = True
    left = _in(at, now) if (at - now).total_seconds() >= 1 else ""
    return dataclasses.replace(needed, left=left, earliest=waits)


# The drawing


class _Nothing:
    """A store without values, for a drawing of only what's to come."""

    async def range(self, *_: Any, **__: Any) -> list[Point]:
        return []

    async def aggregate(self, *_: Any, **__: Any) -> list[Point]:
        return []

    async def before(self, *_: Any, **__: Any) -> Point | None:
        return None


def _ms(moment: datetime) -> int:
    return round(moment.timestamp() * 1000)


def _shares_unit(
    units: Units, info: MethodInfo, measured: graphs.Measured | None
) -> tuple[Values, float | None, str | None]:
    """How the program's values are shown: in the unit of what's measured, where the two can share an axis. With what
    a distance from a value is multiplied with (None: it can't be drawn), and the unit."""
    its = Shown.of_method(units, info)
    if its.on_off or not its.kind:
        return its.values, None, None
    unit = its.unit
    if measured is not None and not its.difference and measured.measurement.kind == its.kind:
        unit = measured.measurement.display_unit or measured.measurement.storage_unit
    try:
        out = units.conversion(units.values_in(its.kind), unit)
        symbol = units.unit(unit).symbol
    except UnitError:
        return its.values, None, its.unit
    if its.difference:
        return its.values, None, its.unit
    return Values(out, symbol, linear=out.linear), out.factor if out.linear else None, unit


def _was_in(points: Sequence[graphs.Pair], until: datetime) -> list[Stretch]:
    """The steps a run was in, from the numbers that were recorded."""
    found: list[Stretch] = []
    for time, value in points:
        at = datetime.fromtimestamp(time / 1000, UTC)
        if value is None or at >= until:
            continue
        number = round(value)
        if found and found[-1].number == number:
            continue
        if found:
            found[-1] = dataclasses.replace(found[-1], end=at)
        found.append(Stretch(at, until, number))
    return found


def _close(
    points: Sequence[graphs.Pair], steps: Sequence[Stretch], program: Program, factor: float | None
) -> list[graphs.Pair]:
    """What's close enough to the program, as a band around its line in the steps that wait for the measurement to be
    near that. One that waits for more or less than its value, or for another value, has none."""
    band: list[graphs.Pair] = []
    if factor is None:
        return band
    for one in steps:
        if not 1 <= one.number <= len(program.steps):
            continue
        step = program.steps[one.number - 1]
        near = calc.counts_near(step) and not step.by and step.side is Side.NEAR
        far = abs(calc.close_enough(program, step) * factor) if near else 0.0
        begin, end = _ms(one.begin), _ms(one.end)
        within = [point for point in points if begin <= point[0] <= end and point[1] is not None]
        if not far or not within:
            continue
        # At a jump there are two values: the later is this step's as it begins, and the earlier as it ends
        while len(within) > 1 and within[1][0] == within[0][0] == begin:
            within.pop(0)
        while len(within) > 1 and within[-1][0] == within[-2][0] == end:
            within.pop()
        band += [[at, value - far, value + far] for at, value in within]
        band.append([within[-1][0], None, None])
    return band


def _stretch_of(
    run: RunNow, options: Mapping[str, Any], to_come: Ahead, round_began: datetime | None
) -> tuple[datetime, datetime]:
    """From when to when a drawing goes."""
    now, record = run.now.astimezone(UTC), to_come.record
    if options.get("shows") == "around":
        by = SECONDS.get(str(options.get("around_unit")), 3600)
        before, after = (min(float(options.get(name) or 0.0) * by, SPAN_MOST / 2) for name in ("before", "after"))
        return now - timedelta(seconds=before), now + timedelta(seconds=max(after, LEAST - before))
    here = next((one for one in to_come.steps if one.now), None)
    if options.get("shows") == "step" and here is not None:
        begin, end = here.begin, here.end
    elif record.finished is not None:
        begin, end = record.began or record.finished, record.finished
    else:
        begin = to_come.steps[0].begin if to_come.steps else now
        if run.place is not None and run.place.what is Is.VALUE:
            begin = min(round_began or record.began or begin, begin)
        end = to_come.steps[-1].end if to_come.steps else now
        if to_come.finishes is not None:
            end = min(end, to_come.finishes)
    if (end - begin).total_seconds() < LEAST:
        end = begin + timedelta(seconds=LEAST)
    return begin, min(end, begin + timedelta(seconds=SPAN_MOST))


async def _round_began(store: MeasurementStore, run: RunNow, steps_id: str) -> datetime | None:
    """When the round it's in began, for a program that repeats: as the first step was recorded after another one. None
    for the first round, which began as the program did."""
    place, now = run.place, run.now.astimezone(UTC)
    if place is None or place.record.round == 0 or place.record.began is None:
        return None
    if place.index == 0:
        return place.record.entered
    # So long ago at least, as far as its own time goes
    along = place.time - place.record.round * round_length(run.program)
    since = max(place.record.began, now - timedelta(seconds=min(2 * along + DAY, SPAN_MOST)))
    every = timedelta(seconds=max(1, round((now - since).total_seconds() / 2000)))
    try:
        points = await store.aggregate(steps_id, since, now, every, Function.LAST) if steps_id else []
    except StoreError:
        points = []
    was = _was_in([[_ms(point.time), point.value] for point in points], now)
    began = [one.begin for before, one in zip(was, was[1:], strict=False) if one.number == 1 and before.number != 1]
    return began[-1] if began else now - timedelta(seconds=along)


async def drawn(
    store: MeasurementStore | None,
    units: Units,
    known: Mapping[str, graphs.Measured],
    device: DeviceInfo,
    run: RunNow,
    info: MethodInfo,
    options: Mapping[str, Any],
    asked: tuple[datetime, datetime] | None,
    width: int,
    no_values: str = "",
) -> dict[str, Any]:
    """What a Program widget draws: the lines, axes and band as a graph has them (``mycodo.web.graphs``), and besides
    these ``now``, the ``steps`` and what's to do. Raises NotATime.

    :param asked: from when to when, for a part that's looked at closer
    :param no_values: why there's nothing of what was
    """
    reads = store if store is not None else cast(MeasurementStore, _Nothing())
    own = {one.channel: one for one in device.measurements}
    chosen = [options.get("measurement"), device.options.get("measurement")]
    ids = [str(one.get("measurement") or "") for one in chosen if isinstance(one, Mapping)]
    measured = next((known[one] for one in ids if one in known), None)
    values, factor, unit = _shares_unit(units, info, measured)
    now = run.now.astimezone(UTC)
    around = options.get("shows") == "around"

    began = await _round_began(reads, run, own[STEP].id if STEP in own else "")
    to_come = ahead(run)
    start, end = asked or _stretch_of(run, options, to_come, began)
    if around or (asked is not None and to_come.steps and to_come.steps[-1].end < end):
        to_come = ahead(run, end)
    if not 0 < (end - start).total_seconds() <= SPAN_MOST * 1.01:
        raise graphs.NotATime

    lines, of = [], dict(known)
    if VALUE in own:
        value = own[VALUE] if unit is None else dataclasses.replace(own[VALUE], display_unit=unit)
        of[value.id] = graphs.Measured(device, value)
        lines.append(_line("plan", value.id, options, "plan", "orange", "steps" if values.on_off else "line"))
    if measured is not None:
        lines.append(_line("measured", measured.measurement.id, options, "measured", "blue", "auto"))
        if options.get("others", True):
            lines += _beside(known, device, measured)
    if STEP in own:
        lines.append(_line("step", own[STEP].id, options, "plan", "gray", "steps") | {"own_axis": True})
    wanted = {"lines": lines, "gaps": options.get("gaps", True), "band": options.get("band", True)}
    until = min(end, now)
    problem = no_values

    async def past(source: MeasurementStore) -> dict[str, Any]:
        # A drawing of only what's to come has the same lines, with nothing in them yet
        to = until if until > start else end
        part = max(100, round(width * ((to - start) / (end - start))))
        return await graphs.graph(source, units, of, wanted, start, to, part, now)

    if until <= start:
        # Nothing was yet
        found = await past(cast(MeasurementStore, _Nothing()))
    else:
        try:
            found = await past(reads)
        except StoreError as error:
            logger.warning("A program's drawing has no past values: %s", error)
            problem = "InfluxDB didn't give the past values."
            found = await past(cast(MeasurementStore, _Nothing()))

    # What was recorded up to the step it's in, or up to its end
    entered = to_come.steps[0].begin if to_come.steps else run.place.record.finished if run.place else None
    by_id = {line["id"]: line for line in found["lines"]}
    step_line = by_id.pop("step", None)
    was = _was_in(step_line["points"], min(entered or now, now)) if step_line is not None else []
    steps = [*was, *to_come.steps]
    if "plan" in by_id:
        plan = by_id["plan"]
        plan |= {"name": info.name, "dashed": True, "symbol": values.symbol}
        problem = _put_ahead(plan, run, to_come, values, start, end) or problem
        plan["band"] = _close(plan["points"], steps, run.program, factor)
    found["lines"] = list(by_id.values())
    _without_axis(found, step_line)
    in_sight = [one for one in steps if one.end > start and one.begin < end]
    tasks = [one for one in _tasks_to_come(run) if one.at is not None and start <= one.at <= end]
    active = run.place is not None and run.place.what is Is.VALUE
    return found | {
        "from": _ms(start),
        "to": _ms(end),
        "now": _ms(now) if active else None,
        # Only drawn as it would be: it has no value yet
        "begun": run.place is not None and run.place.what is not Is.NOT_STARTED,
        "steps": [
            {
                "from": _ms(max(one.begin, start)),
                "to": _ms(min(one.end, end)),
                "number": one.number,
                "name": _named(run.program, one.number - 1) if 1 <= one.number <= len(run.program.steps) else "",
                "now": one.now and active,
            }
            for one in in_sight
        ],
        "tasks": [{"at": _ms(one.at), "text": one.text} for one in tasks if one.at is not None],
        "note": problem,
    }


def _line(id: str, measurement: str, options: Mapping[str, Any], of: str, color: str, drawn: str) -> dict[str, Any]:
    """A line as a graph's settings have one."""
    chosen, own = options.get(f"{of}_color") or "auto", options.get(f"{of}_own_color")
    named = {"color": color} if chosen == "auto" else {"color": chosen, "own_color": own}
    return {"id": id, "measurement": {"measurement": measurement}, "drawn": drawn, **named}


def _beside(
    known: Mapping[str, graphs.Measured], device: DeviceInfo, measured: graphs.Measured
) -> list[dict[str, Any]]:
    """What the program goes by for its other values, where it's the same kind as what's drawn: all on one axis."""
    found: dict[str, dict[str, Any]] = {}
    for row in device.options.get("others") or []:
        chosen = str((row.get("measurement") or {}).get("measurement") or "")
        one = known.get(chosen)
        if one is None or chosen == measured.measurement.id or one.measurement.kind != measured.measurement.kind:
            continue
        if not graphs.is_on_off(one.measurement):
            found[chosen] = _line(f"other-{len(found)}", chosen, {}, "", "auto", "auto")
    return list(found.values())


def _without_axis(found: dict[str, Any], line: Mapping[str, Any] | None) -> None:
    """Take the axis of a line away that isn't drawn."""
    if line is None or line["axis"] is None:
        return
    gone = line["axis"]
    found["axes"] = [axis for place, axis in enumerate(found["axes"]) if place != gone]
    for one in found["lines"]:
        if one["axis"] is not None and one["axis"] > gone:
            one["axis"] -= 1


def _put_ahead(
    line: dict[str, Any], run: RunNow, to_come: Ahead, values: Values, start: datetime, end: datetime
) -> str:
    """Add to the line of a program what's to come. Returns why it can't be drawn, or nothing."""
    began = to_come.record.began or run.now
    since = max(run.now.astimezone(UTC), start, began)
    until = min(end, to_come.finishes) if to_come.finishes is not None else end
    if to_come.record.finished is not None or since >= until or not to_come.program.steps:
        return ""
    zone = run.now.tzinfo
    try:
        points = calc.curve(
            to_come.program,
            since.astimezone(zone),
            until.astimezone(zone),
            methods=run.held,
            record=to_come.record,
            day_begins=run.day_begins,
        )
    except TooMuchToDraw:
        return TOO_MUCH
    later: list[graphs.Pair] = []
    for at, value in points:
        try:
            number = None if value is None else float(value) if values.on_off else float(values.convert(float(value)))
        except (ArithmeticError, ValueError):
            number = None
        later.append([_ms(at), number])
    line["points"] = [*(point for point in line["points"] if point[0] <= _ms(since)), *later]
    return ""


def _tasks_to_come(run: RunNow) -> list[Task]:
    """What's to do from now on, with when, or about when."""
    to_come, found = ahead(run), []
    for one in _to_do_here(run):
        at = one.at or (run.now + timedelta(seconds=one.left) if one.left is not None else None)
        if not one.done and not one.due and at is not None:
            found.append(Task(one.task, one.text, at))
    return found + _tasks_ahead(run, to_come.steps)


__all__ = ["Ahead", "ShownProgram", "StepLine", "Stretch", "Task", "ahead", "drawn", "shown"]
