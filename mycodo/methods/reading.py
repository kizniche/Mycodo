"""What a method gives at a moment, with the methods laid over it, and the points to draw it by.

A method can have others laid over it. One that's laid over "times" gives a percentage of it; one
that's laid over "plus" gives a difference that's added. The order is always the same: the method's own
value, times each percentage, plus each difference, then kept between its lowest and highest. One that's
laid over is worked out the same way first, with what's laid over it and its own lowest and highest.

A method names the ones laid over it by their IDs, and they come in as a mapping from ID to method. A
method that leads back to itself can't be written as objects that hold each other, and it has to be
stopped here too, for a database that was restored. Which method one is goes by the ID it's found
under in the mapping, and the one that's asked for by its own.

Everything in one reading goes by the one start of what reads it, but a schedule in a program's step,
which counts from when the step was entered.

A program needs to know where it stands. It's given its own place (``place()`` in program.py makes one
from its record), or the place of a run it's read by. A reading has a place for the one program it's
of. Every other program in it, one laid over another or one read by a run, has other steps, so it
can't be given that place: it goes by the time of the program that has the place, as the lengths of
steps passed and the time in the one it's in.
"""

import dataclasses
import datetime
import math
from collections.abc import Mapping

from mycodo.methods import program as programs
from mycodo.methods import schedule as by_itself
from mycodo.methods.types import (
    MOST_DEEP,
    MOST_LAID,
    After,
    Answer,
    Does,
    End,
    How,
    Is,
    Laid,
    Method,
    MethodError,
    Part,
    Place,
    Program,
    Repeat,
    Schedule,
    Stands,
    Step,
    TooMuchToDraw,
    Value,
)

UTC = datetime.UTC
# How far from a jump that can't be written exactly its two sides are asked for
NEAR = datetime.timedelta(microseconds=1)

Methods = Mapping[str, Method]


def value(
    method: Method,
    at: datetime.datetime,
    start: datetime.datetime | None = None,
    *,
    place: Place | None = None,
    by: Place | None = None,
    before: bool = False,
    methods: Methods | None = None,
) -> Answer:
    """What a method gives at a moment.

    ``at`` has its zone, which has to know its clock changes (see schedule.py). ``start`` is when what
    reads it started, for a cycle of any length that has no start of its own; without one it's when
    the program of the place began. At a moment with two values (a jump) it gives the later one, or
    with ``before`` the earlier. ``methods`` has the methods it holds, laid over it or in a step, and
    those they hold, by their IDs.

    A program is given ``place``, its own place at that moment, or ``by``, the place of the run it's
    read by. Without either it hasn't started.

    A method that can't be used gives no value, with what's wrong with it: one from a database that was
    restored doesn't raise in a Function's run.
    """
    if at.tzinfo is None:
        raise ValueError("A time needs its zone")
    return _Reading(at, start, before, methods or {}, method.id, place, by).of(method.id, method)


