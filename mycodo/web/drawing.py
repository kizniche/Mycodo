"""What a method gives over time, drawn as SVG on the server: no library, and no script needed to see it.

The numbers come from ``mycodo.methods``, which asks what runs for each of them, so a drawing can't show
something else than what a Function will go by. A schedule is drawn over a stretch by the clock, with a mark
at now. A program is drawn over one round from its start, with its steps named.

Colors and text sizes are in app.css, by class, so a drawing has the page's theme.
"""

import dataclasses
import functools
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from markupsafe import Markup, escape

from mycodo import methods
from mycodo.expressions import ExpressionError
from mycodo.methods import (
    Counted,
    Cycle,
    Ends,
    Is,
    Method,
    Program,
    Repeat,
    Schedule,
    Sine,
    Stretch,
    TooMuchToDraw,
    Value,
)
from mycodo.text import lasts, tidy

logger = logging.getLogger(__name__)

MINUTE, HOUR, DAY = 60, 3600, 86400
# What can be asked for in place of a schedule's own cycle: its name, what it's called, and its days
SPANS: Mapping[str, tuple[str, int]] = {
    "day": ("Today", 1),
    "week": ("7 days from today", 7),
    "month": ("31 days from today", 31),
    "year": ("A year from today", 366),
}
# The most points that are drawn one by one: a line with more is a solid block, so it's the lowest and highest of
# each stretch then
MOST_DRAWN = 600
MOST_CURVE = 900

# How often each wave of a curve is looked at, and into how many parts a stretch is cut at most
LOOKS = 24
MOST_PARTS = 5000
TOO_MUCH = "It changes too often to draw over this long a stretch."
# The most moments that are looked at for a line in a list
MOST_SMALL = 10_000
_CYCLE_DAYS = {Cycle.DAY: 1, Cycle.WEEK: 7, Cycle.MONTH: 28, Cycle.YEAR: 365}

# The size of a drawing, and where in it the lines are
WIDTH, HEIGHT = 960, 280
LEFT, RIGHT, TOP, BOTTOM = 60, 16, 14, 26
# With the steps' names above the lines
TOP_NAMED = 34
SMALL_WIDTH, SMALL_HEIGHT = 150, 34
# About how wide a letter under the lines is
LETTER = 6.5
# The most letters of the names beside a mark
MOST_NAMED = 40

# Seconds between two marks along the bottom, by the clock or since the beginning
_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200)
_DAYS = (1, 2, 5, 7, 14, 28, 50, 100, 200, 500, 1000)

Convert = Callable[[float], float]


@dataclasses.dataclass(frozen=True)
class Values:
    """How a method's values are shown: in which unit, or as on and off."""

    convert: Convert = float
    symbol: str = ""
    on_off: bool = False
    # Whether a line stays a line in the unit: a user's own conversion can be any calculation
    linear: bool = True

    def text(self, value: Value) -> str:
        if value is None:
            return "nothing"
        if self.on_off or isinstance(value, bool):
            return "on" if value else "off"
        return tidy(self.convert(value)) + (f" {self.symbol}" if self.symbol else "")


@dataclasses.dataclass(frozen=True)
class Drawing:
    """A method as it's drawn, or why it isn't."""

    svg: Markup = Markup("")
    # What it gives now, for a schedule
    now: str = ""
    # What there is to say about what's drawn
    about: str = ""
    problem: str = ""
    # Whether another stretch of a schedule can be asked for: not where it has no place in the calendar
    stretches: bool = True


def draw(
    method: Method,
    held: Mapping[str, Method],
    now: datetime,
    values: Values,
    span: str = "",
    small: bool = False,
    places: Sequence[tuple[float, str]] = (),
) -> Drawing:
    """A method that can be used as it is, drawn.

    :param held: every method it holds, by ID
    :param now: with the zone whose clock it goes by
    :param span: for a schedule, one of SPANS, or its own cycle
    :param small: only its line, for a list
    :param places: for a program, what's somewhere in it: how far through a round in seconds, and its name
    """
    try:
        if isinstance(method, Program):
            return _program(method, held, now, values, small, places)
        assert isinstance(method, Schedule)
        return _schedule(method, held, now, values, span, small)
    except ExpressionError:
        return Drawing(problem=f"Some of what it gives can't be shown in {values.symbol or 'its unit'}.")
    except (ArithmeticError, ValueError):
        # A page with a method on it is where it's put right, so it opens whatever the method is
        logger.exception("The method %s can't be drawn", method.id)
        return Drawing(problem="It can't be drawn.")


