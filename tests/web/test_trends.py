"""The small drawing of a Control widget."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.web.trends import Known, Trends, draw

NOW = datetime(2026, 12, 31, 12, tzinfo=UTC)
MS = NOW.timestamp() * 1000


def pairs(*values):
    """Values so many seconds ago."""
    return [[MS - ago * 1000, value] for ago, value in values]


def places(path):
    """The points of a path, a list for each part."""
    parts = path.replace("Z", "").split("M")[1:]
    return [[tuple(float(one) for one in point.split()) for point in part.split("L")] for part in parts]


def test_its_measured_line_and_whats_close_enough():
    known = Known(MS, pairs((100, 20), (50, 22), (0, 24)), pairs((100, 24), (0, 24)), "°C", 1, 1)
    found = draw(known, 100, NOW)
    ((begins, middle, ends),) = places(found.measured)
    assert (begins[0], middle[0], ends[0]) == (0, 500, 1000) and begins[1] > middle[1] > ends[1]
    ((left, right),) = places(found.setpoint)
    assert left[1] == right[1] == ends[1]
    ((*_,),) = places(found.near)
    heights = sorted({y for _, y in places(found.near)[0]})
    assert heights[0] < ends[1] < heights[1] and all(0 <= y <= 100 for y in heights)
    assert (found.low, found.high) == ("20", "24")


def test_a_gap_isnt_drawn_and_a_value_alone_is_a_dot():
    found = draw(Known(MS, pairs((90, 20), (80, 21), (60, None), (40, 22)), [], ""), 100, NOW)
    first, alone = places(found.measured)
    assert len(first) == 2 and len(alone) == 2 and alone[0] == alone[1]
    assert found.setpoint == found.near == ""


def test_what_only_trembles_is_no_mountain():
    found = draw(Known(MS, pairs((90, 20.0), (50, 20.02), (10, 20.0)), [], ""), 100, NOW)
    heights = [y for _, y in places(found.measured)[0]]
    assert max(heights) - min(heights) < 10


def test_the_newest_is_there_before_its_stored():
    known = Known(MS, pairs((90, 20), (50, 21)), [], "")
    newest = (NOW - timedelta(seconds=10), 25.0)
    assert len(places(draw(known, 100, NOW, newest).measured)[0]) == 3 and draw(known, 100, NOW, newest).high == "25"
    # One that's stored already, or from before the time that's shown
    for old in (50, 500):
        assert draw(known, 100, NOW, (NOW - timedelta(seconds=old), 25.0)).high == "21"
    # What was read a while ago moves on
    assert draw(known, 100, NOW + timedelta(seconds=45)).low == "21"
    assert draw(known, 100, NOW + timedelta(seconds=600)).measured == ""


@pytest.mark.parametrize("value", [0.0, -5.0, 1e9])
def test_one_value_all_the_time(value):
    ((left, right),) = places(draw(Known(MS, pairs((100, value), (0, value)), [], ""), 100, NOW).measured)
    assert left == (0, 50) and right == (1000, 50)


def test_its_read_once_for_all_who_ask():
    asyncio.run(asked_together())


async def asked_together():
    at, read = 0.0, 0
    trends = Trends(clock=lambda: at)

    async def how():
        nonlocal read
        read += 1
        await asyncio.sleep(0)
        if read == 3:
            raise RuntimeError("gone")
        return Known(MS, [], [], str(read))

    assert trends.last(("a",)) is None
    both = await asyncio.gather(*(trends.of(("a",), 1800, how) for _ in range(2)))
    assert read == 1 and both[0] is both[1] is trends.last(("a",))
    at = 14.0
    assert (await trends.of(("a",), 1800, how)).symbol == "1"
    at = 16.0
    assert (await trends.of(("a",), 1800, how)).symbol == "2"
    # What was read before is still there after an error, and the next one reads again
    at = 100.0
    with pytest.raises(RuntimeError):
        await trends.of(("a",), 1800, how)
    assert trends.last(("a",)).symbol == "2" and (await trends.of(("a",), 1800, how)).symbol == "4"
