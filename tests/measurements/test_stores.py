"""What every measurement store answers: run on the store in memory, and on InfluxDB when one is given."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from mycodo.measurements import Function, Point

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


async def test_check_passes(store):
    await store.check()


async def test_range_gives_points_oldest_first_up_to_the_end(store, series):
    measurement_id, points = series(20.0, 20.5, 21.0, 21.5)
    await store.write(list(reversed(points)))
    assert await store.range(measurement_id, NOON, NOON + 10 * MINUTE) == points
    # From the start, up to and not including the end
    assert await store.range(measurement_id, NOON + MINUTE, NOON + 3 * MINUTE) == points[1:3]
    assert await store.range(measurement_id, NOON, NOON + 10 * MINUTE, limit=2) == points[:2]
    assert await store.range(measurement_id, NOON + 10 * MINUTE, NOON + 20 * MINUTE) == []
    await store.delete(measurement_id)


async def test_measurements_are_kept_apart(store, series):
    first, first_points = series(1.0, 2.0)
    second, second_points = series(10.0, 20.0, 30.0)
    await store.write(first_points + second_points)
    assert await store.range(first, NOON, NOON + 10 * MINUTE) == first_points
    assert await store.range(second, NOON, NOON + 10 * MINUTE) == second_points
    await store.delete(first)
    assert await store.range(first, NOON, NOON + 10 * MINUTE) == []
    assert await store.range(second, NOON, NOON + 10 * MINUTE) == second_points
    await store.delete(second)


async def test_last_gives_the_newest_point_of_each_measurement_that_has_one(store, series):
    first, first_points = series(1.0, 2.0, 3.0)
    second, second_points = series(10.0)
    empty, _ = series()
    await store.write(first_points + second_points)
    assert await store.last([first, second, empty]) == {first: first_points[-1], second: second_points[0]}
    # Not older than since
    assert await store.last([first, second], since=NOON + MINUTE) == {first: first_points[-1]}
    assert await store.last([first], since=NOON + 2 * MINUTE) == {first: first_points[-1]}
    assert await store.last([first], since=NOON + 3 * MINUTE) == {}
    assert await store.last([]) == {}
    await store.delete(first)
    await store.delete(second)


async def test_before_gives_the_newest_point_before_a_time(store, series):
    measurement_id, points = series(0.0, 1.0, 0.0)
    await store.write(points)
    # What a measurement stored only when it changes was at a time: its last point before it
    assert await store.before(measurement_id, NOON + 90 * timedelta(seconds=1)) == points[1]
    assert await store.before(measurement_id, NOON + 10 * MINUTE) == points[2]
    # Before, not at: a point at the time is in the span that starts there
    assert await store.before(measurement_id, NOON + MINUTE) == points[0]
    assert await store.before(measurement_id, NOON) is None
    empty, _ = series()
    assert await store.before(empty, NOON) is None
    await store.delete(measurement_id)


async def test_a_point_at_the_same_time_replaces_the_earlier_one(store, series):
    measurement_id, points = series(20.0, 21.0)
    await store.write(points)
    await store.write([Point(measurement_id, points[0].time, 19.5)])
    assert [point.value for point in await store.range(measurement_id, NOON, NOON + 10 * MINUTE)] == [19.5, 21.0]
    await store.delete(measurement_id)


async def test_times_keep_their_microseconds_and_come_back_in_utc(store, series):
    measurement_id, _ = series()
    in_another_zone = datetime(2026, 12, 1, 7, 0, 0, 123456, tzinfo=timezone(timedelta(hours=-5)))
    await store.write([Point(measurement_id, in_another_zone, -0.000123)])
    (point,) = await store.range(measurement_id, NOON, NOON + MINUTE)
    assert point.time == in_another_zone
    assert (point.time.tzinfo, point.time.microsecond, point.value) == (UTC, 123456, -0.000123)
    await store.delete(measurement_id)


@pytest.mark.parametrize(
    ("function", "expected"),
    [
        (Function.MEAN, [1.5, 4.0, 6.0]),
        (Function.MIN, [1.0, 3.0, 6.0]),
        (Function.MAX, [2.0, 5.0, 6.0]),
        (Function.SUM, [3.0, 12.0, 6.0]),
        (Function.COUNT, [2.0, 3.0, 1.0]),
        (Function.FIRST, [1.0, 3.0, 6.0]),
        (Function.LAST, [2.0, 5.0, 6.0]),
    ],
)
async def test_aggregate_gives_one_point_per_window_at_the_windows_end(store, series, function, expected):
    # Minutes 12:01 and 12:02 | 12:03, 12:04, 12:05 | (12:06 to 12:08 empty) | 12:09
    measurement_id, points = series(1.0, 2.0, 3.0, 4.0, 5.0, start=NOON + MINUTE)
    await store.write([*points, Point(measurement_id, NOON + 9 * MINUTE, 6.0)])
    result = await store.aggregate(measurement_id, NOON, NOON + 10 * MINUTE, 3 * MINUTE, function)
    assert [point.value for point in result] == pytest.approx(expected)
    # Windows are whole multiples of three minutes; the last is cut off at the end asked for
    assert [point.time for point in result] == [NOON + 3 * MINUTE, NOON + 6 * MINUTE, NOON + 10 * MINUTE]
    assert all(point.measurement_id == measurement_id for point in result)
    await store.delete(measurement_id)


async def test_aggregate_of_nothing_is_nothing(store, series):
    measurement_id, _ = series()
    assert await store.aggregate(measurement_id, NOON, NOON + 10 * MINUTE, MINUTE, Function.MEAN) == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
async def test_a_value_that_isnt_a_number_is_refused_with_the_whole_batch(store, series, value):
    measurement_id, points = series(20.0)
    with pytest.raises(ValueError, match="can be stored"):
        await store.write([*points, Point(measurement_id, NOON + MINUTE, value)])
    assert await store.range(measurement_id, NOON, NOON + 10 * MINUTE) == []


async def test_only_mycodos_ids_and_times_with_a_zone_are_accepted(store, series):
    measurement_id, _ = series()
    for bad_id in ("", "temperature", '" or true or "', measurement_id.upper(), measurement_id + "\n"):
        with pytest.raises(ValueError, match="measurement ID"):
            await store.write([Point(bad_id, NOON, 1.0)])
        with pytest.raises(ValueError, match="measurement ID"):
            await store.range(bad_id, NOON, NOON + MINUTE)
        with pytest.raises(ValueError, match="measurement ID"):
            await store.last([measurement_id, bad_id])
        with pytest.raises(ValueError, match="measurement ID"):
            await store.delete(bad_id)
    naive = datetime(2026, 12, 1, 12, 0)
    with pytest.raises(ValueError, match="time zone"):
        await store.write([Point(measurement_id, naive, 1.0)])
    with pytest.raises(ValueError, match="time zone"):
        await store.range(measurement_id, naive, NOON)


@pytest.mark.parametrize("every", [timedelta(0), timedelta(milliseconds=500), timedelta(seconds=1.5)])
async def test_a_window_is_whole_seconds(store, series, every):
    measurement_id, _ = series()
    with pytest.raises(ValueError, match="whole number of seconds"):
        await store.aggregate(measurement_id, NOON, NOON + MINUTE, every, Function.MEAN)
