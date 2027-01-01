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
steps passed and the time in the one it's in. Where no program has a place (a schedule with a program
laid over it, on a Function that counts from its own start), that time is the time since the start.
"""

import bisect
import dataclasses
import datetime
import math
from collections.abc import Iterable, Mapping

from mycodo.methods import program as programs
from mycodo.methods import schedule as by_itself
from mycodo.methods.types import (
    FROZEN,
    MOST_DEEP,
    MOST_LAID,
    After,
    Answer,
    Counted,
    Cycle,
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
    Record,
    Repeat,
    Schedule,
    Stands,
    Step,
    Stretch,
    ToDo,
    TooMuchToDraw,
    Value,
)

UTC = datetime.UTC
# How far from a jump that can't be written exactly its two sides are asked for
NEAR = datetime.timedelta(microseconds=1)
# Seconds after which a step that counts by what's measured is asked again at the soonest, near its end: it's told
# what's measured, and that can come a little later
TOLD_AFTER = 1.0
STANDS = "It stands since Mycodo was off"
TOO_LONG = "It stands since its step lasted the longest it can"
STOPPED = "It stands since it was stopped"
# The kinds that say how much an output gives, and not what's measured and held
DRIVEN = {"duty_cycle", "brightness", "position_open"}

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
    with ``before`` the earlier; where a program's own step ends that's for its place to say, which
    ``place()`` takes ``before`` for too. ``methods`` has the methods it holds, laid over it or in a
    step, and those they hold, by their IDs.

    A program is given ``place``, its own place at that moment, or ``by``, the place of the run it's
    read by, and not both. Without either it goes by the time since ``start``, and without that it
    hasn't started.

    Only a place stands at a step that waits for "next step". A program that goes by a time (one laid
    over, one read by a run, one that counts from a start) passes its own steps that wait: for those
    the run's waits lead. So a Function's own program is always given its place, never only a start.

    A method that can't be used gives no value, with what's wrong with it: one from a database that was
    restored doesn't raise in a Function's run.
    """
    if at.tzinfo is None or (start is not None and start.tzinfo is None):
        raise ValueError("A time needs its zone")
    if place is not None and by is not None:
        raise ValueError("A reading goes by its own place or by a run's, not by both")
    reading = _Reading(at, start, before, methods or {}, method.id, place, by)
    found = reading.of(method.id, method)
    if reading.others:
        found = dataclasses.replace(found, others=reading.others)
    leads = by or place
    if leads is not None and leads.cut and found.what is not Is.NO_VALUE:
        # A schedule that's read by the run too: what it switches is off until somebody says that it goes on
        why = STOPPED if leads.stopped else TOO_LONG if leads.too_long else STANDS
        others = dict.fromkeys(found.others)
        return Answer(Is.NOTHING, why=why, stands=found.stands, others=others)
    if leads is not None and leads.frozen and leads.attended:
        # What was set while it's frozen is wanted now: somebody is there
        set_since = {one.id for one in programs.set_by_hand(leads.record, at) if one.anyway} if place else set()
        return _frozen(method, found, set_since)
    return found


def _frozen(method: Method, found: Answer, anyway: set[str]) -> Answer:
    """What's given in a frozen step where somebody should be there: a temperature is held, and what's on or driven by
    a percentage is off. A pump that fills a vessel would go on filling it. ``off`` has what the step gives a value
    for otherwise: what's held at a temperature with a power of 75 % isn't to heat with all it has instead."""
    held = {one.id for one in method.others if _held(one.kind)} if isinstance(method, Program) else set()
    held |= anyway
    others = {id: value if id in held else None for id, value in found.others.items()}
    off = tuple(id for id, value in found.others.items() if value is not None and id not in held)
    if found.what is not Is.VALUE or _held(method.kind) or "" in anyway:
        return dataclasses.replace(found, others=others, off=off)
    return Answer(
        Is.NOTHING,
        why=FROZEN,
        next_change=found.next_change,
        finishes=found.finishes,
        stands=found.stands,
        others=others,
        off=off,
    )


