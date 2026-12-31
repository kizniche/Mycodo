"""A schedule by itself: what it gives at a moment, what's wrong with one, and the moments a drawing needs.

What's laid over a schedule, and its lowest and highest, are counted in reading.py, which asks here.

Nothing here reads a clock or a database. A time comes in with its zone, and the calendar cycles (a day,
a week, a month, a year) go by that zone's wall clock:

- A time of day in an hour the clock skips stands at the moment the clock jumps. One in an hour that
  comes twice stands at the first.
- A line between two points goes by the real time between the two moments they stand at, so it's
  smooth across a clock change.
- A sine or a Bezier curve over a day goes by the wall clock, as in Mycodo 8: an hour of it is left
  out or played twice. Over a week, a month or a year it goes by the part of the cycle's real length.

A cycle of any length counts real time from its start, and a clock change doesn't touch it.

Two times in one zone are compared and subtracted by their wall clock in Python, which is an hour off
across a clock change. So every moment here is in UTC, and the zone is only used to read a wall clock.

The zone has to be one that knows its clock changes: a ZoneInfo. A fixed offset is a zone too, and it's
what ``datetime.now().astimezone()`` gives. With one, every time of day is read with that one offset,
so each point on the other side of a clock change stands an hour off, and nothing here can tell.

What's kept for a schedule is kept under its zone too, by which object that is. ``ZoneInfo("Europe/Berlin")``
is one object however often it's asked for. ``ZoneInfo.from_file()`` makes a new one each time, and
nothing kept is found again under it: whoever makes the system's zone that way makes it once, and
again only when it changes.
"""

import bisect
import calendar
import dataclasses
import datetime
import functools
import math

from mycodo.methods.types import (
    LAST_DAY,
    LONGEST,
    MOST_POINTS,
    Answer,
    Bezier,
    Cycle,
    End,
    Is,
    Method,
    MethodError,
    Other,
    Point,
    Schedule,
    Sine,
    Then,
    TooMuchToDraw,
    Value,
    check_year,
)

UTC = datetime.UTC
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# Not calendar.month_name, which goes by the process's locale
MONTHS = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
# The shortest a cycle of any length can be, in seconds. A shorter one would ask to be run all the time.
SHORTEST_CYCLE = 1.0


def moment(zone: datetime.tzinfo, day: datetime.date, at: datetime.time) -> datetime.datetime:
    """The moment a wall-clock time stands at in a zone, in UTC."""
    local = datetime.datetime.combine(day, at.replace(tzinfo=None, fold=0), tzinfo=zone)
    there = local.astimezone(UTC)
    if there.astimezone(zone).replace(tzinfo=None) == local.replace(tzinfo=None):
        return there
    # The clock skips this time. With the offset from after the jump it's a moment before the jump, with
    # the one from before it's a moment after: the jump is the second between them where the offset changes.
    early = math.floor(local.replace(fold=1).astimezone(UTC).timestamp())
    late = math.ceil(local.astimezone(UTC).timestamp())
    before = _offset(zone, early)
    while late - early > 1:
        middle = (early + late) // 2
        if _offset(zone, middle) == before:
            early = middle
        else:
            late = middle
    return datetime.datetime.fromtimestamp(late, UTC)


def _offset(zone: datetime.tzinfo, seconds: int) -> datetime.timedelta | None:
    return datetime.datetime.fromtimestamp(seconds, UTC).astimezone(zone).utcoffset()


def is_number(value: Value) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


# One turn of a cycle has a number: a day's and a week's is the ordinal of its first date, a month's
# is its year times 12 plus its month, a year's is the year, and a cycle of any length counts from 0
# at its start.


def _turn(schedule: Schedule, at: datetime.datetime, origin: datetime.datetime | None) -> int:
    """The turn of the cycle a moment is in. ``at`` is in the zone whose wall clock counts."""
    if schedule.cycle is Cycle.DAY:
        return at.date().toordinal()
    if schedule.cycle is Cycle.WEEK:
        day = at.date()
        return day.toordinal() - (day.weekday() - schedule.week_begins) % 7
    if schedule.cycle is Cycle.MONTH:
        return at.year * 12 + at.month - 1
    if schedule.cycle is Cycle.YEAR:
        return at.year
    if schedule.cycle is Cycle.EVERY and origin is not None:
        return math.floor((at.astimezone(UTC) - origin).total_seconds() / schedule.length)
    return 0