class _Reading:
    """One reading: every method in it is asked at the same moment, and once for each way it's asked."""

    def __init__(
        self,
        at: datetime.datetime,
        start: datetime.datetime | None,
        before: bool,
        methods: Methods,
        top: str,
        place: Place | None,
        by: Place | None,
    ) -> None:
        self.at = at
        self.before = before
        self.methods = methods
        # The method the reading is of, its own place if it's a program with one, and the run it's read by
        self.top = top
        self.place = place
        self.by = by
        # What every program without a place of its own goes by: the time of the program that has the
        # place, when that one entered its step, and whether it's asked from before (while it waits at a
        # step's end, its time is the step's end from before it)
        self.time: float | None = None
        self.entered: datetime.datetime | None = None
        self.time_before = before
        # Why the program that has the place can't say where it is, if it can't
        self.lost = ""
        leads = by or place
        if leads is not None:
            if leads.what is Is.NO_VALUE:
                self.lost = leads.why or "it can't be used as it is"
            if leads.what in (Is.VALUE, Is.FINISHED):
                self.time = leads.time
                self.entered = leads.record.entered
                self.time_before = before or leads.waiting
            start = start or leads.record.began
        self.start = start
        # What a method gave, by its ID, whether its last value was to go on, and the start it went by
        self.given: dict[tuple[str, bool, datetime.datetime | None], Answer] = {}
        # The methods on the way down to the one that's being worked out
        self.open: list[str] = []

    def of(self, id: str, method: Method, last_goes_on: bool = False, laid_over: bool = False) -> Answer:
        """What a method gives. ``laid_over`` says it's asked as one that another holds."""
        return self._of(id, method, last_goes_on, laid_over, self.start)

    def _of(
        self, id: str, method: Method, last_goes_on: bool, laid_over: bool, start: datetime.datetime | None
    ) -> Answer:
        key = (id, last_goes_on, start)
        if key not in self.given:
            self.given[key] = self._work_out(id, method, last_goes_on, laid_over, start)
        return self.given[key]

    def _work_out(
        self, id: str, method: Method, last_goes_on: bool, laid_over: bool, start: datetime.datetime | None
    ) -> Answer:
        def no_value(why: str) -> Answer:
            # What's wrong with one that another holds is said with its name, once, where it's found
            return Answer(Is.NO_VALUE, why=f"{_named(method)}: {why}" if laid_over else why)

        wrong = _fault(method)
        if wrong:
            return no_value(wrong)
        if isinstance(method, Schedule):
            own = by_itself.own(method, self.at, start, self.before, last_goes_on)
        else:
            assert isinstance(method, Program)
            own = self._program(id, method, last_goes_on)
        if own.what is Is.NO_VALUE:
            return no_value(own.why) if own.stands is None else own
        if not method.laid:
            return _within(method, own)
        if method.on_off:
            return no_value("On and off can't be scaled or shifted")
        if len(method.laid) > MOST_LAID:
            return no_value(_too_many(method))

        # Every one laid over is asked, also when the method's own value isn't a number just now:
        # something wrong with one shows always, not only at some times of day
        self.open.append(id)
        try:
            read = [(entry, *self._laid(method, entry, laid_over, last_goes_on, start)) for entry in method.laid]
        finally:
            self.open.pop()
        whole = _together(method, own, read, last_goes_on)
        return dataclasses.replace(whole, stands=own.stands) if own.stands is not None else whole

    def _laid(
        self, method: Method, entry: Laid, laid_over: bool, last_goes_on: bool, start: datetime.datetime | None
    ) -> tuple[Method | None, Answer]:
        """The method an entry names, and what it gives.

        A method that's asked for its last value to go on asks the same of everything laid over it,
        whatever their entries say: its end is the end of none of it.
        """
        laid = self.methods.get(entry.method)
        if laid is None:
            over = _named(method) if laid_over else "it"
            return None, Answer(Is.NO_VALUE, why=f"A method that's laid over {over} isn't there any more")
        if entry.method in self.open:
            return laid, Answer(Is.NO_VALUE, why=f"{_named(laid)} leads back to itself")
        if len(self.open) > MOST_DEEP:
            return laid, Answer(Is.NO_VALUE, why=_too_deep())
        wrong = _entry_fault(method, entry, laid)
        if wrong:
            return laid, Answer(Is.NO_VALUE, why=wrong)
        goes_on = last_goes_on or entry.finished is After.LAST
        return laid, self._of(entry.method, laid, goes_on, True, start)

    def _program(self, id: str, program: Program, last_goes_on: bool) -> Answer:
        """What a program gives by itself, before what's laid over it and its lowest and highest."""
        steps = program.steps
        if not steps:
            return Answer(Is.NO_VALUE, why="It has no steps yet")
        ends: datetime.datetime | None = None
        finishes: datetime.datetime | None = None
        frozen = waiting = False
        if id == self.top and self.place is not None:
            # Its own place
            stands = self.place
            if stands.what in (Is.NO_VALUE, Is.NOT_STARTED):
                return Answer(stands.what, why=stands.why)
            index, time, round = stands.index, stands.step_time, stands.record.round
            finished = stands.what is Is.FINISHED
            entered, ends, finishes = stands.record.entered, stands.ends, stands.record.finished
            frozen, waiting = stands.frozen, stands.waiting
            day = stands.day
        else:
            if self.lost:
                return Answer(Is.NO_VALUE, why=f"What it reads by can't say where it is: {self.lost}")
            if self.time is None:
                alone = id == self.top and self.by is None
                return Answer(Is.NOT_STARTED, why="It hasn't started" if alone else "What it reads by hasn't started")
            # By the time of the program that has the place
            spot = programs.where(program, self.time, before=self.time_before)
            index, time, round, finished = spot.index, spot.time, spot.round, spot.finished
            entered = self.entered
            if program.repeat is Repeat.UNTIL:
                assert program.until is not None
                finishes = program.until
                finished = finished or self.at >= program.until
            day = programs.day_in(steps[index], time)
        step = steps[index]
        run_day, run_days = programs.run_day(program, index, day)
        where = Stands(
            step=step.id,
            number=index + 1,
            of=len(steps),
            name=step.name,
            round=round + 1,
            day=day,
            days=programs.whole_days(step),
            run_day=run_day,
            run_days=run_days,
            ends=ends,
            frozen=frozen,
            waiting=waiting,
        )
        if finished:
            if program.end is End.VALUE and program.end_value is not None:
                return dataclasses.replace(by_itself.plain(program.end_value), finishes=finishes, stands=where)
            if not (program.end is End.LAST or last_goes_on):
                return Answer(Is.FINISHED, finishes=finishes, stands=where)
            # Its last value goes on: what the step it ended in gives at its end

        stands_still = finished or frozen or waiting
        length = programs.nominal(step)
        if step.does is Does.FOLLOW:
            answer = self._follows(id, program, step, index, entered)
        elif step.does is Does.LINE and length > 0 and index + 1 < len(steps):
            to = steps[index + 1].value
            assert step.value is not None and to is not None
            along = float(step.value) + (float(to) - float(step.value)) * min(max(time, 0.0), length) / length
            answer = Answer(Is.VALUE, along, moving=step.value != to and not stands_still)
        else:
            answer = by_itself.plain(step.value)
        changes = [each for each in (answer.next_change, ends) if each]
        return dataclasses.replace(
            answer,
            next_change=min(changes) if changes else None,
            finishes=finishes,
            stands=where,
        )

    def _follows(self, id: str, program: Program, step: Step, index: int, entered: datetime.datetime | None) -> Answer:
        """What the schedule of a step gives. A cycle of any length in it counts from when the step was entered."""
        row = index + 1
        held = self.methods.get(step.schedule)
        if held is None:
            return Answer(Is.NO_VALUE, why=f"The schedule of step {row} isn't there any more")
        if not isinstance(held, Schedule):
            return Answer(Is.NO_VALUE, why=f"Step {row} follows a program, which a step can't")
        if step.schedule in self.open or step.schedule == id:
            return Answer(Is.NO_VALUE, why=f"{_named(held)} leads back to itself")
        if len(self.open) + 1 > MOST_DEEP:
            return Answer(Is.NO_VALUE, why=_too_deep())
        wrong = _step_fault(program, held)
        if wrong:
            return Answer(Is.NO_VALUE, why=wrong)
        self.open.append(id)
        try:
            # One that runs once and is over goes on with its last value: a step isn't over with it
            return self._of(step.schedule, held, True, True, entered or self.start)
        finally:
            self.open.pop()


