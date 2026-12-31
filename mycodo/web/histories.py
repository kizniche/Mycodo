"""How long and how often something was on: what an On/Off History widget says of a measurement.

The values of the time it looks at are made into stretches in which it was on, was off, or wasn't known. A value that's
stored when it changes holds until the next one. Any other holds until its device has missed three measurements.
"""

import asyncio
import math
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from mycodo.measurements import Function, MeasurementStore, Point
from mycodo.measurements.steps import read_values
from mycodo.web.graphs import MISSED, Measured, moments_apart

# With more values than this it's looked at in so many moments, and what was on only between two of them is missed
VALUES_MOST = 30_000
# A time that isn't known and is no longer than this, in seconds, doesn't end what was before it: Mycodo was updated or
# started again
BRIDGED = 600
# The strip that shows when is drawn this wide, and something short is at least so wide in it
WIDE, LEAST = 1000, 3
# The answers that are kept, and how many times as long as they took to work out. In seconds: at least and at most
KEPT, TIMES, KEPT_LEAST, KEPT_MOST = 200, 20, 1.0, 60.0


@dataclass(frozen=True, slots=True)
class Stretch:
    start: datetime
    end: datetime
    # None: it isn't known
    on: bool | None
    # How many seconds in it aren't known: not counted
    without: float = 0.0

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds() - self.without


@dataclass(frozen=True)
class History:
    """What there is to say of a time."""

    stretches: Sequence[Stretch]
    # It was only looked at from time to time, as there were too many values
    about: bool = False

    @property
    def now(self) -> bool | None:
        return self.stretches[-1].on if self.stretches else None

    @property
    def lasted(self) -> float:
        """For how many seconds it has been as it is now. A short time that isn't known in between is part of it."""
        since = self._since()
        return (self.stretches[-1].end - self.stretches[since].start).total_seconds() if self.stretches else 0.0

    @property
    def longer(self) -> bool:
        """Whether it was so already when the time that's looked at began."""
        return bool(self.stretches) and self.now is not None and self._since() == 0

    def _since(self) -> int:
        at = len(self.stretches) - 1
        while at > 0:
            before = self.stretches[at - 1]
            if before.on is self.now:
                at -= 1
            elif before.on is None and before.seconds <= BRIDGED and at > 1 and self.stretches[at - 2].on is self.now:
                at -= 2
            else:
                break
        return max(at, 0)

    @property
    def times(self) -> list[Stretch]:
        """Each time it was on. One with a short time in it that isn't known is one."""
        found: list[Stretch] = []
        unknown = 0.0
        for one in self.stretches:
            if one.on is None:
                unknown = one.seconds
                continue
            before = found[-1] if found else None
            if (
                one.on
                and before is not None
                and 0 < unknown <= BRIDGED
                and (one.start - before.end).total_seconds() <= unknown
            ):
                found[-1] = Stretch(before.start, one.end, True, before.without + unknown)
            elif one.on:
                found.append(one)
            unknown = 0.0
        return found

    @property
    def total(self) -> float:
        """For how many seconds it was on. What isn't known doesn't count."""
        return sum(one.seconds for one in self.stretches if one.on)

    @property
    def known(self) -> float:
        return sum(one.seconds for one in self.stretches if one.on is not None)


def stretches(
    points: Sequence[Point], start: datetime, now: datetime, is_on: Callable[[float], bool | None], holds: float | None
) -> list[Stretch]:
    """The stretches from ``start`` up to now, each different from the one before it.

    :param is_on: whether something is on at a value. None: that value says that it isn't known
    :param holds: for how many seconds a value stands. None: until the next one
    """
    found: list[Stretch] = []

    def add(since: datetime, until: datetime, on: bool | None) -> None:
        since = max(since, start)
        if until <= since:
            return
        if found and found[-1].on is on:
            found[-1] = Stretch(found[-1].start, until, on)
        else:
            found.append(Stretch(since, until, on))

    add(start, points[0].time if points else now, None)
    for at, point in enumerate(points):
        until = points[at + 1].time if at + 1 < len(points) else now
        last = until if holds is None else min(until, point.time + timedelta(seconds=holds))
        add(point.time, last, is_on(point.value))
        add(last, until, None)
    return found


def _read_as(
    one: Measured, is_on: Callable[[float], bool | None]
) -> tuple[Callable[[float], bool | None], float | None]:
    """What a stored value of a measurement says, and for how many seconds it stands."""
    measurement, period = one.measurement, one.device.period
    holds = None if measurement.on_change or not period else MISSED * period
    return ((lambda value: None if value < 0 else is_on(value)) if measurement.on_change else is_on), holds


