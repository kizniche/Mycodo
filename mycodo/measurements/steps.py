"""Reading a measurement's values, for one stored when it changes as for one stored every period.

A measurement stored only when it changes (a switch, an Output's state) holds its value until the
next point: its value at the start of a span is its last point before it, and a window's value is
made from how long each value held, not from the points that happen to fall in it. A negative
point says that from then on its value isn't known (an Output left as it was by a daemon that
ended without stopping, a switch Input that stopped): nothing held until the next point.
"""

from datetime import UTC, datetime, timedelta

from mycodo.measurements.types import Function, MeasurementStore, Point, check_every

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


async def read_values(
    store: MeasurementStore,
    measurement_id: str,
    start: datetime,
    end: datetime,
    *,
    every: timedelta | None = None,
    function: Function = Function.MEAN,
    on_change: bool = False,
    limit: int | None = None,
) -> list[Point]:
    """The points from ``start`` up to ``end``, oldest first, or one per window of ``every`` as the
    store makes them (windows from 1970, a point's time the end of its window).

    For a measurement stored when it changes, the point before ``start`` comes first, with its own
    time: it's what the value was at ``start``.
    """
    if not on_change:
        if every is None:
            return await store.range(measurement_id, start, end, limit=limit)
        return await store.aggregate(measurement_id, start, end, every, function)
    before = await store.before(measurement_id, start)
    if every is None:
        points = await store.range(measurement_id, start, end, limit=limit)
        found = ([before] if before is not None else []) + points
        return found if limit is None else found[:limit]
    check_every(every)
    return held(measurement_id, before, await store.range(measurement_id, start, end), start, end, every, function)


def held(
    measurement_id: str,
    before: Point | None,
    points: list[Point],
    start: datetime,
    end: datetime,
    every: timedelta,
    function: Function,
) -> list[Point]:
    """One point per window for a value that holds from each point to the next.

    mean is weighted by how long each value held; min, max, first and last are of the values that
    held in the window; count and sum are of the points stored in it, as the store's. A time
    after a negative point, not known, counts in none of them.
    """
    found: list[Point] = []
    value = _known(before.value) if before is not None else None
    at, index = start.astimezone(UTC), 0
    end = end.astimezone(UTC)
    while at < end:
        window_end = min(_EPOCH + ((at - _EPOCH) // every + 1) * every, end)
        # (value, seconds it held) in this window, and the points stored in it
        spans: list[tuple[float, float]] = []
        stored: list[float] = []
        since = at
        while index < len(points) and points[index].time < window_end:
            point = points[index]
            if value is not None and point.time > since:
                spans.append((value, (point.time - since).total_seconds()))
            value, since = _known(point.value), max(point.time, at)
            if value is not None:
                stored.append(value)
            index += 1
        if value is not None and window_end > since:
            spans.append((value, (window_end - since).total_seconds()))
        made = _made(function, spans, stored)
        if made is not None:
            found.append(Point(measurement_id, window_end, made))
        at = window_end
    return found


def _known(value: float) -> float | None:
    return None if value < 0 else value


def _made(function: Function, spans: list[tuple[float, float]], stored: list[float]) -> float | None:
    if function in (Function.COUNT, Function.SUM):
        if not stored:
            return None
        return float(len(stored)) if function == Function.COUNT else float(sum(stored))
    if not spans:
        return None
    values = [value for value, _ in spans]
    if function == Function.MEAN:
        seconds = sum(length for _, length in spans)
        return sum(value * length for value, length in spans) / seconds
    if function == Function.MIN:
        return min(values)
    if function == Function.MAX:
        return max(values)
    return values[0] if function == Function.FIRST else values[-1]
