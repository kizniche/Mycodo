"""The daemon's measurement writer: batches, outages, restarts and the newest values."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.measurements import MeasurementWriter, MemoryStore, Point, PointsRefused, StoreError

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


class Outage(MemoryStore):
    """A store that can be switched off, can refuse some values, and counts the points of each write."""

    def __init__(self, refuses=(), partial=False):
        super().__init__()
        self.down = False
        self.writes = []
        # Values the store won't take, and whether it keeps the rest of a batch that has one (as InfluxDB's 422)
        self.refuses = set(refuses)
        self.partial = partial

    async def write(self, points):
        if self.down:
            raise StoreError("InfluxDB can't be reached")
        self.writes.append(len(points))
        if any(point.value in self.refuses for point in points):
            if self.partial:
                await super().write([point for point in points if point.value not in self.refuses])
            raise PointsRefused("points beyond retention policy", partial=self.partial)
        await super().write(points)


async def eventually(check, timeout=10.0):
    """Wait until ``check()`` is true: the writer works on its own time, and a Raspberry Pi can be slow."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not check() and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    assert check()


def lines(file):
    return file.read_text(encoding="utf-8").splitlines() if file.exists() else []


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
    writer.add(Point(measurement_id, now - timedelta(seconds=30), 20.0), own_time=True)
    # Arrives late: not the newest
    writer.add(Point(measurement_id, now - timedelta(seconds=90), 19.0), own_time=True)
    assert writer.latest(measurement_id).value == 20.0
    assert writer.latest(measurement_id, max_age=timedelta(seconds=60)).value == 20.0
    assert writer.latest(measurement_id, max_age=timedelta(seconds=10)) is None
    writer.forget(measurement_id)
    assert writer.latest(measurement_id) is None


async def test_the_newest_value_is_the_last_that_arrived_whatever_the_clock_says(measurement_id):
    seconds = 1000.0
    writer = MeasurementWriter(Outage(), clock=lambda: seconds)
    now = datetime.now(UTC)
    writer.add(Point(measurement_id, now, 20.0))
    # The system's clock is set back an hour: the next value is the newest all the same
    seconds += 15
    writer.add(Point(measurement_id, now - timedelta(hours=1), 25.0))
    assert writer.latest(measurement_id).value == 25.0
    # And just measured, though its time is an hour ago
    assert writer.latest(measurement_id, max_age=timedelta(seconds=60)).value == 25.0
    # The sensor stops. The clock is right again: how old the value is hasn't to do with that.
    seconds += 61
    assert writer.latest(measurement_id, max_age=timedelta(seconds=60)) is None
    assert writer.latest(measurement_id).value == 25.0
    # Set forward: a value that has just arrived isn't too old either
    writer.add(Point(measurement_id, datetime(2020, 1, 1, tzinfo=UTC), 26.0))
    assert writer.latest(measurement_id, max_age=timedelta(seconds=60)).value == 26.0


async def test_a_value_with_its_own_time_is_as_old_as_it_says_and_never_from_the_future(measurement_id):
    seconds = 1000.0
    writer = MeasurementWriter(Outage(), clock=lambda: seconds)
    now = datetime.now(UTC)
    # A logger's clock runs ahead: measured now at the latest, so what comes next is newer
    writer.add(Point(measurement_id, now + timedelta(days=1), 20.0), own_time=True)
    newest = writer.latest(measurement_id)
    assert newest.value == 20.0 and newest.time < now + timedelta(minutes=1)
    seconds += 1
    writer.add(Point(measurement_id, now, 21.0))
    assert writer.latest(measurement_id).value == 21.0
    # One from before that isn't the newest, however late it arrives
    writer.add(Point(measurement_id, now - timedelta(minutes=5), 15.0), own_time=True)
    assert writer.latest(measurement_id).value == 21.0
    # All of them are stored, at the times they came with
    assert writer.pending == 3
    # The only one there is, five minutes old when it arrived
    writer.forget(measurement_id)
    writer.add(Point(measurement_id, now - timedelta(minutes=5), 15.0), own_time=True)
    assert writer.latest(measurement_id, max_age=timedelta(minutes=6)).value == 15.0
    assert writer.latest(measurement_id, max_age=timedelta(minutes=4)) is None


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