async def history(
    store: MeasurementStore, one: Measured, start: datetime, now: datetime, is_on: Callable[[float], bool | None]
) -> History:
    """How a measurement was from ``start`` up to now. Raises StoreError."""
    measurement, period = one.measurement, one.device.period
    seconds = (now - start).total_seconds()
    known, holds = _read_as(one, is_on)
    points = None
    if measurement.on_change or not period or seconds / period <= 2 * VALUES_MOST:
        points = await read_values(
            store, measurement.id, start, now, on_change=measurement.on_change, limit=VALUES_MOST + 1
        )
    if points is not None and len(points) <= VALUES_MOST:
        return History(stretches(points, start, now, known, holds))
    apart = moments_apart(math.ceil(seconds / VALUES_MOST))
    windows = await store.aggregate(measurement.id, start, now, timedelta(seconds=apart), Function.LAST)
    # Each has the time its window ended: the last one ends now, and would say nothing of now
    points = [
        replace(point, time=max(windows[at - 1].time if at else start, point.time - timedelta(seconds=apart)))
        for at, point in enumerate(windows)
    ]
    before = await store.before(measurement.id, start) if measurement.on_change else None
    found = [before, *points] if before is not None else points
    return History(stretches(found, start, now, known, holds and max(holds, 1.5 * apart)), about=True)


def brought_up(
    found: History,
    one: Measured,
    newest: Point | None,
    start: datetime,
    now: datetime,
    is_on: Callable[[float], bool | None],
) -> History:
    """A history with the newest value there is, which the store has a few seconds later, and up to now.

    :param newest: from its time on, nothing but this value says how it was. None: it isn't known
    """
    if not found.stretches:
        return found
    ends = found.stretches[-1].end
    since = None if newest is None else max(start, min(newest.time, now - timedelta(milliseconds=1)))
    until = ends if since is None else min(ends, since)
    parts = [
        replace(part, start=max(part.start, start), end=min(part.end, until))
        for part in found.stretches
        if part.end > start and part.start < until
    ]
    if newest is not None and since is not None:
        if parts and parts[-1].end < since:
            # An answer that was kept ends before the newest value
            parts[-1] = replace(parts[-1], end=since)
        known, holds = _read_as(one, is_on)
        for new in stretches([newest], since, now, known, holds):
            if parts and parts[-1].on is new.on:
                parts[-1] = replace(parts[-1], end=new.end)
            else:
                parts.append(new)
    return History(parts, found.about)


def drawn(found: History, on: bool | None) -> str:
    """The path of the strip's parts that are on, or that aren't known: a filled box for each."""
    if not found.stretches:
        return ""
    start = found.stretches[0].start
    whole = (found.stretches[-1].end - start).total_seconds()
    boxes: list[list[int]] = []
    for one in found.stretches:
        if one.on is not on:
            continue
        left = round((one.start - start).total_seconds() / whole * WIDE)
        right = round((one.end - start).total_seconds() / whole * WIDE)
        if right - left < LEAST:
            if on is None:
                continue
            left = min(left, WIDE - LEAST)
            right = left + LEAST
        if boxes and left <= boxes[-1][1]:
            boxes[-1][1] = max(boxes[-1][1], right)
        else:
            boxes.append([left, right])
    return "".join(f"M{left} 0H{right}V10H{left}Z" for left, right in boxes)


class Histories:
    """The histories that were worked out last. A device that measures every second has news as often, and reading a
    month for each would keep a Raspberry Pi busy: an answer stands for a multiple of the time that it took. Who asks
    while it's being read waits for the same answer."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._found: OrderedDict[tuple[object, ...], tuple[float, History]] = OrderedDict()
        self._reading: dict[tuple[object, ...], asyncio.Task[History]] = {}

    async def of(
        self,
        store: MeasurementStore,
        one: Measured,
        span: int,
        now: datetime,
        is_on: Callable[[float], bool | None],
        by: tuple[object, ...],
    ) -> History:
        """:param span: how many seconds up to now
        :param by: what ``is_on`` goes by, which tells one from another"""
        key = (one.measurement.id, one.device.period, span, *by)
        # A long one can take a megabyte or two: none stays after its time
        began = self._clock()
        for old in [old for old, (until, _) in self._found.items() if until <= began]:
            del self._found[old]
        if key in self._found:
            return self._found[key][1]

        async def read() -> History:
            try:
                found = await history(store, one, now - timedelta(seconds=span), now, is_on)
            finally:
                del self._reading[key]
            done = self._clock()
            self._found[key] = done + min(KEPT_MOST, max(KEPT_LEAST, TIMES * (done - began))), found
            while len(self._found) > KEPT:
                self._found.popitem(last=False)
            return found

        if key not in self._reading:
            self._reading[key] = asyncio.create_task(read(), name="on-off-history")
            # Whoever asked can be gone by then, and an error with nobody to hear it isn't one
            self._reading[key].add_done_callback(lambda task: task.cancelled() or task.exception())
        return await asyncio.shield(self._reading[key])