def _next(schedule: Schedule) -> int:
    """How far it is from one turn's number to the next."""
    return 7 if schedule.cycle is Cycle.WEEK else 1


def _first_day(schedule: Schedule, turn: int) -> datetime.date:
    """The date a turn of a calendar cycle begins on."""
    if schedule.cycle is Cycle.MONTH:
        return datetime.date(turn // 12, turn % 12 + 1, 1)
    if schedule.cycle is Cycle.YEAR:
        return datetime.date(turn, 1, 1)
    return datetime.date.fromordinal(turn)


def _day_of(schedule: Schedule, turn: int, point: Point) -> datetime.date:
    """The date a point stands on in a turn of a calendar cycle."""
    first = _first_day(schedule, turn)
    if schedule.cycle is Cycle.WEEK:
        return first + datetime.timedelta(days=(point.weekday - schedule.week_begins) % 7)
    if schedule.cycle is Cycle.MONTH:
        last = calendar.monthrange(first.year, first.month)[1]
        # A day the month doesn't have is its last day
        return first.replace(day=last if point.day == LAST_DAY else min(point.day, last))
    if schedule.cycle is Cycle.YEAR:
        last = calendar.monthrange(turn, point.month)[1]
        return datetime.date(turn, point.month, min(point.day, last))
    return first


def turn_at(
    schedule: Schedule, at: datetime.datetime, start: datetime.datetime | None = None
) -> tuple[datetime.datetime, datetime.datetime] | None:
    """When the turn of the cycle a moment is in begins and ends, in UTC: what a drawing of it goes over.

    None for one that runs once, and for a cycle of any length that has no start and is given none.
    """
    origin = _origin(schedule, start)
    if schedule.cycle is Cycle.ONCE or (schedule.cycle is Cycle.EVERY and origin is None):
        return None
    turn = _turn(schedule, at, origin)
    if origin is not None:
        length = datetime.timedelta(seconds=schedule.length)
        return origin + turn * length, origin + (turn + 1) * length
    assert at.tzinfo is not None
    begin, end = (_first_day(schedule, each) for each in (turn, turn + _next(schedule)))
    return moment(at.tzinfo, begin, datetime.time(0)), moment(at.tzinfo, end, datetime.time(0))


def in_order(schedule: Schedule) -> list[int]:
    """Its points in the order they stand in the cycle, each by its number, counted from 0. Two at one place
    stay as they're listed: the first is where a jump begins and the second where it goes to."""
    return sorted(range(len(schedule.points)), key=lambda index: _place(schedule, schedule.points[index]))


@functools.lru_cache(maxsize=128)
def _moments(
    schedule: Schedule, turn: int, zone: datetime.tzinfo, origin: datetime.datetime | None
) -> tuple[datetime.datetime, ...]:
    """The moment each point stands at in one turn of the cycle, in UTC.

    Kept: a value needs three turns of every point, and a drawing asks for a value at each of them.
    """
    moments: list[datetime.datetime] = []
    for point in schedule.points:
        if schedule.cycle is Cycle.EVERY:
            assert origin is not None
            at = origin + datetime.timedelta(seconds=turn * schedule.length + point.after)
        elif schedule.cycle is Cycle.ONCE:
            assert point.at is not None
            at = moment(zone, point.at.date(), point.at.time())
        else:
            at = moment(zone, _day_of(schedule, turn, point), point.time)
        # Points stay in the order they're listed. One that would pass its neighbor (the 29th at 20:00
        # before the 30th at 06:00, in February) is put at the neighbor's place.
        if moments and at < moments[-1]:
            at = moments[-1]
        moments.append(at)
    return tuple(moments)


def _origin(schedule: Schedule, start: datetime.datetime | None) -> datetime.datetime | None:
    """Where a cycle of any length counts from, in UTC: its own start, or the start of what reads it."""
    if schedule.cycle is not Cycle.EVERY:
        return None
    found = schedule.start if schedule.start is not None else start
    if found is None:
        return None
    if found.tzinfo is None:
        raise ValueError("A time needs its zone")
    return found.astimezone(UTC)


def kept(schedule: Method, number: float) -> float:
    """A number, kept between a method's lowest and highest."""
    if schedule.lowest is not None:
        number = max(number, schedule.lowest)
    if schedule.highest is not None:
        number = min(number, schedule.highest)
    return number


def fault(schedule: Schedule) -> str:
    """What's wrong with a schedule, or nothing.

    Looked at once, and kept on the schedule itself, not under what it's equal to: see Schedule.
    """
    found = schedule._checked
    if found is None:
        try:
            check(schedule)
            found = ""
        except MethodError as error:
            found = str(error)
        object.__setattr__(schedule, "_checked", found)
    return found


def own(
    schedule: Schedule,
    at: datetime.datetime,
    start: datetime.datetime | None,
    before: bool = False,
    last_goes_on: bool = False,
) -> Answer:
    """What a schedule that's sound gives by itself, before its lowest and highest.

    ``at`` has its zone. ``start`` is when what reads it started, for a cycle of any length that has no
    start of its own. At a moment with two values (a jump) it gives the later one, or with ``before``
    the earlier. With ``last_goes_on`` one that runs once gives its last value after its end, whatever
    it says its end is: what a method it's laid over can ask for.
    """
    origin = _origin(schedule, start)
    if schedule.cycle is Cycle.EVERY and origin is None:
        return Answer(Is.NOT_STARTED, why="What reads it hasn't started")
    if schedule.shape is not None:
        return _shaped(schedule, schedule.shape, at, origin, before)
    if not schedule.points:
        return Answer(Is.NO_VALUE, why="It has no points yet")

    zone = at.tzinfo
    assert zone is not None
    now = at.astimezone(UTC)
    points, count = schedule.points, len(schedule.points)
    if schedule.cycle is Cycle.ONCE:
        moments = _moments(schedule, 0, zone, origin)
    else:
        moments = _around(schedule, _turn(schedule, at, origin), zone, origin)

    # The point it's at is the last one whose moment has come. Of two at one moment that's the later,
    # or with ``before`` neither.
    here = (bisect.bisect_left if before else bisect.bisect_right)(moments, now) - 1

    finishes = moments[-1] if schedule.cycle is Cycle.ONCE else None
    if here < 0:
        # Before a schedule that runs once begins, it gives its first value
        return plain(points[0].value, next_change=moments[0], finishes=finishes)
    if schedule.cycle is Cycle.ONCE and here == count - 1:
        return _ended(schedule, points[here], moments[here], last_goes_on)
    if here == len(moments) - 1:
        # Not reached: the turn after is in the list
        return plain(points[here % count].value)

    point, to = points[here % count], points[(here + 1) % count]
    change = moments[here + 1]
    if point.then is Then.LINE and is_number(point.value) and is_number(to.value):
        assert point.value is not None and to.value is not None
        part = (now - moments[here]).total_seconds() / (change - moments[here]).total_seconds()
        along = float(point.value) + (float(to.value) - float(point.value)) * part
        return Answer(Is.VALUE, along, moving=point.value != to.value, next_change=change, finishes=finishes)
    return plain(point.value, next_change=change, finishes=finishes)


@functools.lru_cache(maxsize=32)
def _around(
    schedule: Schedule, turn: int, zone: datetime.tzinfo, origin: datetime.datetime | None
) -> tuple[datetime.datetime, ...]:
    """Every point's moment in the turn before, a turn, and the turn after, in order.

    The turn before has the point a moment in the turn comes from, the turn after the one it goes to.
    """
    step = _next(schedule)
    return (
        _moments(schedule, turn - step, zone, origin)
        + _moments(schedule, turn, zone, origin)
        + _moments(schedule, turn + step, zone, origin)
    )


def plain(
    value: Value, next_change: datetime.datetime | None = None, finishes: datetime.datetime | None = None
) -> Answer:
    if value is None:
        return Answer(Is.NOTHING, next_change=next_change, finishes=finishes)
    return Answer(
        Is.VALUE, value if isinstance(value, bool) else float(value), next_change=next_change, finishes=finishes
    )


def _ended(schedule: Schedule, last: Point, when: datetime.datetime, last_goes_on: bool) -> Answer:
    """What a schedule that runs once gives from its last point on."""
    if schedule.end is End.LAST or (last_goes_on and schedule.end is End.FINISHED):
        return plain(last.value, finishes=when)
    if schedule.end is End.VALUE and schedule.end_value is not None:
        return plain(schedule.end_value, finishes=when)
    return Answer(Is.FINISHED, finishes=when)


def _begins(
    schedule: Schedule, turn: int, zone: datetime.tzinfo, origin: datetime.datetime | None
) -> datetime.datetime:
    """The moment a turn of a cycle begins, in UTC."""
    if schedule.cycle is Cycle.EVERY:
        assert origin is not None
        return origin + datetime.timedelta(seconds=turn * schedule.length)
    return moment(zone, _first_day(schedule, turn), datetime.time(0))


def _part(schedule: Schedule, at: datetime.datetime, origin: datetime.datetime | None, before: bool = False) -> float:
    """The part of the cycle that has passed at a moment, from 0 to 1.

    Where one turn ends and the next begins it's 0, or with ``before`` 1.
    """
    now = at.astimezone(UTC)
    if schedule.cycle is Cycle.EVERY:
        assert origin is not None
        part = ((now - origin).total_seconds() % schedule.length) / schedule.length
    elif schedule.cycle is Cycle.DAY:
        # By the wall clock, as in Mycodo 8
        part = (at.hour * 3600 + at.minute * 60 + at.second + at.microsecond / 1e6) / 86400
    else:
        zone = at.tzinfo
        assert zone is not None
        turn = _turn(schedule, at, origin)
        begins = _begins(schedule, turn, zone, origin)
        ends = _begins(schedule, turn + _next(schedule), zone, origin)
        part = min(max((now - begins).total_seconds() / (ends - begins).total_seconds(), 0.0), 1.0)
    return 1.0 if before and part == 0 else part


def _shaped(
    schedule: Schedule, shape: Sine | Bezier, at: datetime.datetime, origin: datetime.datetime | None, before: bool
) -> Answer:
    part = _part(schedule, at, origin, before)
    result = sine(shape, part) if isinstance(shape, Sine) else bezier(shape, part, before=before)
    return Answer(Is.VALUE, result, moving=True)


def sine(shape: Sine, part: float) -> float:
    """Mycodo 8's sine wave at a part of the cycle, 0 to 1."""
    angle = part * 360
    return shape.amplitude * math.sin(math.radians(shape.frequency * (angle - shape.shift_angle))) + shape.shift_y


def bezier(shape: Bezier, part: float, *, before: bool = False) -> float:
    """Mycodo 8's Bezier curve at a part of the cycle, 0 to 1.

    The cycle goes from x3 to x0, which is what Mycodo 8 does when x3 is 0, as it is unless it's
    changed. With another x3 Mycodo 8 has no place on the curve for part of the day and gives 0
    there; here the whole cycle has one. The shift moves the curve along the cycle and goes around,
    whatever number it is. Where the curve's end meets its beginning it gives the beginning, or with
    ``before`` the end.
    """
    shifted = (part + shape.shift_angle % 360 / 360) % 1
    return _along(shape, 1.0 if before and shifted == 0 else shifted)


def _along(shape: Bezier, shifted: float) -> float:
    """The curve's y at a part of its own way from x3 to x0, 0 to 1."""
    x = shape.x3 + shifted * (shape.x0 - shape.x3)

    def off(t: float) -> float:
        s = 1 - t
        return s**3 * shape.x0 + 3 * s**2 * t * shape.x1 + 3 * s * t**2 * shape.x2 + t**3 * shape.x3 - x

    # x goes one way only along the curve (check() refuses another), so its place is found by halving
    low, high = 0.0, 1.0
    at_low = off(low)
    if at_low == 0:
        high = low
    elif off(high) == 0:
        low = high
    for _ in range(60):
        if low == high:
            break
        middle = (low + high) / 2
        if (off(middle) > 0) == (at_low > 0):
            low = middle
        else:
            high = middle
    t = (low + high) / 2
    s = 1 - t
    return s**3 * shape.y0 + 3 * s**2 * t * shape.y1 + 3 * s * t**2 * shape.y2 + t**3 * shape.y3


def _where(schedule: Schedule, point: Point) -> str:
    """Where a point stands, in words."""
    clock = point.time.strftime("%H:%M:%S" if point.time.second else "%H:%M")
    if schedule.cycle is Cycle.DAY:
        return clock
    if schedule.cycle is Cycle.WEEK:
        return f"{WEEKDAYS[point.weekday % 7]} {clock}"
    if schedule.cycle is Cycle.MONTH:
        return f"the last day, {clock}" if point.day == LAST_DAY else f"day {point.day}, {clock}"
    if schedule.cycle is Cycle.YEAR:
        return f"{point.day} {MONTHS[point.month]}, {clock}"
    if schedule.cycle is Cycle.EVERY:
        return f"{point.after:g} s"
    return point.at.isoformat(sep=" ", timespec="seconds") if point.at is not None else "no date"


def _place(schedule: Schedule, point: Point) -> tuple[float, ...]:
    """Where a point stands, to tell which of two comes first in a cycle."""
    seconds = point.time.hour * 3600 + point.time.minute * 60 + point.time.second + point.time.microsecond / 1e6
    if schedule.cycle is Cycle.DAY:
        return (seconds,)
    if schedule.cycle is Cycle.WEEK:
        return ((point.weekday - schedule.week_begins) % 7, seconds)
    if schedule.cycle is Cycle.MONTH:
        return (32 if point.day == LAST_DAY else point.day, seconds)
    if schedule.cycle is Cycle.YEAR:
        return (point.month, point.day, seconds)
    if schedule.cycle is Cycle.EVERY:
        return (point.after,)
    assert point.at is not None
    return (point.at.replace(tzinfo=UTC).timestamp(),)


def check_values(method: Method) -> None:
    """Raises MethodError for what any method's values can't be: a schedule's and a program's alike."""
    if method.lowest is not None and method.highest is not None and method.lowest > method.highest:
        raise MethodError("Its lowest value is above its highest")
    for limit in (method.lowest, method.highest):
        if limit is not None and not math.isfinite(limit):
            raise MethodError("Its lowest and highest have to be numbers")
    if method.on_off and (method.lowest is not None or method.highest is not None):
        raise MethodError("On and off have no lowest and highest")
    if method.on_off and (method.kind or method.difference):
        raise MethodError("On and off is no kind of measurement, and has no differences")
    if method.difference and not method.kind:
        raise MethodError("Only values of a kind of measurement can be differences")


def check(schedule: Schedule) -> None:
    """Raises MethodError, in words, for a schedule that can't be used as it is.

    One without points or a shape is no error: it gives no value until it has some.
    """
    check_values(schedule)
    if not 0 <= schedule.week_begins <= 6:
        raise MethodError("A week begins on one of its seven days")
    if schedule.cycle is Cycle.EVERY:
        if not (math.isfinite(schedule.length) and schedule.length >= SHORTEST_CYCLE):
            raise MethodError("A cycle of any length lasts at least a second")
        if schedule.length > LONGEST:
            raise MethodError("A cycle lasts at most 100 years")
        if schedule.start is not None:
            if schedule.start.tzinfo is None:
                raise MethodError("The cycle's start needs its zone")
            check_year(schedule.start, "The cycle's start")
    if schedule.cycle is Cycle.ONCE and schedule.end is End.VALUE:
        check_value(schedule, schedule.end_value, "The value after its end", None)
        if schedule.end_value is None:
            raise MethodError("It says a value goes on after its end, and has none")

    if schedule.shape is not None:
        _check_shape(schedule, schedule.shape)
        return
    if len(schedule.points) > MOST_POINTS:
        raise MethodError(f"It has {len(schedule.points)} points; the most is {MOST_POINTS}")

    for index, point in enumerate(schedule.points):
        row = index + 1
        _check_place(schedule, point, row)
        check_value(schedule, point.value, f"Point {row}", row)
        if index and _place(schedule, point) < _place(schedule, schedule.points[index - 1]):
            raise MethodError(
                f"Point {row} is at {_where(schedule, point)}, before point {row - 1} at "
                f"{_where(schedule, schedule.points[index - 1])}",
                row,
            )
        if point.then is Then.LINE:
            _check_line(schedule, index)


def _check_place(schedule: Schedule, point: Point, row: int) -> None:
    if point.time.tzinfo is not None:
        raise MethodError(f"Point {row}: a time of day has no zone of its own", row)
    if schedule.cycle is Cycle.WEEK and not 0 <= point.weekday <= 6:
        raise MethodError(f"Point {row}: a weekday is one of seven", row)
    if schedule.cycle is Cycle.MONTH and not 0 <= point.day <= 31:
        raise MethodError(f"Point {row}: a month has no day {point.day}", row)
    if schedule.cycle is Cycle.YEAR:
        if not 1 <= point.month <= 12:
            raise MethodError(f"Point {row}: a year has no month {point.month}", row)
        # 29 February is a day, in a year that has it
        if not 1 <= point.day <= calendar.monthrange(2024, point.month)[1]:
            raise MethodError(f"Point {row}: {MONTHS[point.month]} has no day {point.day}", row)
    if schedule.cycle is Cycle.EVERY and not (math.isfinite(point.after) and 0 <= point.after < schedule.length):
        raise MethodError(
            f"Point {row} is {point.after:g} s after the cycle begins, and the cycle lasts {schedule.length:g} s", row
        )
    if schedule.cycle is Cycle.ONCE:
        if point.at is None:
            raise MethodError(f"Point {row} needs a date and time", row)
        if point.at.tzinfo is not None:
            raise MethodError(f"Point {row}: its date and time are by the wall clock, without a zone", row)
        check_year(point.at, f"Point {row}", row)


def check_value(schedule: Method | Other, value: Value, what: str, row: int | None) -> None:
    """Raises for a value that a method of these values can't have. None, "nothing from here", is one it can."""
    if value is None:
        return
    if schedule.on_off:
        if not isinstance(value, bool):
            raise MethodError(f"{what} has to be on or off", row)
        return
    if not is_number(value) or not math.isfinite(value):
        raise MethodError(f"{what} has to be a number", row)
    if schedule.lowest is not None and value < schedule.lowest:
        raise MethodError(f"{what} is {value:g}, below the lowest, {schedule.lowest:g}", row)
    if schedule.highest is not None and value > schedule.highest:
        raise MethodError(f"{what} is {value:g}, above the highest, {schedule.highest:g}", row)


def _check_line(schedule: Schedule, index: int) -> None:
    """A line needs a number at both ends."""
    row = index + 1
    point = schedule.points[index]
    if schedule.on_off:
        raise MethodError(f"Point {row}: on and off can only stay, not go in a line", row)
    if point.value is None:
        raise MethodError(f'Point {row} says "nothing from here", so it can only stay', row)
    last = index == len(schedule.points) - 1
    if last and schedule.cycle is Cycle.ONCE:
        raise MethodError(f"Point {row} is the last, so it can only stay: there's nothing for a line to go to", row)
    to = 0 if last else index + 1
    if schedule.points[to].value is None:
        raise MethodError(
            f'Point {row} goes in a line to point {to + 1}, which says "nothing from here": it can only stay', row
        )


def _check_shape(schedule: Schedule, shape: Sine | Bezier) -> None:
    if schedule.points:
        raise MethodError("It has a shape, so it can't have points too")
    if schedule.cycle is Cycle.ONCE:
        raise MethodError("A shape needs a cycle to go over, and this runs once")
    if schedule.on_off:
        raise MethodError("On and off can't follow a shape")
    numbers = [getattr(shape, name) for name in shape.__slots__]
    if not all(is_number(number) and math.isfinite(number) for number in numbers):
        raise MethodError("A shape's settings have to be numbers")
    if isinstance(shape, Sine):
        return
    if shape.x0 == shape.x3:
        raise MethodError("The curve begins and ends at the same x, so there's no cycle to stretch it over")
    # How x moves along the curve is a quadratic: d0(1-t)^2 + 2 d1 t(1-t) + d2 t^2. It can't change sign
    # between the ends, or the curve turns back on itself and has two values at one time.
    d0, d1, d2 = shape.x1 - shape.x0, shape.x2 - shape.x1, shape.x3 - shape.x2
    a, b = d0 - 2 * d1 + d2, 2 * (d1 - d0)
    speeds = [d0, d2]
    if a != 0 and 0 < -b / (2 * a) < 1:
        turn = -b / (2 * a)
        speeds.append(a * turn**2 + b * turn + d0)
    scale = max(abs(shape.x0 - shape.x3), 1e-300)
    if min(speeds) < -1e-12 * scale and max(speeds) > 1e-12 * scale:
        raise MethodError("The curve turns back on itself, so it would have two values at one time")


@dataclasses.dataclass
class Marks:
    """The moments a drawing of a schedule needs, in UTC."""

    # Where its value can jump or its line turns: drawn with both sides
    moments: set[datetime.datetime] = dataclasses.field(default_factory=set)
    # A jump at a moment that can't be written exactly: drawn from just before and just after
    near: set[datetime.datetime] = dataclasses.field(default_factory=set)
    # It follows a shape, so it needs points spread evenly too
    spread: bool = False


def marks(
    schedule: Schedule,
    begin: datetime.datetime,
    end: datetime.datetime,
    zone: datetime.tzinfo,
    start: datetime.datetime | None,
    *,
    spread: int,
    most: int,
) -> Marks:
    """The moments a drawing of a schedule needs between two moments, which are in UTC.

    For points these are the points' own moments: a line between two is straight. For a shape it's
    where its end meets its beginning, left out when there are more turns than points to draw, where
    it's a blur either way. One that gives nothing to draw (it can't be used, hasn't started, has no
    points) needs none.

    Raises TooMuchToDraw for a stretch with more than ``most`` points in it.
    """
    found = Marks()
    if fault(schedule):
        return found
    origin = _origin(schedule, start)
    if schedule.cycle is Cycle.EVERY and origin is None:
        return found
    if schedule.cycle is Cycle.ONCE:
        turns = range(1)
    else:
        step = _next(schedule)
        first = _turn(schedule, begin.astimezone(zone), origin) - step
        last = _turn(schedule, end.astimezone(zone), origin) + step
        # Not a list: a cycle of a second over a year has 31 million turns, which are only counted
        turns = range(first, last + 1, step)

    if schedule.shape is not None:
        found.spread = True
        # The list of turns has three more than are in the stretch
        if len(turns) <= spread + 3:
            for turn in turns:
                exact, edge = _edge(schedule, turn, zone, origin)
                if begin < edge < end:
                    (found.moments if exact else found.near).add(edge)
        return found

    if len(turns) * len(schedule.points) > most:
        raise TooMuchToDraw("That's too long a stretch to draw point by point")
    found.moments = {each for turn in turns for each in _moments(schedule, turn, zone, origin) if begin < each < end}
    return found


def _edge(
    schedule: Schedule, turn: int, zone: datetime.tzinfo, origin: datetime.datetime | None
) -> tuple[bool, datetime.datetime]:
    """The moment in a turn where a shape's end meets its beginning, and whether it's exactly that."""
    begins = _begins(schedule, turn, zone, origin)
    shift = schedule.shape.shift_angle % 360 / 360 if isinstance(schedule.shape, Bezier) else 0.0
    if shift == 0:
        return True, begins
    # A shifted curve goes around inside the turn, seldom at a moment that can be written exactly
    if schedule.cycle is Cycle.DAY:
        wall = (datetime.datetime.min + datetime.timedelta(seconds=(1 - shift) * 86400)).time()
        return False, moment(zone, _first_day(schedule, turn), wall)
    ends = _begins(schedule, turn + _next(schedule), zone, origin)
    return False, begins + (ends - begins) * (1 - shift)
