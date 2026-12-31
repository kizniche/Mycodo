"""The small drawing of a Control widget: what was measured in the last while, with the setpoint as it was then."""

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from mycodo.measurements import MeasurementStore
from mycodo.units import Units
from mycodo.units.automatic import round_number
from mycodo.web import graphs
from mycodo.web.graphs import Measured, Pair

# What it's drawn on, stretched to the room there is
WIDE, HIGH = 1000.0, 100.0
# As wide as this in a browser, which says how many values are asked for
PIXELS = 240
# A part of the height that stays free above the highest and below the lowest
FREE = 0.08
# The drawings that are kept, and for how long in seconds: until there'd be another value, at least and at most
KEPT, KEPT_LEAST, KEPT_MOST = 200, 5.0, 60.0


@dataclass(frozen=True)
class Known:
    """What was read for a drawing, in the unit it's shown in. Times are in milliseconds, as a graph has them."""

    until: float
    measured: Sequence[Pair]
    setpoint: Sequence[Pair]
    symbol: str
    # Above and below the setpoint
    below: float = 0.0
    above: float = 0.0


@dataclass(frozen=True)
class Trend:
    """The paths to draw, each "" where there's nothing of it."""

    measured: str = ""
    setpoint: str = ""
    near: str = ""
    # The lowest and the highest that was measured, as text
    low: str = ""
    high: str = ""
    symbol: str = ""


async def read(
    store: MeasurementStore,
    units: Units,
    one: Measured,
    setpoint: Measured | None,
    distance: tuple[float, float],
    span: int,
    now: datetime,
) -> Known:
    """What was measured in the last ``span`` seconds, and the setpoint. Raises StoreError.

    :param distance: how far below and above the setpoint is close enough, as it's stored
    """
    unit, symbol, convert = graphs.shown_in(units, one.measurement)
    known = {one.measurement.id: one}
    lines = [{"id": "measured", "measurement": {"measurement": one.measurement.id}, "drawn": "line"}]
    if setpoint is not None:
        own = replace(setpoint.measurement, display_unit=unit)
        if graphs.shown_in(units, own)[0] == unit:
            known[own.id] = Measured(setpoint.device, own)
            lines.append({"id": "setpoint", "measurement": {"measurement": own.id}, "drawn": "line"})
    options = {"lines": lines, "band": False, "gaps": True}
    drawn = await graphs.graph(store, units, known, options, now - timedelta(seconds=span), now, PIXELS, now)
    points = {line["id"]: line["points"] for line in drawn["lines"]}
    # A distance in another unit: 1 °C is 1.8 °F
    zero = convert(0.0) or 0.0
    below, above = (abs((convert(each) or 0.0) - zero) for each in distance)
    return Known(now.timestamp() * 1000, points.get("measured", ()), points.get("setpoint", ()), symbol, below, above)


def draw(known: Known, span: int, now: datetime, newest: tuple[datetime, float] | None = None) -> Trend:
    """The paths of what was read.

    :param newest: what's measured now, which the store has a little later
    """
    end = now.timestamp() * 1000
    start = end - span * 1000
    measured = [pair for pair in known.measured if pair[0] >= start]
    if newest is not None:
        at = newest[0].timestamp() * 1000
        if max(start, measured[-1][0] if measured else start) < at <= end:
            measured.append([at, newest[1]])
    setpoint = [pair for pair in known.setpoint if pair[0] >= start]
    values = [value for _, value in measured if value is not None]
    if not values:
        return Trend(symbol=known.symbol)
    set_to = [value for _, value in setpoint if value is not None]
    ends = [*values, *(value - known.below for value in set_to), *(value + known.above for value in set_to)]
    low, high = min(ends), max(ends)
    # What only trembles isn't drawn as mountains
    least = max(2 * (known.below + known.above), 0.02 * max(abs(low), abs(high)), 1e-9)
    if high - low < least:
        middle = (low + high) / 2
        low, high = middle - least / 2, middle + least / 2
    low, high = low - FREE * (high - low), high + FREE * (high - low)

    def x(at: float) -> float:
        return round((at - start) / (end - start) * WIDE, 1)

    def y(value: float) -> float:
        return round(float((high - value) / (high - low) * HIGH), 1)

    if setpoint and setpoint[-1][1] is not None and 0 < end - setpoint[-1][0] <= max(60_000, 0.1 * (end - start)):
        # Up to now: it's recorded with what's measured
        setpoint.append([end, setpoint[-1][1]])
    near = ""
    if known.below or known.above:
        for part in _parts(setpoint):
            over = [f"{x(at)} {y(value + known.above)}" for at, value in part]
            under = [f"{x(at)} {y(value - known.below)}" for at, value in reversed(part)]
            near += f"M{'L'.join([*over, *under])}Z"
    return Trend(
        _line(measured, x, y), _line(setpoint, x, y), near, _text(min(values)), _text(max(values)), known.symbol
    )


def _parts(points: Sequence[Pair]) -> list[list[tuple[float, float]]]:
    """The points between two gaps."""
    found: list[list[tuple[float, float]]] = [[]]
    for at, value in points:
        if value is None:
            found.append([])
        else:
            found[-1].append((at, value))
    return [part for part in found if part]


def _line(points: Sequence[Pair], x: Callable[[float], float], y: Callable[[float], float]) -> str:
    # One point alone is a dot: a line of no length with round ends
    return "".join(
        f"M{'L'.join(f'{x(at)} {y(value)}' for at, value in (part if len(part) > 1 else part * 2))}"
        for part in _parts(points)
    )


def _text(value: float) -> str:
    return round_number(round(value, 1) if 10 <= abs(value) < 1000 else value)


class Trends:
    """What was read last for each widget: a measurement every second doesn't read half an hour of values as often.
    Who asks while it's being read waits for the same answer."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._found: OrderedDict[tuple[object, ...], tuple[float, Known]] = OrderedDict()
        self._reading: dict[tuple[object, ...], asyncio.Task[Known]] = {}

    def last(self, key: tuple[object, ...]) -> Known | None:
        """What was read last, however long ago."""
        return self._found[key][1] if key in self._found else None

    async def of(self, key: tuple[object, ...], span: int, how: Callable[[], Awaitable[Known]]) -> Known:
        """:param key: the widget, and all that its drawing goes by
        :param how: reads it"""
        began = self._clock()
        if key in self._found and self._found[key][0] > began:
            return self._found[key][1]

        async def read_it() -> Known:
            try:
                found = await how()
            finally:
                del self._reading[key]
            self._found[key] = began + min(KEPT_MOST, max(KEPT_LEAST, 2 * span / PIXELS)), found
            self._found.move_to_end(key)
            while len(self._found) > KEPT:
                self._found.popitem(last=False)
            return found

        if key not in self._reading:
            self._reading[key] = asyncio.create_task(read_it(), name="small-drawing")
            # Whoever asked can be gone by then, and an error with nobody to hear it isn't one
            self._reading[key].add_done_callback(lambda task: task.cancelled() or task.exception())
        return await asyncio.shield(self._reading[key])
