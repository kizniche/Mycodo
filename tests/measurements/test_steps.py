"""Reading a measurement stored only when it changes: from its last point, and windows made from how long
each value held."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.measurements import Function, MemoryStore, Point, read_values
from mycodo.measurements.steps import held

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
ID = str(uuid.uuid4())


@pytest.fixture
def anyio_backend():
    return "asyncio"


def at(minutes, value):
    return Point(ID, NOON + minutes * MINUTE, value)


def test_a_window_is_made_from_how_long_each_value_held():
    # Off from before noon, on at 12:03, off at 12:09: windows of 10 minutes from noon
    points = [at(3, 1.0), at(9, 0.0)]
    made = held(ID, at(-60, 0.0), points, NOON, NOON + 30 * MINUTE, 10 * MINUTE, Function.MEAN)
    # On for 6 of the first 10 minutes, then off: windows with no point in them still have a value
    assert [(point.time, point.value) for point in made] == [
        (NOON + 10 * MINUTE, 0.6),
        (NOON + 20 * MINUTE, 0.0),
        (NOON + 30 * MINUTE, 0.0),
    ]
    for function, expected in (
        (Function.MIN, [0.0, 0.0]),
        (Function.MAX, [1.0, 0.0]),
        (Function.FIRST, [0.0, 0.0]),
        (Function.LAST, [0.0, 0.0]),
        # Count and sum are of the points stored in the window, as the store's: none in the second
        (Function.COUNT, [2.0]),
        (Function.SUM, [1.0]),
    ):
        made = held(ID, at(-60, 0.0), points, NOON, NOON + 20 * MINUTE, 10 * MINUTE, function)
        assert [point.value for point in made] == expected, function
    # Windows start at whole multiples since 1970 and are cut off at the start and the end: on from
    # 12:03 (the point before the span), off at 12:09
    made = held(ID, at(3, 1.0), [at(9, 0.0)], NOON + 5 * MINUTE, NOON + 12 * MINUTE, 10 * MINUTE, Function.MEAN)
    assert [(point.time, point.value) for point in made] == [(NOON + 10 * MINUTE, 0.8), (NOON + 12 * MINUTE, 0.0)]
    # Without a point before the span, nothing is known until the first one: the window is made from then
    made = held(ID, None, [at(9, 0.0)], NOON + 5 * MINUTE, NOON + 10 * MINUTE, 10 * MINUTE, Function.MEAN)
    assert [(point.time, point.value) for point in made] == [(NOON + 10 * MINUTE, 0.0)]
    # Nothing known at all: no windows
    assert held(ID, None, [], NOON, NOON + 20 * MINUTE, 10 * MINUTE, Function.MEAN) == []


async def test_values_start_from_the_last_point_before_the_span():
    store = MemoryStore()
    await store.write([at(-120, 1.0), at(-30, 0.0), at(5, 1.0)])
    # Stored every period: what's in the span, as before
    assert await read_values(store, ID, NOON, NOON + 10 * MINUTE) == [at(5, 1.0)]
    # Stored when it changes: what it was at the start comes first, with its own time
    assert await read_values(store, ID, NOON, NOON + 10 * MINUTE, on_change=True) == [at(-30, 0.0), at(5, 1.0)]
    assert await read_values(store, ID, NOON, NOON + 10 * MINUTE, on_change=True, limit=1) == [at(-30, 0.0)]
    # A switch that stayed as it was all day still has a value for the last hour
    assert await read_values(store, ID, NOON + 60 * MINUTE, NOON + 120 * MINUTE, on_change=True) == [at(5, 1.0)]
    windows = await read_values(store, ID, NOON, NOON + 10 * MINUTE, every=10 * MINUTE, on_change=True)
    assert [(point.time, point.value) for point in windows] == [(NOON + 10 * MINUTE, 0.5)]
    # Stored every period, the store's own windows: the mean of the points in it
    windows = await read_values(store, ID, NOON, NOON + 10 * MINUTE, every=10 * MINUTE)
    assert [point.value for point in windows] == [1.0]


def test_a_time_not_known_counts_in_no_window():
    # A pump on at 12:00, not known from 12:30 (a daemon that ended without stopping), off at 13:00
    points = [at(0, 1.0), at(30, -1.0), at(60, 0.0)]
    for function, expected in (
        (Function.MEAN, [1.0, 0.0]),
        (Function.MIN, [1.0, 0.0]),
        (Function.LAST, [1.0, 0.0]),
        (Function.COUNT, [1.0, 1.0]),
    ):
        made = held(ID, None, points, NOON, NOON + 90 * MINUTE, 60 * MINUTE, function)
        assert [point.value for point in made] == expected, function
    # A PWM channel at 80 % for 50 minutes, then not known: 80 over the time that's known
    made = held(ID, at(-10, 80.0), [at(50, -1.0)], NOON, NOON + 60 * MINUTE, 60 * MINUTE, Function.MEAN)
    assert [point.value for point in made] == [80.0]
    # Not known from before the span and since: no window
    assert held(ID, at(-10, -1.0), [], NOON, NOON + 60 * MINUTE, 60 * MINUTE, Function.MEAN) == []
