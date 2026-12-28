"""What a method gives at a moment, with the methods laid over it, and the points to draw it by.

A method can have others laid over it. One that's laid over "times" gives a percentage of it; one
that's laid over "plus" gives a difference that's added. The order is always the same: the method's own
value, times each percentage, plus each difference, then kept between its lowest and highest. One that's
laid over is worked out the same way first, with what's laid over it and its own lowest and highest.

A method names the ones laid over it by their IDs, and they come in as a mapping from ID to method. A
method that leads back to itself can't be written as objects that hold each other, and it has to be
stopped here too, for a database that was restored. Which method one is goes by the ID it's found
under in the mapping, and the one that's asked for by its own.

Everything in one reading goes by the one start of what reads it.
"""

import dataclasses
import datetime
import math
from collections.abc import Mapping

from mycodo.methods import schedule as by_itself
from mycodo.methods.types import (
    MOST_DEEP,
    MOST_LAID,
    After,
    Answer,
    How,
    Is,
    Laid,
    MethodError,
    Part,
    Schedule,
    TooMuchToDraw,
    Value,
)

UTC = datetime.UTC
# How far from a jump that can't be written exactly its two sides are asked for
NEAR = datetime.timedelta(microseconds=1)

Methods = Mapping[str, Schedule]


def value(
    method: Schedule,
    at: datetime.datetime,
    start: datetime.datetime | None = None,
    *,
    before: bool = False,
    methods: Methods | None = None,
) -> Answer:
    """What a method gives at a moment.

    ``at`` has its zone, which has to know its clock changes (see schedule.py). ``start`` is when what
    reads it started, for a cycle of any length that has no start of its own. At a moment with two
    values (a jump) it gives the later one, or with ``before`` the earlier. ``methods`` has the methods
    that are laid over it, and over those, by their IDs.

    A method that can't be used gives no value, with what's wrong with it: one from a database that was
    restored doesn't raise in a Function's run.
    """
    if at.tzinfo is None:
        raise ValueError("A time needs its zone")
    return _Reading(at, start, before, methods or {}).of(method.id, method)


class _Reading:
    """One reading: every method in it is asked at the same moment, and once."""

    def __init__(self, at: datetime.datetime, start: datetime.datetime | None, before: bool, methods: Methods) -> None:
        self.at = at
        self.start = start
        self.before = before
        self.methods = methods
        # What a method gave, by its ID and whether its last value was to go on
        self.given: dict[tuple[str, bool], Answer] = {}
        # The methods on the way down to the one that's being worked out
        self.open: list[str] = []

    def of(self, id: str, method: Schedule, last_goes_on: bool = False, laid_over: bool = False) -> Answer:
        """What a method gives. ``laid_over`` says it's asked as one that's laid over another."""
        key = (id, last_goes_on)
        if key not in self.given:
            self.given[key] = self._work_out(id, method, last_goes_on, laid_over)
        return self.given[key]

    def _work_out(self, id: str, method: Schedule, last_goes_on: bool, laid_over: bool) -> Answer:
        def no_value(why: str) -> Answer:
            # What's wrong with one that's laid over another is said with its name, once, where it's found
            return Answer(Is.NO_VALUE, why=f"{_named(method)}: {why}" if laid_over else why)

        wrong = by_itself.fault(method)
        if wrong:
            return no_value(wrong)
        own = by_itself.own(method, self.at, self.start, self.before, last_goes_on)
        if own.what is Is.NO_VALUE:
            return no_value(own.why)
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
            read = [(entry, *self._laid(method, entry, laid_over, last_goes_on)) for entry in method.laid]
        finally:
            self.open.pop()
        return _together(method, own, read, last_goes_on)

    def _laid(
        self, method: Schedule, entry: Laid, laid_over: bool, last_goes_on: bool
    ) -> tuple[Schedule | None, Answer]:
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
        return laid, self.of(entry.method, laid, last_goes_on=goes_on, laid_over=True)


def _together(
    method: Schedule, own: Answer, read: list[tuple[Laid, Schedule | None, Answer]], last_goes_on: bool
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


def _within(method: Schedule, answer: Answer) -> Answer:
    """An answer with its number kept between the method's lowest and highest, which count last."""
    if answer.what is not Is.VALUE or isinstance(answer.value, bool) or answer.value is None:
        return answer
    number = by_itself.kept(method, answer.value)
    if number == answer.value:
        return answer
    return dataclasses.replace(answer, value=number, limit="lowest" if number > answer.value else "highest")


def _named(method: Schedule | None) -> str:
    return f"'{method.name}'" if method is not None and method.name else "A method that's laid over it"


def _too_many(method: Schedule) -> str:
    return f"It has {len(method.laid)} methods laid over it; the most is {MOST_LAID}"


def _too_deep() -> str:
    return f"More than {MOST_DEEP} methods are laid over each other"


def _entry_fault(method: Schedule, entry: Laid, laid: Schedule) -> str:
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


def check_laid(method: Schedule, methods: Methods) -> None:
    """Raises MethodError, in words, for a method whose laid-over methods can't be used as they are.

    ``methods`` has every method there is, by ID: those laid over it and over those, and those it's
    laid over itself, since how deep methods are laid over each other counts from the top one. The
    method that's checked needn't be in it, or can be there as it was before a change. The row of
    the error is the entry's number, counted from 1.
    """
    if not method.laid:
        return
    if method.on_off:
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
        for entry in each.laid:
            if each_id != id:
                over.setdefault(entry.method, set()).add(each_id)
    deep = 0
    level = {id}
    # Level by level, which stops at the most also where two of them lead to each other
    while deep <= MOST_DEEP:
        level = {parent for each_id in level for parent in over.get(each_id, ())}
        if not level:
            break
        deep += 1
    return deep


def _deep(id: str, method: Schedule, methods: Methods, way: list[tuple[str, Schedule]], known: dict[str, int]) -> int:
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
    for entry in method.laid:
        laid = methods.get(entry.method)
        if laid is None:
            raise MethodError(f"A method that's laid over {_named(method)} isn't there any more")
        if any(entry.method == each for each, _ in way):
            through = ", ".join(_named(each) for _, each in way[1:])
            raise MethodError("It leads back to itself" + (f", through {through}" if through else ""))
        deepest = max(deepest, 1 + _deep(entry.method, laid, methods, way, known))
    way.pop()
    known[id] = deepest
    return deepest


def curve(
    method: Schedule,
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
        found = by_itself.marks(each, begin, end, zone, start, spread=spread, most=most)
        moments |= found.moments
        near |= found.near
        evenly = evenly or found.spread
        if len(moments) + len(near) > most:
            raise TooMuchToDraw("That's too long a stretch to draw point by point")
        waiting += [(entry.method, methods[entry.method]) for entry in each.laid if entry.method in methods]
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