def _fault(method: Method) -> str:
    """What's wrong with a method by itself, or nothing."""
    if isinstance(method, Schedule):
        return by_itself.fault(method)
    if isinstance(method, Program):
        return programs.fault(method)
    return "It's neither a schedule nor a program"


def check(method: Method) -> None:
    """Raises MethodError, in words, for a method that can't be used as it is, a schedule or a program.

    It looks at the method by itself. ``check_laid()`` looks at it with the methods it holds.
    """
    if isinstance(method, Schedule):
        by_itself.check(method)
    elif isinstance(method, Program):
        programs.check(method)
    else:
        raise MethodError("It's neither a schedule nor a program")


def _step_fault(program: Program, held: Schedule) -> str:
    """Why a schedule can't be the one a program's step follows, or nothing."""
    if (held.on_off, held.kind, held.difference) != (program.on_off, program.kind, program.difference):
        return f"{_named(held)} gives other values than the program"
    return ""


def _holds(method: Method) -> list[tuple[str, bool]]:
    """The IDs of the methods one holds: laid over it, and in a step, which the second part says."""
    held = [(entry.method, False) for entry in method.laid]
    if isinstance(method, Program):
        held += [(step.schedule, True) for step in method.steps if step.does is Does.FOLLOW]
    return held


def _together(
    method: Method, own: Answer, read: list[tuple[Laid, Method | None, Answer]], last_goes_on: bool
) -> Answer:
    """A method's own value with what's laid over it."""
    answers = [answer for _, _, answer in read]
    changes = [each for each in (own.next_change, *(answer.next_change for answer in answers)) if each]
    next_change = min(changes) if changes else None

    # What can't be said comes first, then what hasn't started, then what's over
    for kind in (Is.NO_VALUE, Is.NOT_STARTED, Is.FINISHED):
        if own.what is kind:
            return own
        for _, laid, answer in read:
            if answer.what is kind:
                why = answer.why
                if kind is Is.NOT_STARTED:
                    why = f"{_named(laid)} hasn't started"
                elif kind is Is.FINISHED:
                    why = f"{_named(laid)} has finished"
                return Answer(kind, why=why, next_change=next_change, finishes=answer.finishes)
    if own.what is Is.NOTHING:
        return dataclasses.replace(own, next_change=next_change)

    assert own.value is not None
    number = base = float(own.value)
    parts: list[Part] = []
    moving = own.moving
    ends = [own.finishes]
    for how in (How.TIMES, How.PLUS):
        for entry, laid, answer in read:
            if entry.how is not how:
                continue
            assert laid is not None
            if entry.finished is After.FINISHED and not last_goes_on:
                ends.append(answer.finishes)
            if answer.what is Is.NOTHING or answer.value is None:
                # One that gives nothing just now is left out
                parts.append(Part(how, entry.method, laid.name, Is.NOTHING))
                continue
            given = float(answer.value)
            number = number * given / 100 if how is How.TIMES else number + given
            moving = moving or answer.moving
            parts.append(Part(how, entry.method, laid.name, Is.VALUE, given))
    if not math.isfinite(number):
        return Answer(Is.NO_VALUE, why="With what's laid over it, it's no number any more")

    finishes = min((each for each in ends if each), default=None)
    whole = Answer(
        Is.VALUE,
        number,
        moving=moving,
        next_change=next_change,
        finishes=finishes,
        own=base,
        parts=tuple(parts),
    )
    return _within(method, whole)


