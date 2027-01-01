"""The drawing of a Gauge: its scale, its ranges, and where the needle points."""

import pytest

from mycodo.web import gauges
from mycodo.web.gauges import Range

WANTED = Range(20, 24, "green", "Wanted")
HOT = Range(24, None, "red", "Too warm")


@pytest.mark.parametrize(
    ("low", "high", "ranges", "usual", "value", "wanted"),
    [
        (10, 35, [], None, None, (10, 35)),
        # In a unit that counts the other way round
        (35, 10, [], None, None, (10, 35)),
        # Without ends: those of the ranges, then the usual ones for what's measured
        (None, None, [Range(None, 18, "blue"), Range(18, 30, "green")], (0, 50), 21, (18, 30)),
        (None, None, [HOT], (0, 50), 21, (0, 50)),
        (None, None, [], (0, 50), 21, (0, 50)),
        # Nothing known: round numbers with the value on them
        (None, None, [], None, 730, (0, 1000)),
        (None, None, [], None, -3, (-5, 0)),
        (None, None, [], None, None, (0, 100)),
        # One end is set
        (0, None, [], (0, 50), 21, (0, 50)),
        (60, None, [], (0, 50), 21, (60, 160)),
        (None, 40, [], (0, 50), 21, (0, 40)),
        # Never without a width
        (5, 5, [], None, 5, (5, 10)),
    ],
)
def test_where_a_scale_begins_and_ends(low, high, ranges, usual, value, wanted):
    found = gauges.scale(low, high, ranges, usual, value)
    assert found == pytest.approx(wanted)


def test_a_setpoint_is_marked_where_its_value_is():
    def mark(needle, **more):
        return gauges.draw(needle, 0, 100, [], 50, "50", "%", **more).mark

    # Straight up, across the scale
    x1, y1, x2, y2 = mark(True, setpoint=50)
    assert (x1, x2) == pytest.approx((100, 100)) and y2 < y1 < 100
    # One that isn't on the scale is at its end, and without one there's no mark
    assert mark(False, setpoint=300) == mark(False, setpoint=100)
    assert mark(True) is None


@pytest.mark.parametrize("ends", [(0, 100), (10, 35), (0, 0.3), (-5, 5), (950, 1050), (0, 5000), (1e-6, 3e-6)])
def test_numbers_on_a_scale_are_few_and_round(ends):
    found = gauges.steps(*ends)
    assert 4 <= len(found) <= 10 and found == sorted(found)
    assert ends[0] - 1e-12 <= found[0] and found[-1] <= ends[1] * (1 + 1e-9)
    assert all(len(f"{one:.6g}") <= 8 for one in found)


def test_a_needle_points_at_the_value():
    def drawn(value):
        return gauges.draw(True, 0, 50, [WANTED, HOT], value, "21.5", "°C", True, 1, 1)

    assert [drawn(value).angle for value in (0, 25, 50)] == pytest.approx([-120, 0, 120])
    # Off the scale: a little beyond its end, and no further
    assert drawn(80).angle == drawn(5000).angle == pytest.approx(124)
    assert drawn(-9).angle == pytest.approx(-124)
    assert drawn(None).angle is None and drawn(None).within is None
    # Where one range ends and the next begins it's the next
    assert (drawn(21).within, drawn(24).within, drawn(300).within, drawn(3).within) == (WANTED, HOT, HOT, None)
    assert [one.color for one in drawn(21).ranges] == ["green", "red"] and drawn(21).ticks


def test_an_arc_is_filled_up_to_the_value_in_its_color():
    def drawn(value, ranges=(WANTED, HOT)):
        return gauges.draw(False, 0, 50, ranges, value, "21.5", "°C", True, 1, 1)

    assert drawn(21).filled.color == "green" and drawn(48).filled.color == "red"
    assert drawn(3).filled.color == "" and drawn(21, ()).filled.color == ""
    assert drawn(None).filled is None
    assert [tick.text for tick in drawn(21).ticks] == ["0", "50"]
    # A range that's outside of the scale isn't drawn
    assert not drawn(21, [Range(60, 70, "red")]).ranges


def test_a_long_value_is_written_smaller():
    short = gauges.draw(False, 0, 1, [], 1, "1", "", True, 1, 1)
    long = gauges.draw(False, 0, 1, [], 1, "1,234,567.891", "", True, 1, 1)
    assert long.value_size < short.value_size
