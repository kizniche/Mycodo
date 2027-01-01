"""The drawing of a Gauge widget: where its arcs, its numbers and its needle are.

It's an arc over 240 degrees, open at the bottom, in a picture 200 wide and 160 high. The page puts these into an SVG,
which needs no script and is as large as the widget has room for.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

WIDTH, HEIGHT = 200, 160
CENTER = (100.0, 100.0)
# Degrees from the top, clockwise: where the lowest and the highest value are
LOWEST, HIGHEST = -120.0, 120.0
# How far a needle goes beyond an end for a value that isn't on the scale
BEYOND = 4.0
# How wide a digit is, as a part of its height
DIGIT = 0.62


@dataclass(frozen=True)
class Range:
    """Values that have a color, in the unit that's shown. None: up to that end of the scale."""

    low: float | None
    high: float | None
    color: str
    name: str = ""

    def has(self, value: float) -> bool:
        return (self.low is None or value >= self.low) and (self.high is None or value <= self.high)


@dataclass(frozen=True)
class Arc:
    path: str
    color: str


@dataclass(frozen=True)
class Tick:
    # From and to where its line goes, and where its number is
    line: tuple[float, float, float, float]
    at: tuple[float, float]
    text: str


@dataclass
class Drawing:
    needle: bool
    track: str
    ranges: list[Arc] = field(default_factory=list)
    # How far an arc is filled, and in which color. None: there's no value
    filled: Arc | None = None
    # Degrees of the needle. None: there's no value
    angle: float | None = None
    ticks: list[Tick] = field(default_factory=list)
    # The line that marks the setpoint, from and to. None: there's none
    mark: tuple[float, float, float, float] | None = None
    # The range the value is in
    within: Range | None = None
    # How large the value and its unit are written
    value_size: float = 0.0
    unit_size: float = 0.0


def point(radius: float, angle: float) -> tuple[float, float]:
    turned = math.radians(angle)
    return round(CENTER[0] + radius * math.sin(turned), 2), round(CENTER[1] - radius * math.cos(turned), 2)


def arc(radius: float, start: float, end: float) -> str:
    """The path of an arc from one angle to another, clockwise."""
    (x1, y1), (x2, y2) = point(radius, start), point(radius, end)
    return f"M{x1} {y1}A{radius} {radius} 0 {int(end - start > 180)} 1 {x2} {y2}"


def steps(low: float, high: float, sizes: Sequence[float] = ()) -> list[float]:
    """Round numbers on a scale, five to nine of them.

    :param sizes: the steps to choose from first, such as those of a clock
    """
    about = (high - low) / 8
    if sizes and sizes[0] <= about <= sizes[-1]:
        step = next(one for one in sizes if one >= about)
        return [float(at * step) for at in range(math.ceil(low / step), math.floor(high / step) + 1)]
    size = 10.0 ** math.floor(math.log10(about))
    step = next((size * one for one in (1, 2, 2.5, 5, 10) if size * one >= about * 0.999), size * 10)
    first = math.ceil(low / step - 1e-9)
    # A sum of steps would gather errors: 0.30000000000000004
    return [float(f"{at * step:.9g}") for at in range(first, math.floor(high / step + 1e-9) + 1)]


def scale(
    low: float | None,
    high: float | None,
    ranges: Sequence[Range],
    usual: tuple[float, float] | None = None,
    value: float | None = None,
) -> tuple[float, float]:
    """Where a scale begins and ends. An end that isn't set is that of the ranges, or else the usual one for what's
    measured, or else a round number that has the value on the scale."""
    known = sorted({end for one in ranges for end in (one.low, one.high) if end is not None})
    if len(known) > 1:
        usual = known[0], known[-1]
    elif usual is None:
        at = value or 0.0
        usual = -_round_up(-at), _round_up(at) if at > 0 else 0.0 if at < 0 else 100.0
    if low is not None and high is not None:
        # In a unit that counts the other way round the two change places
        low, high = min(low, high), max(low, high)
    elif low is not None:
        high = usual[1] if usual[1] > low else low + (_round_up(abs(low)) or 1.0)
    elif high is not None:
        low = usual[0] if usual[0] < high else high - (_round_up(abs(high)) or 1.0)
    else:
        low, high = usual
    return (low, high) if high - low > abs(high) * 1e-9 else (low, low + (abs(low) or 1.0))


def _round_up(value: float) -> float:
    """1, 2 or 5 with as many noughts as it takes to be more than a value. 0 for one that isn't above 0."""
    if value <= 0:
        return 0.0
    size = 10.0 ** math.floor(math.log10(value))
    return float(next(size * one for one in (1, 2, 5, 10, 20) if size * one > value))


def draw(
    needle: bool,
    low: float,
    high: float,
    ranges: Sequence[Range],
    value: float | None,
    text: str,
    symbol: str,
    numbers: bool = True,
    value_size: float = 1.0,
    unit_size: float = 1.0,
    said: Callable[[float], str] = "{:,.6g}".format,
    sizes: Sequence[float] = (),
    setpoint: float | None = None,
) -> Drawing:
    """A gauge from ``low`` to ``high`` at a value.

    :param text: the value as it's written, for how large it can be
    :param numbers: whether the scale has its numbers
    :param said: how a number of the scale is written
    :param sizes: the steps for the scale's numbers, where they aren't tens
    :param setpoint: what the value should be. One that isn't on the scale is marked at its end
    """

    def angle(at: float) -> float:
        return LOWEST + (HIGHEST - LOWEST) * (min(high, max(low, at)) - low) / (high - low)

    found = Drawing(needle, arc(84 if needle else 76, LOWEST, HIGHEST))
    for one in ranges:
        start, end = angle(low if one.low is None else one.low), angle(high if one.high is None else one.high)
        if end - start > 0.01:
            found.ranges.append(Arc(arc(84 if needle else 91, start, end), one.color))
    if value is not None:
        # Of two that overlap, the one that's drawn over the other
        found.within = next((one for one in reversed(ranges) if one.has(value)), None)
        at = angle(value)
        found.angle = round(at - BEYOND if value < low else at + BEYOND if value > high else at, 2)
        if at - LOWEST > 0.01:
            found.filled = Arc(arc(76, LOWEST, at), found.within.color if found.within else "")
    if setpoint is not None:
        found.mark = (*point(74 if needle else 64, angle(setpoint)), *point(97, angle(setpoint)))
    if numbers and needle:
        for step in steps(low, high, sizes):
            turned = angle(step)
            found.ticks.append(Tick((*point(78, turned), *point(72, turned)), point(59, turned), said(step)))
    elif numbers:
        for end, turned in ((low, LOWEST), (high, HIGHEST)):
            x, _ = point(76, turned)
            found.ticks.append(Tick((0, 0, 0, 0), (x, 158.0), said(end)))
    written = max(1, len(text))
    if needle:
        # On one line under the needle's middle, between the ends of the arc
        room = 108 / ((written + (0.7 * len(symbol) + 0.5 if symbol else 0)) * DIGIT)
        found.value_size = round(min(24 * value_size, room), 1)
        found.unit_size = round(min(16 * unit_size, room * 0.8), 1)
    else:
        found.value_size = round(min(40 * value_size, 118 / (written * DIGIT)), 1)
        found.unit_size = round(min(16 * unit_size, 90 / (max(1, len(symbol)) * DIGIT)), 1)
    return found
