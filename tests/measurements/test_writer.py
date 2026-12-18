"""The daemon's measurement writer: batches, outages, restarts and the newest values."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.measurements import MeasurementWriter, MemoryStore, Point, StoreError

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


class Outage(MemoryStore):
    """A store that can be switched off, and counts the points of each write."""

    def __init__(self):
        super().__init__()
        self.down = False
        self.writes = []

    async def write(self, points):
        if self.down:
            raise StoreError("InfluxDB can't be reached")
        self.writes.append(len(points))
        await super().write(points)


@pytest.fixture
def measurement_id():
    return str(uuid.uuid4())


def points(measurement_id, count, start=NOON):
    return [Point(measurement_id, start + MINUTE * index, float(index)) for index in range(count)]


async def stored(store, measurement_id):
    return await store.range(measurement_id, NOON - timedelta(days=1), NOON + timedelta(days=1))


async def test_values_are_written_in_batches(measurement_id):
    store = Outage()
    writer = MeasurementWriter(store, batch_size=4)
    for point in points(measurement_id, 10):
        writer.add(point)
    assert writer.pending == 10
    assert await writer.flush()
    assert (writer.pending, store.writes) == (0, [4, 4, 2])
    assert await stored(store, measurement_id) == points(measurement_id, 10)


async def test_values_are_kept_through_an_outage_and_written_in_order(measurement_id):
    store = Outage()
    writer = MeasurementWriter(store)
    store.down = True
    for point in points(measurement_id, 3):
        writer.add(point)
    assert not await writer.flush()
    assert (writer.pending, writer.store_reachable) == (3, False)
    writer.add(Point(measurement_id, NOON + 3 * MINUTE, 3.0))
    store.down = False
    assert await writer.flush()
    assert (writer.pending, writer.store_reachable) == (0, True)
    assert await stored(store, measurement_id) == points(measurement_id, 4)


async def test_the_oldest_values_are_dropped_when_too_many_wait(measurement_id):
    store = Outage()
    store.down = True
    writer = MeasurementWriter(store, max_pending=5)
    for point in points(measurement_id, 8):
        writer.add(point)
    assert (writer.pending, writer.dropped) == (5, 3)
    store.down = False
    await writer.flush()
    assert await stored(store, measurement_id) == points(measurement_id, 8)[3:]


async def test_the_newest_value_is_read_without_the_store(measurement_id):
    store = Outage()
    store.down = True
    writer = MeasurementWriter(store)
    assert writer.latest(measurement_id) is None
    now = datetime.now(UTC)
    writer.add(Point(measurement_id, now - timedelta(seconds=30), 20.0))
    writer.add(Point(measurement_id, now - timedelta(seconds=90), 19.0))  # arrives late: not the newest
    assert writer.latest(measurement_id).value == 20.0
    assert writer.latest(measurement_id, max_age=timedelta(seconds=60)).value == 20.0
    assert writer.latest(measurement_id, max_age=timedelta(seconds=10)) is None
    writer.forget(measurement_id)
    assert writer.latest(measurement_id) is None


async def test_values_waiting_at_stop_survive_a_restart(measurement_id, tmp_path):
    file = tmp_path / "pending.json"
    store = Outage()
    store.down = True
    writer = MeasurementWriter(store, pending_file=file)
    for point in points(measurement_id, 3):
        writer.add(point)
    await writer.stop()
    assert file.exists()
    # The next start: the store is back
    store.down = False
    writer = MeasurementWriter(store, pending_file=file)
    assert writer.pending == 3
    await writer.stop()
    assert await stored(store, measurement_id) == points(measurement_id, 3)
    assert not file.exists()
    assert not file.with_name("pending.json.tmp").exists()


async def test_a_damaged_file_is_set_aside_not_fatal(measurement_id, tmp_path):
    file = tmp_path / "pending.json"
    for content in ("not json", '[["not-an-id", 0, 1.0]]', '[["' + measurement_id + '", 0, "NaN"]]', "[[1, 2]]"):
        file.write_text(content, encoding="utf-8")
        assert MeasurementWriter(Outage(), pending_file=file).pending == 0


async def test_the_writer_runs_on_its_own_and_backs_off_during_an_outage(measurement_id, tmp_path):
    file = tmp_path / "pending.json"
    store = Outage()
    writer = MeasurementWriter(store, pending_file=file, interval=0.02, max_retry_interval=0.05)
    writer.start()
    writer.add(Point(measurement_id, NOON, 1.0))
    await asyncio.sleep(0.1)
    assert (writer.pending, len(await stored(store, measurement_id))) == (0, 1)
    store.down = True
    writer.add(Point(measurement_id, NOON + MINUTE, 2.0))
    await asyncio.sleep(0.15)
    # Kept, and saved in case of a restart while the store is down
    assert (writer.pending, writer.store_reachable, file.exists()) == (1, False, True)
    store.down = False
    await asyncio.sleep(0.2)
    assert (writer.pending, writer.store_reachable, file.exists()) == (0, True, False)
    await writer.stop()
    assert len(await stored(store, measurement_id)) == 2


@pytest.mark.parametrize(
    "point",
    [
        Point("not-an-id", NOON, 1.0),
        Point(str(uuid.uuid4()), NOON.replace(tzinfo=None), 1.0),
        Point(str(uuid.uuid4()), NOON, float("nan")),
    ],
)
async def test_a_point_that_cant_be_stored_is_refused_when_its_handed_over(point):
    writer = MeasurementWriter(MemoryStore())
    with pytest.raises(ValueError):
        writer.add(point)
    assert writer.pending == 0
