"""What a graph draws: the values of its measurements over a stretch of time, no more of them than it has room for.

A stretch with few values is given as they were stored. One with more is cut into windows of equal length, about
two pixels each, and a window's values become their average, with the lowest and highest beside it: so a short peak
still shows in a graph of a year. Everything is given in the unit the measurement is shown in.
"""

import asyncio
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from mycodo.measurements import Function, MeasurementStore, Point
from mycodo.measurements.steps import held, read_values
from mycodo.services import DeviceInfo, MeasurementInfo
from mycodo.units import UnitError, Units
from mycodo.units.automatic import automatic
from mycodo.widgets import COLORS, SPAN_MOST

# The most values of a line that's asked for value by value
EVERY_VALUE_MOST = 20_000
# The most changes of a value that holds until the next that are read one by one. With more, what it was at this many
# moments stands for them.
CHANGES_MOST = 30_000
# Seconds in which something is often switched on and off again
CYCLES = (60, 120, 300, 600, 900, 1200, 1800, 3600)
# How many windows a line is cut into: for a small graph, and at most
WINDOWS = (100, 1500)
# How long a window is: something a clock shows, so that the windows stay what they are as time goes on
LENGTHS = (
    1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800,
)  # fmt: skip
# InfluxDB is asked for so many lines at once
AT_ONCE = 4
# Periods without a value after which a line is broken: three measurements were missed
MISSED = 3.5
# Values before and after a gap that say how often there usually is one
AROUND = 5

Pair = list[Any]


class NotATime(Exception):
    """A graph was asked for a time it can't show."""


NOT_A_TIME = "A graph can't show that time: it needs a beginning and an end, ten years apart at most"


@dataclass(frozen=True)
class Measured:
    """A measurement and the device it's of."""

    device: DeviceInfo
    measurement: MeasurementInfo


def measured_by_id(devices: Sequence[DeviceInfo]) -> dict[str, Measured]:
    return {one.id: Measured(device, one) for device in devices for one in device.measurements}


def named(units: Units, one: Measured) -> str:
    """What a measurement is called where several devices' are: by its device, and what it measures."""
    return f"{one.device.name}: {measures(units, one.device, one.measurement)}"


def measures(units: Units, device: DeviceInfo, one: MeasurementInfo) -> str:
    """What a measurement is called on its device: its own name, or what it measures. With its channel where the
    device has several of a kind: an Output with eight relays has eight that say whether one is on."""
    if one.name:
        return one.name
    kind = kind_name(units, one.kind)
    if one.channel is None or sum(each.kind == one.kind and not each.name for each in device.measurements) < 2:
        return kind
    channel = next((each for each in device.channels if each.number == one.channel), None)
    label = (channel.name if channel else "") or f"channel {one.channel}"
    return label if is_on_off(one) and channel and channel.name else f"{kind}, {label}"


def kind_name(units: Units, kind: str) -> str:
    try:
        return units.kind(kind).name
    except UnitError:
        return kind


def shown_in(units: Units, one: MeasurementInfo) -> tuple[str, str, Callable[[float], float | None]]:
    """The unit a measurement is shown in, its symbol, and what makes a stored value one in it."""
    unit = one.display_unit or one.storage_unit
    try:
        conversion = units.conversion(one.storage_unit, unit)
    except UnitError:
        unit, conversion = one.storage_unit, None
    try:
        symbol = units.unit(unit).symbol
    except UnitError:
        symbol = unit

    def convert(value: float) -> float | None:
        try:
            found = conversion(value) if conversion is not None else value
        except (ArithmeticError, ValueError):
            return None
        return float(f"{found:.9g}") if math.isfinite(found) else None

    return unit, symbol, convert


def by_size(one: MeasurementInfo) -> str:
    """The unit a measurement is stored in, where the one a value is written in goes by how large it is, or ""."""
    return automatic(one.storage_unit, one.display_unit)


def is_on_off(one: MeasurementInfo) -> bool:
    return one.storage_unit == "bool"