def draw_small(method: Method, held: Mapping[str, Method], now: datetime) -> Drawing:
    """A method's line for a list. It's kept for the day: a list draws every method each time it's opened, and a
    program of a few months that follows a schedule takes a while."""
    assert now.tzinfo is not None
    return _small(method, tuple(held[key] for key in sorted(held)), now.date(), now.tzinfo)


@functools.lru_cache(maxsize=256)
def _small(method: Method, held: tuple[Method, ...], day: date, zone: tzinfo) -> Drawing:
    noon = datetime.combine(day, time(12), tzinfo=zone)
    return draw(method, {one.id: one for one in held}, noon, Values(on_off=method.on_off), small=True)


def _schedule(
    method: Schedule, held: Mapping[str, Method], now: datetime, values: Values, span: str, small: bool
) -> Drawing:
    if not method.points and method.shape is None:
        return Drawing(problem="It has no points yet.")
    zone = now.tzinfo
    assert zone is not None
    # One that counts from the start of what reads it is drawn as if that were now
    floats = method.cycle is Cycle.EVERY and method.start is None
    counts = floats or methods.counts_from_start(method, held)
    start = now if floats else None
    if span in SPANS and not floats:
        today = now.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
        begin, end = today.astimezone(UTC), (today + timedelta(days=SPANS[span][1])).astimezone(UTC)
    elif method.cycle is Cycle.ONCE:
        moments = [point.at.replace(tzinfo=zone).astimezone(UTC) for point in method.points if point.at is not None]
        begin, end = min(moments), max(moments)
        # What it gives before its first point and after its last is part of it
        beside = max((end - begin) * 0.04, timedelta(hours=1))
        begin, end = begin - beside, end + beside
    else:
        turn = methods.turn_at(method, now, start)
        assert turn is not None
        begin, end = turn
    if counts and not floats:
        # Something laid over it does, and it goes by the clock itself: as if that were at the beginning
        start = begin
    since = begin if method.cycle is Cycle.EVERY and span not in SPANS else None
    marks = _elapsed(begin, end, since, False) if since is not None else _clock(begin, end, zone)
    current = None
    said = ""
    if not counts:
        answer = methods.value(method, now, methods=held)
        if answer.what is Is.VALUE:
            current, said = answer.value, values.text(answer.value)
        elif answer.what is Is.NO_VALUE:
            said = f"no value: {answer.why}"
        else:
            said = {Is.NOTHING: "nothing", Is.FINISHED: "finished"}.get(answer.what, "not started")
    picture = _Picture(begin, end, values, small, elapsed="time" if since is not None else "", zone=zone)
    drawn = picture.of(method, held, start, None, marks, [], (now, current) if not counts else None)
    about = "It counts from when what follows it is activated." if floats else ""
    if counts and not floats:
        about = (
            "What's laid over it counts from when what follows this is activated. It's drawn as if that were at the "
            "beginning of what's shown."
        )
    return dataclasses.replace(drawn, now=said, about=about, stretches=not floats)


def draw_along(method: Method, held: Mapping[str, Method], run: Program, now: datetime) -> Drawing:
    """A method's line over a round of the run that it's read by: its steps change where the run's time says."""
    if not run.steps:
        return Drawing()
    whole, begin = dataclasses.replace(_whole(run), repeat=Repeat.ONCE), _midnight(now)
    try:
        end = begin + timedelta(seconds=sum(step.length for step in whole.steps))
        if end <= begin:
            return Drawing()
        picture = _Picture(begin, end, Values(on_off=method.on_off), True, elapsed="", zone=UTC)
        read = _whole(method) if isinstance(method, Program) else method
        return picture.of(read, held, begin, methods.begin(begin, now=False), [], [], None, run=whole)
    except (ArithmeticError, ValueError):
        logger.exception("The method %s can't be drawn along %s", method.id, run.id)
        return Drawing()