def _held(kind: str) -> bool:
    """Whether a value of a kind is one that a measurement is held at. The others drive something."""
    return bool(kind) and kind not in DRIVEN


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
        # place, and when that one entered its step
        self.time: float | None = None
        self.entered: datetime.datetime | None = None
        # Why the program that has the place can't say where it is, if it can't
        self.lost = ""
        leads = by or place
        self.leads = leads
        if leads is not None:
            if leads.what is Is.NO_VALUE:
                self.lost = leads.why or "it can't be used as it is"
            if leads.what in (Is.VALUE, Is.FINISHED):
                self.time = leads.time
                self.entered = leads.record.entered
            start = start or leads.record.began
        elif start is not None and at >= start:
            # No program has a place: by the clock, since the start of what reads
            self.time = (at - start).total_seconds()
        self.start = start
        # What a method gave, by its ID, whether its last value was to go on, and the start it went by
        self.given: dict[tuple[str, bool, datetime.datetime | None], Answer] = {}
        # What the one the reading is of gives beside its own value
        self.others: dict[str, Value] = {}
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
        # When to ask again, where that's sooner than its step's end or that end isn't known
        change: datetime.datetime | None = None
        finishes: datetime.datetime | None = None
        frozen = waiting = near = reached = away = late = False
        to_do: tuple[ToDo, ...] = ()
        counting, longest = True, None
        left: float | None
        if id == self.top and self.place is not None:
            # Its own place
            stands = self.place
            now = self.at.astimezone(UTC)
            steps = programs.as_set(program, stands.record, now).steps
            if stands.what in (Is.NO_VALUE, Is.NOT_STARTED):
                began = stands.record.began if stands.what is Is.NOT_STARTED else None
                return Answer(stands.what, why=stands.why, next_change=began)
            index, time, round = stands.index, stands.step_time, stands.record.round
            finished = stands.what is Is.FINISHED
            left, near = stands.left, programs.counts_near(steps[index])
            change = self._told_again(stands, left)
            counting, reached, away, late = stands.counting, stands.reached, stands.away, stands.late
            entered, ends, finishes = stands.record.entered, stands.ends, stands.record.finished
            frozen, waiting = stands.frozen, stands.waiting
            day, to_do, longest = stands.day, stands.to_do, stands.longest_left
            # Something to do comes sooner than its end, or its longest time does
            own = programs.set_by_hand(stands.record, now)
            back = [datetime.datetime.fromtimestamp(one.until, UTC) for one in own if one.until is not None]
            comes = [one for one in (*(each.at for each in to_do), stands.longest_at, *back) if one is not None]
            change = min([*comes, *([change] if change is not None else [])], default=None)
        else:
            if self.lost:
                return Answer(Is.NO_VALUE, why=f"What it reads by can't say where it is: {self.lost}")
            if self.time is None:
                alone = id == self.top and self.by is None
                return Answer(Is.NOT_STARTED, why="It hasn't started" if alone else "What it reads by hasn't started")
            # By the time of the program that has the place, or by the clock since the start
            leads = self.leads
            if leads is None:
                spot = programs.where(program, self.time, before=self.before)
            else:
                spot = programs.beside(program, leads, before=self.before)
            index, time, round, finished = spot.index, spot.time, spot.round, spot.finished
            now = self.at.astimezone(UTC)
            # How much of that time is left of its step, or of the program if that's less
            left = programs.nominal(steps[index]) - time
            over = programs.limit(program)
            if over is not None:
                left = min(left, over - self.time)
            its_end = now + datetime.timedelta(seconds=left) if left > 0 and not finished else None
            if leads is None:
                entered = now - datetime.timedelta(seconds=time)
                ends = its_end
            else:
                entered = self.entered
                frozen, waiting, counting = leads.frozen, leads.waiting, leads.counting
                # Its own steps end with no change to the run's record, so it says when itself. Up to
                # where the run's time goes by the clock that's known; past it, it's asked again there.
                if its_end is not None and leads.steady_until is not None:
                    if its_end <= leads.steady_until and not leads.day_is_full:
                        ends = its_end
                    else:
                        change = leads.steady_until
                elif leads.at_end and leads.steady_until is not None:
                    # Its step's end, which the run is at and in all the same, for so much longer
                    change = leads.steady_until
                else:
                    change = self._told_again(leads, left)
                if leads.longest_at is not None:
                    change = min(change or leads.longest_at, leads.longest_at)
            if program.repeat is Repeat.UNTIL:
                assert program.until is not None
                finishes = program.until
                finished = finished or self.at >= program.until
                if not finished:
                    change = min(change or finishes, finishes)
            if finished:
                ends = change = None
            left = max(left, 0.0) if steps[index].counted is Counted.TIME else None
            day = programs.day_in(steps[index], time)
        step = steps[index]
        run_day, run_days = programs.run_day(program, index, day)
        other = programs.other_of(program, step.by) if near else None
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
            finished=finished,
            left=None if finished else left,
            near=near,
            line=near and programs.is_line(program, index),
            counting=counting and not finished,
            reached=reached,
            away=away,
            late=late,
            cut=self.leads is not None and self.leads.cut,
            off=self.leads.off if self.leads is not None else None,
            to_do=to_do,
            waits_for=self.leads.waits_for if self.leads is not None else (),
            too_long=self.leads is not None and self.leads.too_long,
            stopped=self.leads is not None and self.leads.stopped,
            own=self.place.own if id == self.top and self.place is not None else (),
            by=other.id if other is not None else "",
            by_name=other.name if other is not None else "",
            to=programs.waited_value(step) if near and not finished else None,
            side=step.side,
            longest_left=longest,
            attended=step.attended and not finished,
        )
        if id == self.top and self.place is not None and not finished:
            told, more_in = programs.soon(program, self.place, self.at)
            where = dataclasses.replace(where, soon=told, soon_in=more_in)
        if id == self.top:
            goes_on = not finished or program.end is End.LAST or last_goes_on
            its = programs.others_of(program, step)
            self.others = its if goes_on else dict.fromkeys(its)
        if finished:
            if program.end is End.VALUE and program.end_value is not None:
                return dataclasses.replace(by_itself.plain(program.end_value), finishes=finishes, stands=where)
            if not (program.end is End.LAST or last_goes_on):
                return Answer(Is.FINISHED, finishes=finishes, stands=where)
            # Its last value goes on: what the step it ended in gives at its end

        stands_still = finished or not counting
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
        changes = [each for each in (answer.next_change, ends, change) if each]
        return dataclasses.replace(
            answer,
            next_change=min(changes) if changes else None,
            finishes=finishes,
            stands=where,
        )

    def _told_again(self, leads: Place, left: float | None) -> datetime.datetime | None:
        """When to ask again of a time that goes on as what's measured lets it: when its step would be over."""
        if not leads.counting or leads.steady_until is not None or left is None:
            return None
        return self.at.astimezone(UTC) + datetime.timedelta(seconds=max(left, TOLD_AFTER))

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


