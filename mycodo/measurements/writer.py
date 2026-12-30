"""Where the daemon hands over measurement values.

A module never waits for the store. Values are written in batches, kept while the store can't
be reached and written when it's back, and saved to a file so they survive a restart during an
outage. The newest value of each measurement is kept in memory, so a PID or a Conditional reads
its input here, not from the store.
"""

import asyncio
import contextlib
import itertools
import json
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from mycodo.measurements.types import (
    MeasurementStore,
    Point,
    PointsRefused,
    StoreError,
    check_id,
    check_time,
    check_value,
)

logger = logging.getLogger(__name__)

_MICROSECOND = timedelta(microseconds=1)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class _Newest(NamedTuple):
    point: Point
    # When it was measured, by the clock that never jumps
    at: float


class MeasurementWriter:
    def __init__(
        self,
        store: MeasurementStore,
        pending_file: Path | None = None,
        interval: float = 5.0,
        batch_size: int = 5000,
        max_pending: int = 500_000,
        max_retry_interval: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        :param pending_file: where values not written yet are saved while the store is down and at stop
        :param interval: seconds between writes
        :param batch_size: the most points in one request to the store
        :param max_pending: the most points kept while the store is down; the oldest are dropped beyond it
        :param max_retry_interval: the longest wait between tries while the store is down
        :param clock: seconds on a clock that's never set: what a value's age is counted on
        """
        self._store = store
        self._file = pending_file
        self._interval = interval
        self._batch_size = batch_size
        self._max_retry_interval = max_retry_interval
        self._pending: deque[Point] = deque(maxlen=max_pending)
        self._clock = clock
        self._latest: dict[str, _Newest] = {}
        self._task: asyncio.Task[None] | None = None
        self._failing = False
        # How many of the newest waiting points aren't in the file yet, and how many lines the file has
        self._unsaved = 0
        self._file_lines = 0
        # Points dropped because more than max_pending were waiting
        self.dropped = 0
        # Points the store wouldn't take at all
        self.refused = 0
        self._load()

    @property
    def pending(self) -> int:
        """How many points are waiting to be written."""
        return len(self._pending)

    @property
    def store_reachable(self) -> bool:
        return not self._failing

    def add(self, point: Point, own_time: bool = False) -> None:
        """Take a value to store. Returns at once.

        The newest value is the last one that arrived. Not the one with the latest time: when the
        system's clock is set back, a value from before that would stay the newest until the clock
        has caught up, and a PID would go on reading it.

        :param own_time: the value came with the time it was measured (a logger's, an MQTT payload's),
            which can be a while ago: one from before the newest doesn't take its place. A time that's
            still to come counts as now.
        """
        check_id(point.measurement_id)
        check_time(point.time)
        check_value(point.value)
        at, newest = self._clock(), point
        if own_time:
            now = datetime.now(UTC)
            at -= max(0.0, (now - point.time).total_seconds())
            if point.time > now:
                newest = Point(point.measurement_id, now, point.value)
        latest = self._latest.get(point.measurement_id)
        if latest is None or not own_time or at >= latest.at:
            self._latest[point.measurement_id] = _Newest(newest, at)
        if len(self._pending) == self._pending.maxlen:
            self.dropped += 1
        self._pending.append(point)
        self._unsaved = min(self._unsaved + 1, len(self._pending))

    def latest(self, measurement_id: str, max_age: timedelta | None = None, holds: bool = False) -> Point | None:
        """The newest value handed over for a measurement since the start, if it's not older than ``max_age``.
        How old it is doesn't change when the system's clock is set.

        :param holds: the value holds until the next one (a measurement stored when it changes, whose
            device is running): its age doesn't matter, and a negative one says it isn't known
        """
        found = self.newest(measurement_id, max_age, holds)
        return None if found is None else found[0]

    def newest(
        self, measurement_id: str, max_age: timedelta | None = None, holds: bool = False
    ) -> tuple[Point, float] | None:
        """As ``latest()``, with the seconds since it arrived."""
        newest = self._latest.get(measurement_id)
        if newest is None:
            return None
        age = max(0.0, self._clock() - newest.at)
        if holds:
            return None if newest.point.value < 0 else (newest.point, age)
        if max_age is not None and age > max_age.total_seconds():
            return None
        return newest.point, age

    def forget(self, measurement_id: str) -> None:
        """Drop a measurement's newest value: it was deleted, or its values are of something else from now."""
        self._latest.pop(measurement_id, None)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="measurement-writer")

    async def stop(self) -> None:
        """Write what's waiting, and save to the file what couldn't be written."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.flush()
        await self._rewrite_file(list(self._pending))

    async def flush(self) -> bool:
        """Write everything that's waiting. False when the store can't be reached."""
        while self._pending:
            batch = list(itertools.islice(self._pending, self._batch_size))
            try:
                await self._write(batch)
            except StoreError as error:
                if not self._failing:
                    logger.warning(
                        "Measurements are kept until the store is back (%s waiting): %s", len(self._pending), error
                    )
                self._failing = True
                return False
            # Points added while the request ran are behind the batch; a full buffer may have pushed some of it out
            for point in batch:
                if self._pending and self._pending[0] is point:
                    self._pending.popleft()
        if self._failing:
            logger.info("The measurement store is back; everything kept was written")
        self._failing = False
        return True

    async def _write(self, batch: list[Point]) -> None:
        """Write a batch, leaving out the points the store won't take. Raises when the store can't be reached."""
        try:
            await self._store.write(batch)
        except PointsRefused as error:
            if error.partial or len(batch) == 1:
                # The store kept what it could of the batch; trying again would be refused again
                self.refused += len(batch)
                logger.warning("The store refused points in a batch of %s, which are dropped: %s", len(batch), error)
                return
            # None of the batch was stored: write it in halves, down to the points that are refused
            middle = len(batch) // 2
            await self._write(batch[:middle])
            await self._write(batch[middle:])

    async def _run(self) -> None:
        wait = self._interval
        while True:
            await asyncio.sleep(wait)
            try:
                if await self.flush():
                    wait = self._interval
                    if self._file_lines:
                        await self._rewrite_file([])
                else:
                    wait = min(wait * 2, self._max_retry_interval)
                    await self._save_new()
            except Exception:
                # Whatever goes wrong, the writer keeps running: stopping would lose every value from here on
                logger.exception("Writing measurements failed, trying again in %s seconds", wait)

    async def _save_new(self) -> None:
        """Add the points that arrived since the last save to the file, without rewriting what's in it."""
        if self._file is None or not self._unsaved:
            return
        assert self._pending.maxlen is not None
        if self._file_lines + self._unsaved > 2 * self._pending.maxlen:
            # The file holds many points that were dropped since: start it over
            await self._rewrite_file(list(self._pending))
            return
        new = list(itertools.islice(self._pending, len(self._pending) - self._unsaved, None))
        self._unsaved = 0
        self._file_lines += len(new)
        await asyncio.to_thread(self._write_file, new, "a")

    async def _rewrite_file(self, points: list[Point]) -> None:
        """Make the file hold exactly these points, or remove it when there are none."""
        # Counted here, before the file is touched in a thread: values can arrive meanwhile
        self._unsaved = 0
        self._file_lines = len(points)
        if self._file is not None:
            await asyncio.to_thread(self._write_file, points, "w")

    def _write_file(self, points: list[Point], mode: str) -> None:
        assert self._file is not None
        try:
            if not points:
                self._file.unlink(missing_ok=True)
                return
            lines = [
                json.dumps([point.measurement_id, (point.time - _EPOCH) // _MICROSECOND, point.value]) + "\n"
                for point in points
            ]
            with self._file.open(mode, encoding="utf-8") as file:
                file.writelines(lines)
        except OSError as error:
            logger.warning("Couldn't save the measurements that are waiting to %s: %s", self._file, error)

    def _load(self) -> None:
        """Read the points saved before a restart. A line that can't be read is skipped, such as a cut-off last one."""
        if self._file is None or not self._file.exists():
            return
        skipped = 0
        try:
            with self._file.open(encoding="utf-8") as file:
                for line in file:
                    try:
                        measurement_id, microseconds, value = json.loads(line)
                        time = _EPOCH + int(microseconds) * _MICROSECOND
                        self._pending.append(Point(check_id(measurement_id), time, check_value(value)))
                    except (ValueError, TypeError, OverflowError):
                        skipped += 1
        except OSError as error:
            logger.warning("Couldn't read the saved measurements in %s: %s", self._file, error)
        if skipped:
            logger.warning("Skipped %s lines that couldn't be read in %s", skipped, self._file)
        self._file_lines = len(self._pending) + skipped
