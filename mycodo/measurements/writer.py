"""Where the daemon hands over measurement values.

A module never waits for the store. Values are written in batches, kept while the store can't
be reached and written when it's back, and saved to a file so they survive a restart during an
outage. The newest value of each measurement is kept in memory, so a PID or a Conditional reads
its input here, not from the store.
"""

import asyncio
import contextlib
import json
import logging
import os
from collections import deque
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mycodo.measurements.types import MeasurementStore, Point, StoreError, check_id, check_time, check_value

logger = logging.getLogger(__name__)

_MICROSECOND = timedelta(microseconds=1)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class MeasurementWriter:
    def __init__(
        self,
        store: MeasurementStore,
        pending_file: Path | None = None,
        interval: float = 5.0,
        batch_size: int = 5000,
        max_pending: int = 500_000,
        max_retry_interval: float = 300.0,
    ) -> None:
        """
        :param pending_file: where values not written yet are saved while the store is down and at stop
        :param interval: seconds between writes
        :param batch_size: the most points in one request to the store
        :param max_pending: the most points kept while the store is down; the oldest are dropped beyond it
        :param max_retry_interval: the longest wait between tries while the store is down
        """
        self._store = store
        self._file = pending_file
        self._interval = interval
        self._batch_size = batch_size
        self._max_retry_interval = max_retry_interval
        self._pending: deque[Point] = deque(maxlen=max_pending)
        self._latest: dict[str, Point] = {}
        self._task: asyncio.Task[None] | None = None
        self._failing = False
        # Points dropped because more than max_pending were waiting
        self.dropped = 0
        self._load()

    @property
    def pending(self) -> int:
        """How many points are waiting to be written."""
        return len(self._pending)

    @property
    def store_reachable(self) -> bool:
        return not self._failing

    def add(self, point: Point) -> None:
        """Take a value to store. Returns at once."""
        check_id(point.measurement_id)
        check_time(point.time)
        check_value(point.value)
        latest = self._latest.get(point.measurement_id)
        if latest is None or point.time >= latest.time:
            self._latest[point.measurement_id] = point
        if len(self._pending) == self._pending.maxlen:
            self.dropped += 1
        self._pending.append(point)

    def latest(self, measurement_id: str, max_age: timedelta | None = None) -> Point | None:
        """The newest value handed over for a measurement since the start, if it's not older than ``max_age``."""
        point = self._latest.get(measurement_id)
        if point is None or (max_age is not None and datetime.now(UTC) - point.time > max_age):
            return None
        return point

    def forget(self, measurement_id: str) -> None:
        """Drop a deleted measurement's newest value."""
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
        self._save()

    async def flush(self) -> bool:
        """Write everything that's waiting. False when the store couldn't take it."""
        while self._pending:
            batch = [self._pending[index] for index in range(min(self._batch_size, len(self._pending)))]
            try:
                await self._store.write(batch)
            except StoreError as error:
                if not self._failing:
                    logger.warning("Measurements are kept until the store is back (%s waiting): %s", len(batch), error)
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

    async def _run(self) -> None:
        wait = self._interval
        while True:
            await asyncio.sleep(wait)
            if await self.flush():
                wait = self._interval
                self._remove_file()
            else:
                wait = min(wait * 2, self._max_retry_interval)
                self._save()

    def _save(self) -> None:
        if self._file is None:
            return
        if not self._pending:
            self._remove_file()
            return
        rows = [[point.measurement_id, (point.time - _EPOCH) // _MICROSECOND, point.value] for point in self._pending]
        temporary = self._file.with_name(self._file.name + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as file:
                json.dump(rows, file)
                file.flush()
                os.fsync(file.fileno())
            # Replaced in one step, so the file is never half written
            temporary.replace(self._file)
        except OSError as error:
            logger.warning("Couldn't save the measurements that are waiting to %s: %s", self._file, error)

    def _load(self) -> None:
        if self._file is None or not self._file.exists():
            return
        try:
            rows = json.loads(self._file.read_text(encoding="utf-8"))
            for measurement_id, microseconds, value in rows:
                point = Point(check_id(measurement_id), _EPOCH + int(microseconds) * _MICROSECOND, check_value(value))
                self._pending.append(point)
        except (OSError, ValueError, TypeError) as error:
            logger.warning("Couldn't read the saved measurements in %s, starting without them: %s", self._file, error)
            self._pending.clear()

    def _remove_file(self) -> None:
        if self._file is not None:
            with contextlib.suppress(OSError):
                self._file.unlink(missing_ok=True)