async def test_lines_that_cant_be_read_are_skipped(measurement_id, tmp_path):
    file = tmp_path / "pending.json"
    good = f'["{measurement_id}", 1796126400000000, 21.5]'
    file.write_text(
        "\n".join(["not json", '["not-an-id", 0, 1.0]', good, f'["{measurement_id}", 0, "NaN"]', "[1, 2]", good[:20]]),
        encoding="utf-8",
    )
    writer = MeasurementWriter(Outage(), pending_file=file)
    assert writer.pending == 1
    store = Outage()
    writer = MeasurementWriter(store, pending_file=file)
    await writer.stop()
    assert await stored(store, measurement_id) == [Point(measurement_id, NOON, 21.5)]


async def test_a_point_the_store_wont_take_is_dropped_and_the_rest_written(measurement_id):
    # The store takes none of a batch that has a refused point in it
    store = Outage(refuses={3.0, 11.0})
    writer = MeasurementWriter(store, batch_size=8)
    for point in points(measurement_id, 20):
        writer.add(point)
    assert await writer.flush()
    assert (writer.pending, writer.refused, writer.store_reachable) == (0, 2, True)
    assert [point.value for point in await stored(store, measurement_id)] == [
        float(value) for value in range(20) if value not in (3, 11)
    ]
    # Found by halving the batch, not one request per point
    assert len(store.writes) < 20


async def test_a_batch_the_store_took_part_of_isnt_sent_again(measurement_id):
    # As InfluxDB with points older than it keeps: it writes the others and says so
    store = Outage(refuses={0.0, 1.0}, partial=True)
    writer = MeasurementWriter(store, batch_size=5)
    for point in points(measurement_id, 12):
        writer.add(point)
    assert await writer.flush()
    assert (writer.pending, store.writes) == (0, [5, 5, 2])
    assert [point.value for point in await stored(store, measurement_id)] == [float(value) for value in range(2, 12)]
    # Later values aren't held up
    writer.add(Point(measurement_id, NOON + 30 * MINUTE, 30.0))
    assert await writer.flush()
    assert len(await stored(store, measurement_id)) == 11


async def test_only_new_values_are_added_to_the_file_during_an_outage(measurement_id, tmp_path):
    file = tmp_path / "pending.json"
    store = Outage()
    store.down = True
    writer = MeasurementWriter(store, pending_file=file, interval=0.02, max_retry_interval=0.02, max_pending=10)
    writer.start()
    for point in points(measurement_id, 3):
        writer.add(point)
    await eventually(lambda: len(lines(file)) == 3)
    first = lines(file)
    writer.add(Point(measurement_id, NOON + 3 * MINUTE, 3.0))
    # The first three lines weren't written again, one was added
    await eventually(lambda: len(lines(file)) == 4)
    assert lines(file)[:3] == first
    # More arrive than are kept (10): only the ones still waiting are added
    for point in points(measurement_id, 40, start=NOON + timedelta(hours=1)):
        writer.add(point)
    await eventually(lambda: len(lines(file)) == 14)
    # Once the file is twice what's kept it's started over, so it never grows without end
    for point in points(measurement_id, 40, start=NOON + timedelta(hours=2)):
        writer.add(point)
    await eventually(lambda: len(lines(file)) == 10)
    await writer.stop()
    assert MeasurementWriter(Outage(), pending_file=file).pending == 10


async def test_the_writer_keeps_running_after_something_unexpected(measurement_id):
    class Broken(Outage):
        async def write(self, points):
            if not self.writes:
                self.writes.append(0)
                raise RuntimeError("a bug in the store")
            await super().write(points)

    store = Broken()
    writer = MeasurementWriter(store, interval=0.02)
    writer.start()
    writer.add(Point(measurement_id, NOON, 1.0))
    await eventually(lambda: writer.pending == 0)
    assert len(await stored(store, measurement_id)) == 1
    await writer.stop()


async def test_the_writer_runs_on_its_own_and_backs_off_during_an_outage(measurement_id, tmp_path):
    file = tmp_path / "pending.json"
    store = Outage()
    writer = MeasurementWriter(store, pending_file=file, interval=0.02, max_retry_interval=0.05)
    writer.start()
    writer.add(Point(measurement_id, NOON, 1.0))
    await eventually(lambda: writer.pending == 0)
    assert len(await stored(store, measurement_id)) == 1
    store.down = True
    writer.add(Point(measurement_id, NOON + MINUTE, 2.0))
    # Kept, and saved in case of a restart while the store is down
    await eventually(lambda: (writer.pending, writer.store_reachable, file.exists()) == (1, False, True))
    store.down = False
    await eventually(lambda: (writer.pending, writer.store_reachable, file.exists()) == (0, True, False))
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