def window(seconds: float, width: int) -> int:
    """How many seconds one value of a line stands for, for a graph this many pixels wide."""
    least, most = WINDOWS
    count = min(most, max(least, width // 2))
    return next((one for one in LENGTHS if seconds / one <= count), math.ceil(seconds / count / 604800) * 604800)


async def graph(
    store: MeasurementStore,
    units: Units,
    known: Mapping[str, Measured],
    options: Mapping[str, Any],
    start: datetime,
    end: datetime,
    width: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The lines, axes and marked values of a graph from ``start`` up to ``end``. Raises NotATime
    and StoreError.

    Times are in milliseconds since 1970, as a browser counts them.
    """
    if not 0 < (end - start).total_seconds() <= SPAN_MOST * 1.01:
        raise NotATime
    now = now or datetime.now(UTC)
    every = window((end - start).total_seconds(), width)
    turn = asyncio.Semaphore(AT_ONCE)
    axes: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    asked, missing = [], 0
    colors = _colors([item for item in options.get("lines") or [] if _measurement(item) in known])

    for item in options.get("lines") or []:
        one = known.get(_measurement(item))
        if one is None:
            missing += 1
            continue
        unit, symbol, convert = shown_in(units, one.measurement)
        drawn = item.get("drawn") or "auto"
        if drawn == "auto":
            drawn = "strip" if is_on_off(one.measurement) else "steps" if one.measurement.on_change else "line"
        color, dashed = colors[len(lines)]
        kind = kind_name(units, one.measurement.kind)
        line: dict[str, Any] = {
            "id": str(item.get("id") or one.measurement.id),
            "name": item.get("name") or named(units, one),
            "symbol": symbol,
            "by_size": by_size(one.measurement),
            "on_off": is_on_off(one.measurement),
            "drawn": drawn,
            "color": color,
            "dashed": dashed,
            "axis": None if drawn == "strip" else _axis(axes, item, kind, unit, symbol, convert),
            "device": one.device.id,
            "measurement": one.measurement.id,
        }
        if line["axis"] is not None:
            axes[line["axis"]].setdefault("by_size", line["by_size"])
        lines.append(line)
        asked.append(_line(turn, store, one, item | {"drawn": drawn}, options, convert, start, end, every, width, now))
    for line, values in zip(lines, await asyncio.gather(*asked), strict=True):
        line |= values
        if line["drawn"] == "strip":
            highest = max((value for _, value in line["points"] if value is not None), default=0)
            line["full"] = 1 if line["on_off"] else 100 if line["symbol"] == "%" else highest or 1
    return {
        "from": _ms(start),
        "to": _ms(end),
        "every": every,
        "axes": axes,
        "lines": lines,
        "marks": _marks(units, known, options, axes, lines),
        "missing": missing,
    }


def _measurement(item: Mapping[str, Any]) -> str:
    chosen = item.get("measurement")
    return str(chosen.get("measurement") or "") if isinstance(chosen, Mapping) else ""


def _colors(items: Sequence[Mapping[str, Any]]) -> list[tuple[str, bool]]:
    """Each line's color, and whether it's dashed. One that has none gets the next that no line was given. With more
    lines than there are colors these come again, and the lines are dashed then, to tell them apart."""
    given = [item.get("own_color") if item.get("color") == "own" else item.get("color") for item in items]
    left = [color for color in COLORS if color not in given]
    order = [(color, False) for color in left] + [(color, True) for color in COLORS]
    found, at = [], 0
    for color in given:
        if color and color != "auto":
            found.append((str(color), False))
            continue
        found.append(order[at] if at < len(order) else (COLORS[at % len(COLORS)], True))
        at += 1
    return found


def _axis(
    axes: list[dict[str, Any]],
    item: Mapping[str, Any],
    kind: str,
    unit: str,
    symbol: str,
    convert: Callable[[float], float | None],
) -> int:
    """The number of the axis a line goes by: the one of its unit, or its own.

    :param kind: the name of what's measured, for the axis' title
    """
    own = bool(item.get("own_axis"))
    at = next((place for place, axis in enumerate(axes) if axis["unit"] == unit and not axis["own"] and not own), None)
    if at is None:
        axes.append({"unit": unit, "symbol": symbol, "own": own, "min": None, "max": None, "of": []})
        at = len(axes) - 1
    if kind not in axes[at]["of"]:
        axes[at]["of"].append(kind)
    ends = [convert(float(item[end])) if item.get(end) is not None else None for end in ("axis_min", "axis_max")]
    if None not in ends:
        # In a unit that counts the other way round the two change places
        ends.sort(key=lambda value: value or 0.0)
    for end, value, chosen in (("min", ends[0], min), ("max", ends[1], max)):
        if value is not None:
            axes[at][end] = value if axes[at][end] is None else chosen(axes[at][end], value)
    return at


def _marks(
    units: Units,
    known: Mapping[str, Measured],
    options: Mapping[str, Any],
    axes: Sequence[Mapping[str, Any]],
    lines: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """The marked values, each on the axis its measurement is drawn by. One of a measurement that isn't drawn goes by
    the axis of its unit, and isn't drawn without one."""
    found = []
    for item in options.get("marks") or []:
        one = known.get(_measurement(item))
        if one is None:
            continue
        unit, symbol, convert = shown_in(units, one.measurement)
        axis = next(
            (line["axis"] for line in lines if line["measurement"] == one.measurement.id and line["axis"] is not None),
            next((place for place, axis in enumerate(axes) if axis["unit"] == unit), None),
        )
        ends = [convert(float(item[end])) for end in ("from_value", "to_value") if item.get(end) is not None]
        values = sorted(value for value in ends if value is not None)
        if axis is None or not values:
            continue
        color = item.get("own_color") if item.get("color") == "own" else item.get("color")
        found.append(
            {
                "axis": axis,
                "from": values[0],
                "to": values[-1],
                "name": item.get("name") or "",
                "symbol": symbol,
                "color": "gray" if color in (None, "auto") else color,
            }
        )
    return found


async def _line(
    turn: asyncio.Semaphore,
    store: MeasurementStore,
    one: Measured,
    item: Mapping[str, Any],
    options: Mapping[str, Any],
    convert: Callable[[float], float | None],
    start: datetime,
    end: datetime,
    every: int,
    width: int,
    now: datetime,
) -> dict[str, Any]:
    """The points of one line, and its band where a point of it stands for several values.

    :param item: what's set for the line, with how it's drawn in place of "auto"
    """
    measurement, period = one.measurement, one.device.period
    seconds = (end - start).total_seconds()
    most = EVERY_VALUE_MOST if item.get("every_value") else 3 * min(WINDOWS[1], max(WINDOWS[0], width // 2))
    async with turn:
        points = None
        # A device that measures so often that there are more isn't asked for them all first
        if measurement.on_change or period is None or seconds / period <= 2 * most:
            points = await read_values(
                store, measurement.id, start, end, on_change=measurement.on_change, limit=most + 1
            )
        if points is not None and len(points) <= most:
            if measurement.on_change:
                if item["drawn"] in ("columns", "points"):
                    return {"points": _changes(points, convert, start), "band": None}
                return {"points": _held(points, convert, start, min(end, max(now, start))), "band": None}
            pairs = [[_ms(point.time), convert(point.value)] for point in points]
            return {"points": _broken(pairs, period, 0) if options.get("gaps", True) else pairs, "band": None}
        span = timedelta(seconds=every)
        wanted = [Function.MEAN, *((Function.MIN, Function.MAX) if options.get("band", True) else ())]
        if measurement.on_change:
            until = min(end, max(now, start + timedelta(seconds=1)))
            found = await _averaged(store, measurement.id, start, end, until, span, wanted)
        else:
            found = [await store.aggregate(measurement.id, start, end, span, function) for function in wanted]
    # An average of values in a unit that isn't a straight line from the stored one is a little off from the average
    # of the converted ones. The lowest and highest aren't.
    pairs = [[_middle(point, start, every), convert(point.value)] for point in found[0]]
    gaps = options.get("gaps", True) and not measurement.on_change
    band: list[Pair] | None = None
    if len(found) == 3:
        highest = {point.time: point.value for point in found[2]}
        band = []
        for point in found[1]:
            low, high = convert(point.value), convert(highest.get(point.time, point.value))
            if low is not None and high is not None and low > high:
                low, high = high, low
            band.append([_middle(point, start, every), low, high])
        band = _broken(band, period, every) if gaps else band
    if measurement.on_change:
        # Not a missed measurement, which can be left out: a time in which nobody knows what it was
        return {"points": _unknown(pairs, every), "band": _unknown(band, every) if band is not None else None}
    return {"points": _broken(pairs, period, every) if gaps else pairs, "band": band}


async def _averaged(
    store: MeasurementStore,
    measurement_id: str,
    start: datetime,
    end: datetime,
    until: datetime,
    span: timedelta,
    wanted: Sequence[Function],
) -> list[list[Point]]:
    """A value that holds until the next, one point per window for each function that's wanted.

    What it was on average goes by how long each value held, which InfluxDB doesn't work out. So the changes are read,
    up to a most: beyond it, what the value was at so many moments. That's a few percent off for something that switches
    in a steady rhythm. For one that switches at random every minute, most averages are within 0.06 of the exact one,
    and a few are 0.2 to 0.3 off. The lowest and the highest are of all values also then.
    """
    before = await store.before(measurement_id, start)
    counted = await store.aggregate(measurement_id, start, end, timedelta(days=7), Function.COUNT)
    many = sum(point.value for point in counted) > CHANGES_MOST
    if many:
        moments = timedelta(seconds=moments_apart(math.ceil((end - start).total_seconds() / CHANGES_MOST)))
        stored = await store.aggregate(measurement_id, start, end, moments, Function.LAST)
    else:
        stored = await store.range(measurement_id, start, end)

    def work_out() -> list[list[Point]]:
        return [held(measurement_id, before, stored, start, until, span, function) for function in wanted]

    found = await asyncio.to_thread(work_out)
    if many:
        for place, function in enumerate(wanted):
            if function not in (Function.MIN, Function.MAX):
                continue
            chosen = min if function == Function.MIN else max
            of_all = {
                point.time: point.value
                for point in await store.aggregate(measurement_id, start, end, span, function)
                # A negative one says that it isn't known
                if point.value >= 0
            }
            found[place] = [
                Point(measurement_id, point.time, chosen(point.value, of_all.get(point.time, point.value)))
                for point in found[place]
            ]
    return found


@lru_cache(maxsize=64)
def moments_apart(least: int) -> int:
    """How many seconds to leave between the moments at which a value is looked at, at least so many.

    A relay that switches every ten minutes and is looked at every ten minutes is always on, or always off. Looked at
    every 607 seconds, it slowly turns from one to the other. So this is a length of which no few make up whole cycles
    of a length that's usual.
    """

    def apart(length: int) -> float:
        turns = ((few, few * length / cycle) for cycle in CYCLES for few in range(1, 13))
        return min(few * math.fabs(turn - round(turn)) for few, turn in turns)

    room = max(60, least // 3)
    return max(range(least + 1, least + room, room // 60), key=apart)


def _ms(time: datetime) -> int:
    return round(time.timestamp() * 1000)


def _middle(point: Point, start: datetime, every: int) -> int:
    """The middle of a window, which its point has the end of: its value is drawn where it's from."""
    until = point.time.timestamp()
    since = max(start.timestamp(), (math.ceil(until / every) - 1) * every)
    return round((since + until) * 500)


def _held(
    points: Sequence[Point], convert: Callable[[float], float | None], start: datetime, until: datetime
) -> list[Pair]:
    """The points of a value that holds until the next one, from ``start`` on: up to ``until`` for the last. A
    negative one says that it isn't known from then on."""
    found: list[Pair] = []
    for point in points:
        at, value = _ms(max(point.time, start)), convert(point.value) if point.value >= 0 else None
        if value is None:
            if not found or found[-1][1] is None:
                continue
            # It held up to here
            found.append([at, found[-1][1]])
        found.append([at, value])
    if found and found[-1][1] is not None and found[-1][0] < _ms(until):
        found.append([_ms(until), found[-1][1]])
    return found


def _changes(points: Sequence[Point], convert: Callable[[float], float | None], start: datetime) -> list[Pair]:
    """Only the changes themselves, for a drawing that has something for each: none for the value it began with, and
    none for the one it has now."""
    return [[_ms(point.time), convert(point.value)] for point in points if point.time >= start and point.value >= 0]


def _unknown(points: list[Pair], every: int) -> list[Pair]:
    """Averages with nothing where windows are missing between two of them."""
    found = points[:1]
    for earlier, later in zip(points, points[1:], strict=False):
        if later[0] - earlier[0] > 1500 * every:
            found.append([(earlier[0] + later[0]) // 2, *[None] * (len(later) - 1)])
        found.append(later)
    return found


def _broken(points: list[Pair], period: float | None, every: int) -> list[Pair]:
    """The points with nothing between two of them where at least three measurements were missed.

    The device may have measured less often before than it does now: so it also has to be longer than between the
    values around it.
    """
    if not period:
        return points
    least = max(MISSED * period, 1.5 * every) * 1000
    lengths = [later[0] - earlier[0] for earlier, later in zip(points, points[1:], strict=False)]
    found = points[:1]
    for at, point in enumerate(points[1:]):
        if lengths[at] > least:
            around = sorted(lengths[max(0, at - AROUND) : at] + lengths[at + 1 : at + 1 + AROUND])
            if not around or lengths[at] > MISSED * around[len(around) // 2]:
                nothing = (points[at][0] + point[0]) // 2
                found.append([nothing, *[None] * (len(point) - 1)])
        found.append(point)
    return found