def _within(method: Method, answer: Answer) -> Answer:
    """An answer with its number kept between the method's lowest and highest, which count last."""
    if answer.what is not Is.VALUE or isinstance(answer.value, bool) or answer.value is None:
        return answer
    number = by_itself.kept(method, answer.value)
    if number == answer.value:
        return answer
    return dataclasses.replace(answer, value=number, limit="lowest" if number > answer.value else "highest")


def _named(method: Method | None) -> str:
    return f"'{method.name}'" if method is not None and method.name else "A method that's laid over it"


def _too_many(method: Method) -> str:
    return f"It has {len(method.laid)} methods laid over it; the most is {MOST_LAID}"


def _too_deep() -> str:
    return f"More than {MOST_DEEP} methods are laid over each other"


def _entry_fault(method: Method, entry: Laid, laid: Method) -> str:
    """Why one method can't be laid over another the way an entry says, or nothing."""
    name = _named(laid)
    if laid.on_off:
        return f"{name} gives on and off, which can't scale or shift"
    if entry.how is How.TIMES:
        if laid.kind or laid.difference:
            return f"{name} has to give a plain number to scale by: a percentage"
    elif not method.kind:
        if laid.kind:
            return f"{name} has to give a plain number to shift a plain number by"
    elif laid.kind != method.kind or not laid.difference:
        return f"{name} has to give differences of the same kind to shift by"
    return ""


def check_laid(method: Method, methods: Methods) -> None:
    """Raises MethodError, in words, for a method that can't be used with the methods it holds.

    A method holds others two ways: laid over it, and, for a program, as the schedule a step follows.
    ``methods`` has every method there is, by ID: those it holds and those they hold, and those that
    hold it, since how deep methods hold each other counts from the top one. The method that's checked
    needn't be in it, or can be there as it was before a change. The row of the error is the entry's
    or the step's number, counted from 1.
    """
    if isinstance(method, Program):
        for index, step in enumerate(method.steps):
            if step.does is not Does.FOLLOW:
                continue
            row = index + 1
            held = methods.get(step.schedule)
            if held is None:
                raise MethodError(f"Step {row}: the schedule isn't there any more", row)
            if not isinstance(held, Schedule):
                raise MethodError(f"Step {row} follows a program, which a step can't", row)
            wrong = _step_fault(method, held)
            if wrong:
                raise MethodError(f"Step {row}: {wrong}", row)
    if not _holds(method):
        return
    if method.laid and method.on_off:
        raise MethodError("On and off can't be scaled or shifted")
    if len(method.laid) > MOST_LAID:
        raise MethodError(_too_many(method))
    for index, entry in enumerate(method.laid):
        row = index + 1
        laid = methods.get(entry.method)
        if laid is None:
            raise MethodError(f"Entry {row}: the method isn't there any more", row)
        if entry.method == method.id:
            raise MethodError(f"Entry {row}: a method can't be laid over itself", row)
        wrong = _entry_fault(method, entry, laid)
        if wrong:
            raise MethodError(f"Entry {row}: {wrong}", row)
    below = _deep(method.id, method, methods, [], {})
    if below + _above(method.id, methods) > MOST_DEEP:
        raise MethodError(f"With the methods it's laid over itself, more than {MOST_DEEP} are laid over each other")


