"""What the measurement store is made of."""

import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

_ID = re.compile("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class StoreError(Exception):
    """The store couldn't be reached or answered with an error. Trying again later can work."""


class PointsRefused(StoreError):
    """The store won't take these points, now or later (too old for it to keep, for example).

    ``partial`` says the store kept the points of the batch it could take.
    """

    def __init__(self, message: str, partial: bool = False) -> None:
        super().__init__(message)
        self.partial = partial


@dataclass(frozen=True, slots=True)
class Point:
    """One value of one measurement, in its storage unit."""

    # The measurement's ID in the settings database
    measurement_id: str
    # With a time zone
    time: datetime
    value: float


class Function(StrEnum):
    """How the values of a time window become one."""

    MEAN = "mean"
    MIN = "min"
    MAX = "max"
    SUM = "sum"
    COUNT = "count"
    FIRST = "first"
    LAST = "last"


def check_id(measurement_id: str) -> str:
    """Measurement IDs become part of queries, so only a UUID as Mycodo makes them is accepted."""
    if not _ID.fullmatch(measurement_id):
        raise ValueError(f"Not a measurement ID: {measurement_id!r}")
    return measurement_id


def check_time(time: datetime) -> datetime:
    if time.tzinfo is None:
        raise ValueError("A time needs a time zone (use UTC)")
    return time


def check_value(value: float) -> float:
    if math.isnan(value) or math.isinf(value):
        raise ValueError(f"Not a value that can be stored: {value}")
    return float(value)


def check_every(every: timedelta) -> int:
    """A window's length in seconds."""
    if every < timedelta(seconds=1) or every % timedelta(seconds=1):
        raise ValueError("A window is a whole number of seconds, at least one")
    return every // timedelta(seconds=1)


class MeasurementStore(Protocol):
    """Where measurement values are kept. InfluxDB 2.x is the one Mycodo comes with.

    Values are in storage units: converting from a sensor's unit and to a display unit happens
    outside the store.
    """

    async def check(self) -> None:
        """Raise StoreError, saying what's wrong, unless the store answers and has what Mycodo writes to."""

    async def write(self, points: list[Point]) -> None:
        """Store the points. A point at the time of an earlier one replaces it.

        Raises StoreError when the store can't be reached (nothing was stored, try again later)
        and PointsRefused when it won't take some of them at all.
        """

    async def last(self, measurement_ids: list[str], since: datetime | None = None) -> dict[str, Point]:
        """The newest point of each measurement that has one, not older than ``since``."""

    async def before(self, measurement_id: str, time: datetime) -> Point | None:
        """The newest point before ``time``: what a measurement stored only when it changes was at
        that time."""

    async def range(self, measurement_id: str, start: datetime, end: datetime, limit: int | None = None) -> list[Point]:
        """The points from ``start`` up to, not including, ``end``, oldest first."""

    async def aggregate(
        self, measurement_id: str, start: datetime, end: datetime, every: timedelta, function: Function
    ) -> list[Point]:
        """One point per window of ``every`` that has values, oldest first.

        Windows start at whole multiples of ``every`` since 1970, cut off at ``start`` and
        ``end``. A point's time is the end of its window.
        """

    async def delete(self, measurement_id: str) -> None:
        """Remove every point of a measurement."""

    async def close(self) -> None:
        """Release connections."""