def _midnight(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=UTC)


def _whole(method: Program) -> Program:
    """Each step that waits for a user is drawn as if they said "next step" at once. And one of days as if it
    were as many times 24 hours, which it is from a midnight in UTC: a day's change needn't be looked for then."""
    return dataclasses.replace(
        method,
        steps=tuple(
            dataclasses.replace(
                step,
                ends=Ends.TIME,
                counted=Counted.TIME,
                length=step.length * (DAY if step.counted is Counted.DAYS else 1),
            )
            for step in methods.as_if_there(method).steps
        ),
    )


def _program(
    method: Program,
    held: Mapping[str, Method],
    now: datetime,
    values: Values,
    small: bool,
    places: Sequence[tuple[float, str]],
) -> Drawing:
    if not method.steps:
        return Drawing(problem="It has no steps yet.")
    whole = _whole(method)
    bounds = [0.0]
    for step in whole.steps:
        bounds.append(bounds[-1] + step.length)
    length = bounds[-1]
    if method.repeat is Repeat.FOR:
        length = min(length, method.lasts)
    if length <= 0:
        return Drawing(problem="Its steps last no time, so there's nothing to draw.")
    begin = _midnight(now)
    try:
        end = begin + timedelta(seconds=length)
    except OverflowError:
        return Drawing(problem="It lasts too long to draw.")
    if method.repeat is Repeat.UNTIL:
        # Where a date ends it depends on when it's started, so the whole round is drawn
        whole = dataclasses.replace(whole, repeat=Repeat.ONCE)
    names = [
        (left, min(right, length), step.name or f"Step {index + 1}")
        for index, (left, right, step) in enumerate(zip(bounds, bounds[1:], method.steps, strict=False))
        if left < length and right > left
    ]
    picture = _Picture(begin, end, values, small, elapsed="days" if length >= 2 * DAY else "time", zone=UTC)
    record = methods.begin(begin, now=False)
    drawn = picture.of(whole, held, begin, record, _elapsed(begin, end, begin, length >= 2 * DAY), names, None, places)
    about = _rounds(method, bounds[-1])
    if any(isinstance(one, Schedule) and (one.cycle is not Cycle.EVERY or one.start) for one in held.values()):
        about += (
            " The schedules in it go by the clock, and it's drawn as if it began at midnight today. When it begins at "
            "another time, its steps change at that time of day, and the schedules don't."
        )
    return dataclasses.replace(drawn, about=about)


def _rounds(method: Program, length: float) -> str:
    waits = sum(step.ends is Ends.USER for step in method.steps)
    near = sum(methods.counts_near(step) for step in method.steps)
    done = sum(any(task.ends for task in step.tasks) for step in method.steps)
    asks = sum(any(task.waits for task in step.tasks) for step in method.steps)
    long = f"at least {lasts(length)}" if waits or near or asks else lasts(length)
    said = f"It lasts {long}." if length or not (waits or near or asks) else "How long it lasts isn't known."
    if method.repeat is Repeat.TIMES and method.times > 1:
        said = f"One round lasts {long}. It runs {method.times} times."
    elif method.repeat is Repeat.FOR:
        said = f"One round lasts {long}. It repeats until it has run for {lasts(method.lasts)}."
    elif method.repeat is Repeat.UNTIL and method.until is not None:
        said = f"One round lasts {long}. It repeats until a date."
    elif method.repeat is Repeat.FOREVER:
        said = f"One round lasts {long}. It repeats until it's stopped."
    if waits:
        said += f" {waits} of its steps {'waits' if waits == 1 else 'wait'} for you, which isn't drawn."
    if asks:
        said += f" {asks} of its steps {'waits' if asks == 1 else 'wait'} until something is done."
    if near:
        them = f"{near} of its steps {'waits' if near == 1 else 'wait'}"
        said += f" {them} for the measurement: it's drawn as if that were there at once."
    if done:
        said += f" {done} of its steps can be over sooner, once something is done."
    return said


# The marks along the bottom, each as a moment and what's under it


