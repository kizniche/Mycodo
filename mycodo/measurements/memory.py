"""A measurement store in memory, for tests and for trying Mycodo without InfluxDB.

It answers exactly as the InfluxDB store does (tests/measurements runs the same checks on
both), so code tested with it behaves the same with InfluxDB.
"""

import statistics
from datetime import UTC, datetime, timedelta

from mycodo.measurements.types import Function, Point, check_every, check_id, check_time, check_value

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class MemoryStore:
    def __init__(self) -> None:
        self._series: dict[str, dict[datetime, float]] = {}

    async def check(self) -> None:
        return None

    async def write(self, points: list[Point]) -> None:
        for point in points:
            check_id(point.measurement_id)
            check_time(point.time)
            check_value(point.value)
        for point in points:
            self._series.setdefault(point.measurement_id, {})[point.time.astimezone(UTC)] = float(point.value)

    async def last(self, measurement_ids: list[str], since: datetime | None = None) -> dict[str, Point]:
        found = {}
        if since is not None:
            check_time(since)
        for measurement_id in measurement_ids:
            times = [time for time in self._series.get(check_id(measurement_id), {}) if since is None or time >= since]
            if times:
                newest = max(times)
                found[measurement_id] = Point(measurement_id, newest, self._series[measurement_id][newest])
        return found

    async def before(self, measurement_id: str, time: datetime) -> Point | None:
        check_time(time)
        series = self._series.get(check_id(measurement_id), {})
        earlier = [at for at in series if at < time]
        if not earlier:
            return None
        newest = max(earlier)
        return Point(measurement_id, newest, series[newest])

    async def range(self, measurement_id: str, start: datetime, end: datetime, limit: int | None = None) -> list[Point]:
        series = self._series.get(check_id(measurement_id), {})
        check_time(start)
        check_time(end)
        times = sorted(time for time in series if start <= time < end)
        return [Point(measurement_id, time, series[time]) for time in times[:limit]]

    async def aggregate(
        self, measurement_id: str, start: datetime, end: datetime, every: timedelta, function: Function
    ) -> list[Point]:
        check_every(every)
        windows: dict[datetime, list[float]] = {}
        for point in await self.range(measurement_id, start, end):
            window_end = _EPOCH + ((point.time - _EPOCH) // every + 1) * every
            windows.setdefault(min(window_end, end.astimezone(UTC)), []).append(point.value)
        return [Point(measurement_id, time, _apply(function, values)) for time, values in sorted(windows.items())]

    async def delete(self, measurement_id: str) -> None:
        self._series.pop(check_id(measurement_id), None)

    async def close(self) -> None:
        return None


def _apply(function: Function, values: list[float]) -> float:
    match function:
        case Function.MEAN:
            return statistics.fmean(values)
        case Function.MIN:
            return min(values)
        case Function.MAX:
            return max(values)
        case Function.SUM:
            return sum(values)
        case Function.COUNT:
            return float(len(values))
        case Function.FIRST:
            return values[0]
        case Function.LAST:
            return values[-1]