def _above(id: str, methods: Methods) -> int:
    """How many deep a method is laid over others: the longest way up from it, or one more than the most."""
    over: dict[str, set[str]] = {}
    for each_id, each in methods.items():
        for held, _ in _holds(each):
            if each_id != id:
                over.setdefault(held, set()).add(each_id)
    deep = 0
    level = {id}
    # Level by level, which stops at the most also where two of them lead to each other
    while deep <= MOST_DEEP:
        level = {parent for each_id in level for parent in over.get(each_id, ())}
        if not level:
            break
        deep += 1
    return deep


def _deep(id: str, method: Method, methods: Methods, way: list[tuple[str, Method]], known: dict[str, int]) -> int:
    """How many deep methods are laid over one.

    Raises for one that leads back to itself, for one that isn't there, and as soon as it's deeper
    than the most: a chain of thousands from a database that was restored isn't walked to its end.
    """
    if id in known:
        return known[id]
    if len(way) > MOST_DEEP:
        raise MethodError(_too_deep())
    way.append((id, method))
    deepest = 0
    for held, in_step in _holds(method):
        laid = methods.get(held)
        if laid is None:
            what = "The schedule of a step of" if in_step else "A method that's laid over"
            raise MethodError(f"{what} {_named(method)} isn't there any more")
        if any(held == each for each, _ in way):
            through = ", ".join(_named(each) for _, each in way[1:])
            raise MethodError("It leads back to itself" + (f", through {through}" if through else ""))
        deepest = max(deepest, 1 + _deep(held, laid, methods, way, known))
    way.pop()
    known[id] = deepest
    return deepest


def curve(
    method: Method,
    begin: datetime.datetime,
    end: datetime.datetime,
    start: datetime.datetime | None = None,
    *,
    methods: Methods | None = None,
    spread: int = 240,
    most: int = 5000,
) -> list[tuple[datetime.datetime, Value]]:
    """The points to draw a method by between two moments, in order.

    Each is a moment, in UTC, and what it gives there, None where it gives no number. These are the
    moments of its own points and of the points of every method laid over it, with both sides of a
    jump and the edges of a gap; a line between two is straight. Where one of them follows a shape,
    points are spread evenly too, with both sides of where the shape's end meets its beginning. It asks
    ``value()`` for each, so a drawing can't show something else than what runs.

    Raises TooMuchToDraw for a stretch with more than ``most`` points in it.
    """
    if begin.tzinfo is None or end.tzinfo is None:
        raise ValueError("A time needs its zone")
    if end <= begin:
        return []
    zone = begin.tzinfo
    begin, end = begin.astimezone(UTC), end.astimezone(UTC)
    methods = methods or {}

    def at(when: datetime.datetime, before: bool = False) -> Value:
        answer = value(method, when.astimezone(zone), start, before=before, methods=methods)
        return answer.value if answer.what is Is.VALUE else None

    # The method and everything laid over it, each once
    moments: set[datetime.datetime] = set()
    near: set[datetime.datetime] = set()
    evenly = False
    seen: set[str] = set()
    waiting = [(method.id, method)]
    while waiting:
        id, each = waiting.pop()
        if id in seen:
            continue
        seen.add(id)
        if not isinstance(each, Schedule):
            raise NotImplementedError("The drawing of a program comes with the next piece")
        found = by_itself.marks(each, begin, end, zone, start, spread=spread, most=most)
        moments |= found.moments
        near |= found.near
        evenly = evenly or found.spread
        if len(moments) + len(near) > most:
            raise TooMuchToDraw("That's too long a stretch to draw point by point")
        waiting += [(held, methods[held]) for held, _ in _holds(each) if held in methods]
    near -= moments

    drawn: list[tuple[datetime.datetime, int, Value]] = [(begin, 0, at(begin)), (end, 0, at(end, before=True))]
    if evenly:
        step = (end - begin) / spread
        for index in range(1, spread):
            when = begin + step * index
            if when not in moments and when not in near:
                drawn.append((when, 0, at(when)))
    for when in moments:
        earlier, later = at(when, before=True), at(when)
        drawn.append((when, 0, earlier))
        if later != earlier:
            drawn.append((when, 1, later))
    for when in near:
        drawn += [(when, 0, at(when - NEAR)), (when, 1, at(when + NEAR))]
    return [(when, number) for when, _, number in sorted(drawn, key=lambda one: (one[0], one[1]))]