def _clock(begin: datetime, end: datetime, zone: tzinfo) -> list[tuple[datetime, str]]:
    """By the wall clock: times of day, days, months or years, whichever a stretch has a handful of."""
    seconds = (end - begin).total_seconds()
    first = begin.astimezone(zone)
    midnight = first.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    found = []
    if seconds <= 2.5 * DAY:
        step = next((one for one in _STEPS if seconds / one <= 9), _STEPS[-1])
        wall, count = midnight.replace(tzinfo=None), 0
        while True:
            at = (wall + timedelta(seconds=count * step)).replace(tzinfo=zone)
            if at.astimezone(UTC) > end:
                break
            found.append((at.astimezone(UTC), at.strftime("%H:%M:%S" if step < 60 else "%H:%M")))
            count += 1
    elif seconds <= 100 * DAY:
        week = seconds <= 10 * DAY
        step = next(one for one in _DAYS if seconds / DAY / one <= 16)
        wall = midnight.replace(tzinfo=None)
        while (at := wall.replace(tzinfo=zone)).astimezone(UTC) < end:
            found.append((at.astimezone(UTC), _WEEKDAYS[at.weekday()] if week else f"{at.day} {_MONTHS[at.month]}"))
            wall += timedelta(days=step)
    else:
        months = next(one for one in (1, 2, 3, 6, 12, 24, 60, 120, 1200, 12000) if seconds / (30 * DAY) / one <= 13)
        year, month = first.year, 1
        while year < 9990 and (at := datetime(year, month, 1, tzinfo=zone)).astimezone(UTC) < end:
            found.append((at.astimezone(UTC), str(year) if months >= 12 else _MONTHS[month]))
            month += months
            year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return [one for one in found if begin <= one[0] <= end]