def counts_from_start(method: Method, methods: Methods | None = None) -> bool:
    """Whether what a method gives goes by when what reads it started, and not only by the clock: a program does,
    a cycle of any length without a start of its own does, and so does what one of them is laid over."""
    look: list[Method] = [method]
    seen = {method.id}
    while look:
        each = look.pop()
        if isinstance(each, Program):
            return True
        if isinstance(each, Schedule) and each.cycle is Cycle.EVERY and each.start is None:
            return True
        for entry in each.laid:
            laid = (methods or {}).get(entry.method)
            if laid is not None and entry.method not in seen:
                seen.add(entry.method)
                look.append(laid)
    return False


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


@dataclasses.dataclass(frozen=True, slots=True)
class _Led:
    """A stretch in which the time that programs without a place of their own go by runs with the clock."""

    since: datetime.datetime
    until: datetime.datetime
    # That time, at its beginning
    time: float
    # When the step was entered of the program that has the place, which a cycle in their steps counts from.
    # None where they go by the time since a start: it's when their own step began then.
    entered: datetime.datetime | None = None


class _Looked:
    """A method between two moments: where a drawing has to look, and what the method gives there."""

    def __init__(
        self,
        method: Method,
        begin: datetime.datetime,
        end: datetime.datetime,
        start: datetime.datetime | None,
        methods: Methods,
        record: Record | None,
        day_begins: datetime.time | None,
        spread: int,
        most: int,
        run: Program | None = None,
    ) -> None:
        if begin.tzinfo is None or end.tzinfo is None:
            raise ValueError("A time needs its zone")
        if record is None and (run is not None or isinstance(method, Program)):
            raise ValueError("A program is drawn from the record of its place")
        self.method, self.run = method, run
        self.zone = begin.tzinfo
        self.begin, self.end = begin.astimezone(UTC), end.astimezone(UTC)
        self.start = start
        self.methods = methods
        self.record = record if run is not None or isinstance(method, Program) else None
        self.day_begins = day_begins
        self.spread = spread
        self.most = most
        # Where a value can jump or a line turns: looked at from both sides
        self.moments: set[datetime.datetime] = set()
        # A jump at a moment that can't be written exactly: looked at just before and just after
        self.near: set[datetime.datetime] = set()
        # Something in it follows a shape, or goes by a time that isn't the clock's
        self.evenly = False
        self.led: list[_Led] = []
        if self.record is None and start is not None and start < self.end:
            since = max(start.astimezone(UTC), self.begin)
            self.led = [_Led(since, self.end, (since - start).total_seconds())]
        # The record walked forward, and up to when: moments are asked in order
        self.walked: tuple[datetime.datetime, Record] | None = None
        self.seen: set[tuple[str, datetime.datetime, datetime.datetime, datetime.datetime | None]] = set()
        if self.end > self.begin:
            if run is not None and record is not None:
                # Where the run's own steps change its time can stand still or jump, and the method with it
                self._look_at_steps(run, record, 0)
                self.evenly = True
            self._look(method, self.begin, self.end, start, 0)
            self.near -= self.moments

    def _count(self) -> None:
        if len(self.moments) + len(self.near) > self.most:
            raise TooMuchToDraw("That's too long a stretch to draw point by point")

    def _look(
        self, each: Method, begin: datetime.datetime, end: datetime.datetime, start: datetime.datetime | None, deep: int
    ) -> None:
        """Notes where to look for one method between two moments, and for the methods it holds."""
        key = (each.id, begin, end, start)
        if key in self.seen or deep > MOST_DEEP + 1 or end <= begin:
            return
        self.seen.add(key)
        if isinstance(each, Schedule):
            found = by_itself.marks(each, begin, end, self.zone, start, spread=self.spread, most=self.most)
            self.moments |= found.moments
            self.near |= found.near
            self.evenly = self.evenly or found.spread
        elif each is self.method and self.record is not None and self.run is None:
            assert isinstance(each, Program)
            start = start or self.record.began
            self._look_at_steps(each, self.record, deep)
        else:
            # A program without a place of its own goes by the time of the one that has it, or by the time
            # since the start. Evenly too: where the clock changes, a day of the one that has the place
            # isn't 24 hours, and its time is a little off here.
            assert isinstance(each, Program)
            self.evenly = True
            self._look_at_held_steps(each, begin, end, deep)
        self._count()
        for entry in each.laid:
            if entry.method in self.methods:
                self._look(self.methods[entry.method], begin, end, start, deep + 1)

    def _look_at_steps(self, program: Program, record: Record, deep: int) -> None:
        """Notes where a program's steps begin, and where to look in the steps that follow a schedule."""
        if programs.fault(program) or not program.steps:
            return
        at_end = programs.place(
            program, record, self.end.astimezone(self.zone), self.day_begins, whole_rounds=False, most=self.most + 1
        )
        if at_end.behind or len(at_end.passed) > self.most:
            raise TooMuchToDraw("That's too long a stretch to draw point by point")
        edges = [record.began, at_end.record.finished, *(each.left for each in at_end.passed)]
        if at_end.waiting:
            # Where its step's time was over and it began to wait: a line ends there
            edges.append(at_end.record.counting_since)
        # Where one step ends and the next begins is looked at from both sides, as a point is
        self.moments |= {edge for edge in edges if edge is not None and self.begin < edge < self.end}
        if at_end.what is Is.NOT_STARTED:
            return
        self.led = self._leads(program, at_end)
        # Each step it's in between the two moments, with when it was entered and left
        spans = [(each.number, each.entered, each.left) for each in at_end.passed]
        finished = at_end.record.finished
        if finished is None:
            spans.append((at_end.index, at_end.record.entered, self.end))
        elif not at_end.passed or at_end.passed[-1].left < finished:
            # Its time was up in the middle of a step, which it hasn't passed
            spans.append((at_end.index, at_end.record.entered, finished))
        for number, entered, left in spans:
            step = program.steps[number] if number < len(program.steps) else None
            if step is None or step.does is not Does.FOLLOW or step.schedule not in self.methods:
                continue
            since = max(entered or self.begin, self.begin)
            self._look(self.methods[step.schedule], since, min(left, self.end), entered or self.start, deep + 1)

    def _leads(self, program: Program, at_end: Place) -> list[_Led]:
        """How the time of the program that has the place runs, step by step, up to the end. Each is counted back
        from where the step was left: the time it was in it before that is only known there."""
        found = []

        def add(entered: datetime.datetime | None, left: datetime.datetime, time: float, had: float) -> None:
            since = max(entered or self.begin, self.begin, left - datetime.timedelta(seconds=had))
            if since < left:
                found.append(_Led(since, left, time - (left - since).total_seconds(), entered))

        for each in at_end.passed:
            had = programs.nominal(program.steps[each.number])
            add(each.entered, each.left, programs.time_at(program, each.number, each.round, had), had)
        record = at_end.record
        if not at_end.frozen:
            left = record.finished or (record.counting_since if at_end.waiting else None) or self.end
            add(record.entered, min(left, self.end), at_end.time, at_end.step_time)
        return found

    def _look_at_held_steps(
        self, program: Program, begin: datetime.datetime, end: datetime.datetime, deep: int
    ) -> None:
        """Notes where the steps of a program without a place of its own begin, and where to look in the
        schedules they follow."""
        length = programs.round_length(program)
        if programs.fault(program) or length <= 0:
            return
        over = programs.limit(program)
        marks = [program.until.astimezone(UTC)] if program.repeat is Repeat.UNTIL and program.until else []
        for led in self.led:
            first, last = max(led.since, begin), min(led.until, end)
            if last <= first:
                continue
            at_first = led.time + (first - led.since).total_seconds()
            at_last = at_first + (last - first).total_seconds()

            def when(time: float, first: datetime.datetime = first, at: float = at_first) -> datetime.datetime:
                return first + datetime.timedelta(seconds=time - at)

            if over is not None and over < at_last:
                at_last = over
                marks.append(when(max(over, at_first)))
            if at_last < at_first:
                continue
            rounds = range(int(at_first // length), int(at_last // length) + 1)
            if len(rounds) * len(program.steps) > self.most:
                raise TooMuchToDraw("That's too long a stretch to draw point by point")
            for round in rounds:
                begins = round * length
                for step in program.steps:
                    ends = begins + programs.nominal(step)
                    if at_first < begins < at_last:
                        marks.append(when(begins))
                    follows = step.does is Does.FOLLOW and step.schedule in self.methods
                    if follows and ends > at_first and begins < at_last:
                        since, until = when(max(begins, at_first)), when(min(ends, at_last))
                        self._look(self.methods[step.schedule], since, until, led.entered or when(begins), deep + 1)
                    begins = ends
            # Each time around: a program of many steps with a quick one laid over it has many of these
            if len(self.moments) + len(self.near) + len(marks) > self.most:
                raise TooMuchToDraw("That's too long a stretch to draw point by point")
        self.near |= {each for each in marks if begin < each < end}

    def at(self, when: datetime.datetime, before: bool = False) -> Value:
        """What the method gives at a moment, None where that's no number and nothing."""
        local = when.astimezone(self.zone)
        place = None
        leads = self.run or self.method
        if self.record is not None:
            assert isinstance(leads, Program)
            record = self.record
            if self.walked is not None and self.walked[0] <= when:
                record = self.walked[1]
            place = programs.place(leads, record, local, self.day_begins, before=before)
            self.walked = (when, place.record)
        own, by = (place, None) if self.run is None else (None, place)
        answer = value(self.method, local, self.start, place=own, by=by, before=before, methods=self.methods)
        return answer.value if answer.what is Is.VALUE else None

    def drawn(self, evenly: int, also: Iterable[datetime.datetime] = ()) -> list[tuple[datetime.datetime, int, Value]]:
        """Every moment looked at, in order, with which side of it (0 the earlier) and what's given there.

        ``evenly`` is into how many parts the stretch is cut for moments spread evenly, or 0 for none.
        ``also`` has more moments to look at, between the two.
        """
        if self.end <= self.begin:
            return []
        # A moment, its side, the moment that's asked, and whether from before
        asks = [(self.begin, 0, self.begin, False), (self.end, 0, self.end, True)]
        marked = self.moments | self.near
        if evenly:
            part = (self.end - self.begin) / evenly
            between = (self.begin + part * index for index in range(1, evenly))
            also = {*also, *between}
        asks += [(when, 0, when, False) for when in also if when not in marked and self.begin < when < self.end]
        for when in self.moments:
            asks += [(when, 0, when, True), (when, 1, when, False)]
        for when in self.near:
            asks += [(when, 0, when - NEAR, False), (when, 1, when + NEAR, False)]
        # Asked in the order of time, so a program's place is walked forward once
        asks.sort(key=lambda ask: (ask[2], ask[3] is False))
        given = sorted(((when, side, self.at(asked, before)) for when, side, asked, before in asks), key=_in_order)
        drawn: list[tuple[datetime.datetime, int, Value]] = []
        for when, side, number in given:
            if side and when in self.moments and drawn and drawn[-1][0] == when and _same(drawn[-1][2], number):
                # No jump there: one point
                continue
            drawn.append((when, side, number))
        return drawn


def _in_order(one: tuple[datetime.datetime, int, Value]) -> tuple[datetime.datetime, int]:
    return one[0], one[1]


def _same(one: Value, other: Value) -> bool:
    return one is other or (type(one) is type(other) and one == other)


def curve(
    method: Method,
    begin: datetime.datetime,
    end: datetime.datetime,
    start: datetime.datetime | None = None,
    *,
    methods: Methods | None = None,
    record: Record | None = None,
    day_begins: datetime.time | None = None,
    run: Program | None = None,
    spread: int = 240,
    most: int = 5000,
) -> list[tuple[datetime.datetime, Value]]:
    """The points to draw a method by between two moments, in order.

    Each is a moment, in UTC, and what it gives there, None where it gives no number. These are the
    moments of its own points and of the points of every method it holds, with both sides of a jump
    and the edges of a gap; a line between two is straight. Where one of them follows a shape, points
    are spread evenly too, with both sides of where the shape's end meets its beginning. It asks
    ``value()`` for each, so a drawing can't show something else than what runs.

    A program is drawn from ``record``, the record of its place, with ``day_begins`` as ``place()``
    takes it: as it goes on from there if nobody touches it, so one that's frozen stays where it is.
    For one that isn't running yet, ``begin()`` makes the record of a start. Its points are where its
    steps begin too, and in a step that follows a schedule that schedule's. What's behind the record
    isn't drawn: asked for a moment before it entered its step, it's in that step all the same. A whole
    program is drawn from ``begin()`` at its start.

    A program without a place of its own (one laid over what's drawn) is drawn from where its steps
    begin, by the time it goes by, and by points spread evenly too. So is a method that's read by a
    run: ``run`` is the run's program, and ``record`` and ``day_begins`` are the run's.

    Raises TooMuchToDraw for a stretch with more than ``most`` points in it: ``band()`` is for those.
    """
    looked = _Looked(method, begin, end, start, methods or {}, record, day_begins, spread, most, run)
    return [(when, number) for when, _, number in looked.drawn(spread if looked.evenly else 0)]


def band(
    method: Method,
    begin: datetime.datetime,
    end: datetime.datetime,
    start: datetime.datetime | None = None,
    *,
    methods: Methods | None = None,
    record: Record | None = None,
    day_begins: datetime.time | None = None,
    run: Program | None = None,
    stretches: int = 240,
    most: int = 20000,
) -> list[Stretch]:
    """The lowest and highest a method gives in each of so many equal stretches between two moments.

    For what has more points than a drawing can show one by one: a day and night over the 91 days of a
    grow is a band between the two. It looks where ``curve()`` looks, and at each stretch's edges, so
    for points and steps the lowest and highest are exact; a shape is looked at a few times in each
    stretch. On and off count as 1 and 0. The other arguments are ``curve()``'s.

    Raises TooMuchToDraw for more than ``most`` points in all.
    """
    if stretches < 1:
        raise ValueError("A band has at least one stretch")
    looked = _Looked(method, begin, end, start, methods or {}, record, day_begins, stretches, most, run)
    if looked.end <= looked.begin:
        return []
    width = (looked.end - looked.begin) / stretches
    edges = [looked.begin + width * index for index in range(stretches)] + [looked.end]
    also = set(edges)
    if looked.evenly:
        also |= {edge + width * part / 4 for edge in edges[:-1] for part in (1, 2, 3)}
    drawn = looked.drawn(0, also)
    two_sided = {when for when, side, _ in drawn if side}
    lowest: list[float | None] = [None] * stretches
    highest: list[float | None] = [None] * stretches
    for when, side, given in drawn:
        index = min(bisect.bisect_right(edges, when) - 1, stretches - 1)
        into = [index]
        if index and when == edges[index] and not side:
            # Where two stretches meet: what's given up to there is the earlier one's, and the later
            # one's too where nothing jumps
            into = [index - 1] if when in two_sided else [index - 1, index]
        if given is None:
            continue
        number = float(given)
        for each in into:
            low, high = lowest[each], highest[each]
            lowest[each] = number if low is None else min(low, number)
            highest[each] = number if high is None else max(high, number)
    return [Stretch(edges[index], edges[index + 1], lowest[index], highest[index]) for index in range(stretches)]