_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _elapsed(begin: datetime, end: datetime, since: datetime, days: bool) -> list[tuple[datetime, str]]:
    """By the time since a beginning.

    :param days: a program's days, which are counted from 1: the mark after a week is day 8
    """
    seconds = (end - begin).total_seconds()
    step: float = next((one for one in _STEPS if seconds / one <= 9), 0)
    if days or not step:
        step = DAY * next((one for one in _DAYS if seconds / DAY / one <= 14), math.ceil(seconds / DAY / 14))
    found = []
    for count in range(int(seconds // step) + 1):
        after = count * step
        if step >= DAY:
            text = f"day {after / DAY + 1:.0f}" if days else f"{after / DAY:.0f} d"
        elif step >= HOUR:
            text = f"{after / HOUR:.0f} h"
        else:
            text = f"{after / MINUTE:.0f} min" if step >= MINUTE else f"{after:.0f} s"
        if not (days and after >= seconds):
            found.append((since + timedelta(seconds=after), text))
    return found


def _is_flat(lowest: float, highest: float) -> bool:
    """Whether two values are one, but for what's lost in calculating them."""
    return highest - lowest <= 1e-9 * max(abs(lowest), abs(highest))


def _waves(method: Method, held: Mapping[str, Method], seconds: float) -> float:
    """How many waves there are at most in so many seconds, of a method and of what it holds."""
    most = 0.0
    for one in (method, *held.values()):
        if isinstance(one, Schedule) and one.shape is not None:
            length = one.length if one.cycle is Cycle.EVERY else _CYCLE_DAYS.get(one.cycle, 1) * DAY
            waves = abs(one.shape.frequency) if isinstance(one.shape, Sine) else 1.0
            most = max(most, seconds / length * max(1.0, waves))
    return most


def ticks(lowest: float, highest: float) -> list[float]:
    """Round numbers from at or below the lowest to at or above the highest, four to seven of them."""
    if _is_flat(lowest, highest):
        beside = max(abs(lowest) * 0.1, 1.0)
        lowest, highest = lowest - beside, highest + beside
    rough = (highest - lowest) / 4
    size = 10.0 ** math.floor(math.log10(rough))
    step = next(size * one for one in (1, 2, 2.5, 5, 10) if size * one >= rough * 0.999)
    first, last = math.floor(lowest / step + 1e-9), math.ceil(highest / step - 1e-9)
    return [round(number * step, 12) for number in range(first, last + 1)]


class _Picture:
    """One drawing in the making."""

    def __init__(
        self, begin: datetime, end: datetime, values: Values, small: bool, *, elapsed: str, zone: tzinfo
    ) -> None:
        self.begin, self.end, self.values, self.small = begin, end, values, small
        self.elapsed, self.zone = elapsed, zone
        self.seconds = (end - begin).total_seconds()
        self.scale: list[float] = []
        self.left, self.right = (1.0, SMALL_WIDTH - 1.0) if small else (float(LEFT), float(WIDTH - RIGHT))
        self.top, self.bottom = (3.0, SMALL_HEIGHT - 3.0) if small else (float(TOP), float(HEIGHT - BOTTOM))

    def of(
        self,
        method: Method,
        held: Mapping[str, Method],
        start: datetime | None,
        record: Any,
        marks: Sequence[tuple[datetime, str]],
        names: Sequence[tuple[float, float, str]],
        now: tuple[datetime, Value] | None,
        places: Sequence[tuple[float, str]] = (),
        run: Program | None = None,
    ) -> Drawing:
        given: dict[str, Any] = {"methods": held, "record": record, "run": run}
        points: list[tuple[datetime, float | None]] = []
        band: list[Stretch] = []
        # Asked for in the zone whose clock it goes by: that's how the calculation knows which one it is
        begin, end = self.begin.astimezone(self.zone), self.end.astimezone(self.zone)
        fewest, most, wide = (60, 200, 75) if self.small else (240, MOST_DRAWN, 240)
        # Looked at too rarely, a wave is drawn as a slower one that isn't there
        waves = _waves(method, held, self.seconds)
        spread = max(fewest, math.ceil(waves * LOOKS))
        try:
            if spread > (most if self.small else MOST_CURVE):
                raise TooMuchToDraw("It has too many waves to draw each")
            found = methods.curve(method, begin, end, start, spread=spread, most=most, **given)
            points = [(when, self._number(value)) for when, value in self._bent(found)]
        except TooMuchToDraw:
            # Each of the band's stretches is looked at in so many parts, of half a wave or less
            each = max(1, math.ceil(2 * waves / wide))
            try:
                if each * wide > MOST_PARTS:
                    raise TooMuchToDraw("It has too many waves to look at each") from None
                looks = MOST_SMALL if self.small else 2 * MOST_SMALL
                found_band = methods.band(method, begin, end, start, stretches=each * wide, most=looks, **given)
            except TooMuchToDraw:
                return Drawing(problem=TOO_MUCH)
            band = [self._together(found_band[at : at + each]) for at in range(0, len(found_band), each)]
        numbers = [number for _, number in points if number is not None]
        numbers += [edge for one in band for edge in (one.lowest, one.highest) if edge is not None]
        if not numbers:
            if isinstance(method, Program) and method.others:
                return Drawing(problem="No line: the steps that last a set time don't give the program's own value.")
            return Drawing(problem="It gives nothing in this stretch.")
        if self.values.on_off:
            self.scale = [0.0, 1.0]
        elif self.small:
            low, high = min(numbers), max(numbers)
            self.scale = [low - 1, high + 1] if _is_flat(low, high) else [low, high]
        else:
            self.scale = ticks(min(numbers), max(numbers))
        if names and not self.small:
            self.top = float(TOP_NAMED)
        line = _path(points, self._x, self._y) if points else ""
        area = _area(band, self._x, self._y) if band else ""
        shape = f'<path class="area" d="{area}"/>' if band else f'<path class="line" d="{line}"/>'
        if self.small:
            size = f'class="drawing small" viewBox="0 0 {SMALL_WIDTH} {SMALL_HEIGHT}"'
            return Drawing(Markup(f'<svg {size} aria-hidden="true" focusable="false">{shape}</svg>'))
        low_text, high_text = (self._scale_text(edge) for edge in (min(numbers), max(numbers)))
        said = f"from {low_text} to {high_text}" if low_text != high_text else f"always {low_text}"
        parts = [
            f'<svg class="drawing" viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{escape(said)}"'
            f"{self._for_script(points)}>",
            *self._names(names),
            *self._axes(marks),
            shape,
            *(self._now(*now) if now is not None else ()),
            *self._places(places),
            f'<line class="cross" y1="{self.top:g}" y2="{self.bottom:g}" x1="-9" x2="-9"/>',
            "</svg>",
        ]
        return Drawing(Markup("".join(parts)))

    def _together(self, parts: Sequence[Stretch]) -> Stretch:
        """Some stretches next to each other as one, in the unit that's shown."""
        # Both edges of each for both: a unit can go down where the stored one goes up
        numbers = [self._number(edge) for one in parts for edge in (one.lowest, one.highest) if edge is not None]
        there = [number for number in numbers if number is not None]
        return dataclasses.replace(
            parts[0], end=parts[-1].end, lowest=min(there, default=None), highest=max(there, default=None)
        )

    def _bent(self, points: list[tuple[datetime, Value]]) -> list[tuple[datetime, Value]]:
        """The points with more between them where a line isn't one in the unit that's shown."""
        if self.values.linear or self.values.on_off or not points:
            return points
        parts = min(LOOKS, max(1, 3 * MOST_CURVE // len(points)))
        found = points[:1]
        for (since, one), (until, other) in zip(points, points[1:], strict=False):
            if one is not None and other is not None and one != other and until > since:
                for part in range(1, parts):
                    along = float(one) + (float(other) - float(one)) * part / parts
                    found.append((since + (until - since) * part / parts, along))
            found.append((until, other))
        return found

    def _number(self, value: Value) -> float | None:
        if value is None:
            return None
        if self.values.on_off or isinstance(value, bool):
            return float(value)
        return self.values.convert(value)

    def _scale_text(self, number: float) -> str:
        """A number that's in the shown unit already."""
        if self.values.on_off:
            return "on" if number else "off"
        return tidy(number) + (f" {self.values.symbol}" if self.values.symbol else "")

    def _x(self, when: datetime) -> float:
        return self.left + (self.right - self.left) * (when - self.begin).total_seconds() / self.seconds

    def _y(self, number: float) -> float:
        low, high = self.scale[0], self.scale[-1]
        return self.bottom - (self.bottom - self.top) * (number - low) / (high - low)

    def _axes(self, marks: Sequence[tuple[datetime, str]]) -> list[str]:
        parts = []
        for number in self.scale:
            y = self._y(number)
            text = ("On" if number else "Off") if self.values.on_off else tidy(number)
            parts.append(f'<line class="rule" x1="{self.left:g}" x2="{self.right:g}" y1="{y:.1f}" y2="{y:.1f}"/>')
            parts.append(f'<text class="up" x="{self.left - 8:g}" y="{y + 4:.1f}">{escape(text)}</text>')
        taken = 0.0
        for when, text in marks:
            x = self._x(when)
            parts.append(
                f'<line class="tick" x1="{x:.1f}" x2="{x:.1f}" y1="{self.bottom:g}" y2="{self.bottom + 5:g}"/>'
            )
            # The first and the last stay inside the drawing
            side = " first" if x < self.left + 12 else " last" if x > self.right - 20 else ""
            wide = LETTER * len(text)
            left = x - {" first": 0.0, " last": wide}.get(side, wide / 2)
            if left < taken:
                continue  # It would run into the one before it
            taken = left + wide + LETTER
            parts.append(f'<text class="along{side}" x="{x:.1f}" y="{HEIGHT - 6}">{escape(text)}</text>')
        if self.values.symbol and not self.values.on_off:
            parts.append(f'<text class="unit" x="4" y="{self.top - 3:g}">{escape(self.values.symbol)}</text>')
        return parts

    def _names(self, names: Sequence[tuple[float, float, str]]) -> list[str]:
        """The steps, each a field of its own with its name above it, where there's room for one."""
        parts = []
        for index, (from_second, to_second, name) in enumerate(names):
            wide = self.right - self.left
            left, right = (self.left + wide * at / self.seconds for at in (from_second, to_second))
            if index % 2:
                parts.append(
                    f'<rect class="step" x="{left:.1f}" y="{self.top:g}" width="{right - left:.1f}" '
                    f'height="{self.bottom - self.top:g}"/>'
                )
            room = int((right - left - 4) / 7)
            text = name if len(name) <= room else name[: room - 1].rstrip() + "…" if room >= 4 else ""
            if text:
                middle = (left + right) / 2
                parts.append(f'<text class="step-name" x="{middle:.1f}" y="{self.top - 10:g}">{escape(text)}</text>')
        return parts

    def _now(self, when: datetime, value: Value) -> list[str]:
        if not self.begin <= when <= self.end:
            return []
        x = self._x(when)
        parts = [f'<line class="now" x1="{x:.1f}" x2="{x:.1f}" y1="{self.top:g}" y2="{self.bottom:g}"/>']
        number = self._number(value)
        if number is not None:
            parts.append(f'<circle class="now" cx="{x:.1f}" cy="{self._y(number):.1f}" r="4.5"/>')
        return parts

    def _places(self, places: Sequence[tuple[float, str]]) -> list[str]:
        """A line where each of what uses it is, with its name beside it. Those at one place share a line."""
        there: dict[int, list[str]] = {}
        for along, name in places:
            if 0 <= along <= self.seconds:
                there.setdefault(round(self._x(self.begin + timedelta(seconds=along))), []).append(name)
        parts = []
        for index, (x, names) in enumerate(sorted(there.items())):
            text = ", ".join(names)
            text = text if len(text) <= MOST_NAMED else text[: MOST_NAMED - 1].rstrip() + "…"
            # Toward the side with more room, and one under the other where they'd run into each other
            side, by = ("", 6) if x < (self.left + self.right) / 2 else (" ends", -6)
            y = self.top + 14 + 15 * (index % 4)
            parts.append(f'<line class="now" x1="{x}" x2="{x}" y1="{self.top:g}" y2="{self.bottom:g}"/>')
            parts.append(f'<text class="place{side}" x="{x + by}" y="{y:g}">{escape(text)}</text>')
        return parts

    def _for_script(self, points: Sequence[tuple[datetime, float | None]]) -> str:
        """What app.js needs to say the value under the pointer. A band has none: its line isn't one value."""
        if not points:
            return ""
        named = {
            "from": f"{self.begin.timestamp():.3f}",
            "to": f"{self.end.timestamp():.3f}",
            "left": f"{self.left:g}",
            "right": f"{self.right:g}",
            "top": f"{self.top:g}",
            "bottom": f"{self.bottom:g}",
            "low": repr(self.scale[0]),
            "high": repr(self.scale[-1]),
            "symbol": "" if self.values.on_off else self.values.symbol,
            "step": f"{self.scale[1] - self.scale[0]:g}",
            "values": "on-off" if self.values.on_off else "numbers",
            "elapsed": self.elapsed,
            "zone": str(self.zone),
        }
        return " data-drawing" + "".join(f' data-{name}="{escape(value)}"' for name, value in named.items())


def _path(
    points: Sequence[tuple[datetime, float | None]], x: Callable[[datetime], float], y: Callable[[float], float]
) -> str:
    """A line through the points. It's cut where nothing is given."""
    parts, open_ = [], False
    for when, number in points:
        if number is None:
            open_ = False
            continue
        # To a hundredth, for the number that's read from it under the pointer
        parts.append(f"{'L' if open_ else 'M'}{x(when):.1f} {y(number):.2f}")
        open_ = True
    return "".join(parts)


def _area(band: Sequence[Stretch], x: Callable[[datetime], float], y: Callable[[float], float]) -> str:
    """The field between the lowest and the highest of each stretch, cut where nothing is given."""
    parts, run = [], []
    for one in [*band, None]:
        if one is not None and one.lowest is not None and one.highest is not None:
            run.append((x(one.begin), x(one.end), y(one.lowest), y(one.highest)))
            continue
        if run:
            over = [f"{left:.1f} {high:.1f}L{right:.1f} {high:.1f}" for left, right, _, high in run]
            under = [f"{right:.1f} {low:.1f}L{left:.1f} {low:.1f}" for left, right, low, _ in reversed(run)]
            parts.append("M" + "L".join(over + under) + "Z")
        run = []
    return "".join(parts)
