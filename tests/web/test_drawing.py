"""A method as a drawing: what of it is drawn, over which stretch, and in which unit."""

import dataclasses
import datetime
import itertools
import math
import re
from zoneinfo import ZoneInfo

import pytest

from mycodo.expressions import ExpressionError
from mycodo.methods import (
    Bezier,
    Counted,
    Cycle,
    Does,
    End,
    Ends,
    How,
    Laid,
    Other,
    Point,
    Program,
    Repeat,
    Schedule,
    Sine,
    Step,
    Then,
)
from mycodo.text import lasts, tidy
from mycodo.web import drawing
from mycodo.web.drawing import Values, draw, ticks

BERLIN = ZoneInfo("Europe/Berlin")
NOON = datetime.datetime(2026, 6, 15, 12, tzinfo=BERLIN)
CELSIUS = Values(symbol="°C")
NAIVE = datetime.datetime(2026, 6, 15)
HOUR = datetime.timedelta(hours=1)


def clock(text):
    return datetime.time.fromisoformat(text)


def day(*points, **more):
    return Schedule(more.pop("cycle", Cycle.DAY), tuple(Point(value, time=clock(at)) for at, value in points), **more)


def data(svg):
    """What a drawing says of itself to the script."""
    return dict(re.findall(r'data-([a-z]+)="([^"]*)"', svg))


def line(svg):
    """The line's points in the drawing's own measure."""
    found = re.search(r'<path class="line" d="([^"]*)"', svg)[1]
    return [(float(x), float(y)) for x, y in re.findall(r"(-?[\d.]+)[ ,](-?[\d.]+)", found)]


def values(svg):
    """The line's points as they're read: seconds since the drawing's beginning, and the value."""
    is_at = {key: float(value) for key, value in data(svg).items() if re.fullmatch(r"-?[\d.]+", value)}
    wide, high = is_at["right"] - is_at["left"], is_at["bottom"] - is_at["top"]
    long, tall = is_at["to"] - is_at["from"], is_at["high"] - is_at["low"]
    return [
        ((x - is_at["left"]) / wide * long, is_at["low"] + (is_at["bottom"] - y) / high * tall) for x, y in line(svg)
    ]


def test_a_day_is_drawn_from_midnight_to_midnight_with_a_mark_at_now():
    drawn = draw(day(("08:00", 20), ("20:00", 15)), {}, NOON, CELSIUS)
    assert (drawn.now, drawn.problem, drawn.about) == ("20 °C", "", "")
    said = data(drawn.svg)
    assert float(said["from"]) == datetime.datetime(2026, 6, 15, tzinfo=BERLIN).timestamp()
    assert float(said["to"]) - float(said["from"]) == 86400
    found = values(drawn.svg)
    assert found[0] == pytest.approx((0, 15), abs=60) and found[-1] == pytest.approx((86400, 15), abs=60)
    assert any(at == pytest.approx(8 * 3600, abs=60) and value == pytest.approx(20, abs=0.05) for at, value in found)
    assert 'class="now"' in drawn.svg and 'aria-label="from 15 °C to 20 °C"' in drawn.svg
    # Nothing in it that the page's own rules would stop
    assert "style=" not in drawn.svg and "<script" not in drawn.svg


def test_the_day_the_clock_changes_is_as_long_as_it_is():
    spring = datetime.datetime(2026, 3, 29, 12, tzinfo=BERLIN)
    said = data(draw(day(("08:00", 20), ("20:00", 15)), {}, spring, CELSIUS).svg)
    assert float(said["to"]) - float(said["from"]) == 23 * 3600


@pytest.mark.parametrize(("span", "days"), [("day", 1), ("week", 7), ("month", 31), ("year", 366)])
def test_a_stretch_begins_today_and_is_as_long_as_it_says(span, days):
    # A value that's the same all day: a year of anything else is a field, which isn't read under the pointer
    said = data(draw(day(("08:00", 20)), {}, NOON, CELSIUS, span).svg)
    begin = datetime.datetime.fromtimestamp(float(said["from"]), BERLIN)
    end = datetime.datetime.fromtimestamp(float(said["to"]), BERLIN)
    assert begin.replace(tzinfo=None) == datetime.datetime(2026, 6, 15)
    assert end.replace(tzinfo=None) == datetime.datetime(2026, 6, 15) + datetime.timedelta(days=days)


def test_values_are_drawn_in_the_unit_theyre_shown_in():
    fahrenheit = Values(lambda value: value * 1.8 + 32, "°F")
    drawn = draw(day(("08:00", 20), ("20:00", 15)), {}, NOON, fahrenheit)
    assert drawn.now == "68 °F"
    assert max(value for _, value in values(drawn.svg)) == pytest.approx(68, abs=0.1)


def test_on_and_off_have_two_lines_and_no_numbers():
    drawn = draw(day(("08:00", True), ("20:00", False), on_off=True), {}, NOON, Values(on_off=True))
    assert drawn.now == "on" and data(drawn.svg)["values"] == "on-off"
    assert re.findall(r'class="up"[^>]*>([^<]*)', drawn.svg) == ["Off", "On"]


def test_a_cycle_that_counts_from_its_start_is_drawn_from_there():
    cycle = Schedule(Cycle.EVERY, (Point(1, after=0), Point(2, after=3600)), length=7200)
    drawn = draw(cycle, {}, NOON, Values())
    assert drawn.about and drawn.now == "" and 'class="now"' not in drawn.svg
    assert data(drawn.svg)["elapsed"] == "time"
    began = dataclasses.replace(cycle, start=NOON - datetime.timedelta(minutes=90))
    drawn = draw(began, {}, NOON, Values())
    assert drawn.now == "2" and not drawn.about


def test_one_that_runs_once_is_drawn_from_before_its_first_point_to_after_its_last():
    points = [
        Point(value, at=datetime.datetime(2026, 6, day_, 8), then=Then.LINE) for day_, value in ((10, 1), (20, 5))
    ]
    points[-1] = dataclasses.replace(points[-1], then=Then.STAY)
    drawn = draw(Schedule(Cycle.ONCE, tuple(points), end=End.LAST), {}, NOON, Values())
    said = data(drawn.svg)
    assert float(said["from"]) < datetime.datetime(2026, 6, 10, 8, tzinfo=BERLIN).timestamp()
    assert float(said["to"]) > datetime.datetime(2026, 6, 20, 8, tzinfo=BERLIN).timestamp()


def mash():
    steps = (
        Step("a", "Rest", 900, value=52),
        Step("b", "Heat", 600, value=52, does=Does.LINE),
        Step("c", "Long & <b>slow</b>", 3600, value=66, ends=Ends.USER),
    )
    return Program(steps)


def test_a_program_is_drawn_whole_with_its_steps_named():
    drawn = draw(mash(), {}, NOON, CELSIUS)
    assert drawn.about == "It lasts at least 1 h 25 min. 1 of its steps waits for you, which isn't drawn."
    assert re.findall(r'class="step-name"[^>]*>([^<]*)', drawn.svg) == [
        "Rest",
        "Heat",
        "Long &amp; &lt;b&gt;slow&lt;/b&gt;",
    ]
    said = data(drawn.svg)
    assert float(said["to"]) - float(said["from"]) == 5100 and said["elapsed"] == "time"
    found = values(drawn.svg)
    assert found[0][1] == pytest.approx(52, abs=0.1) and found[-1][1] == pytest.approx(66, abs=0.1)


def test_days_are_days_in_a_program_also_when_the_clock_changes():
    grow = Program((Step("a", "", 10, Counted.DAYS, value=1), Step("b", "", 20, Counted.DAYS, value=2)))
    drawn = draw(grow, {}, datetime.datetime(2026, 3, 20, 12, tzinfo=BERLIN), Values())
    said = data(drawn.svg)
    assert float(said["to"]) - float(said["from"]) == 30 * 86400 and said["elapsed"] == "days"
    assert "day 1" in drawn.svg and "It lasts 30 days." in drawn.about


def test_what_a_program_says_of_its_rounds():
    for more, about in [
        ({"repeat": Repeat.TIMES, "times": 3}, "It runs 3 times."),
        ({"repeat": Repeat.FOREVER}, "It repeats until it's stopped."),
        ({"repeat": Repeat.FOR, "lasts": 3600.0}, "It repeats until it has run for 1 h."),
    ]:
        assert about in draw(dataclasses.replace(mash(), **more), {}, NOON, CELSIUS).about


def test_what_cant_be_drawn_says_why():
    assert draw(Schedule(Cycle.DAY), {}, NOON, Values()).problem == "It has no points yet."
    assert draw(Program(()), {}, NOON, Values()).problem == "It has no steps yet."
    assert "no time" in draw(Program((Step("a", "", 0, value=1),)), {}, NOON, Values()).problem
    assert "too long" in draw(Program((Step("a", "", 1e12, value=1),)), {}, NOON, Values()).problem
    pump = Program((Step("a", "", 600, others=(("pump", True),)),), others=(Other("pump", "Pump", on_off=True),))
    assert draw(pump, {}, NOON, CELSIUS).problem.startswith("No line")


def test_a_year_of_days_and_a_year_of_a_fast_cycle_stay_small():
    days = draw(day(("08:00", 20), ("20:00", 15)), {}, NOON, CELSIUS, "year")
    assert 'class="area"' in days.svg and len(days.svg) < 100_000
    fast = Schedule(Cycle.EVERY, shape=Sine(1, 1, 0, 0), length=60, start=NOON)
    assert draw(fast, {}, NOON, Values(), "year").problem == drawing.TOO_MUCH
    assert draw(fast, {}, NOON, Values()).svg


def test_a_wave_isnt_drawn_as_a_slower_one():
    daily = Schedule(Cycle.DAY, shape=Sine(5, 1, 0, 20))
    # A month of days is a line with each day's highest and lowest in it
    found = values(draw(daily, {}, NOON, CELSIUS, "month").svg)
    for number in range(31):
        that_day = [value for at, value in found if number * 86400 <= at < (number + 1) * 86400]
        assert max(that_day) > 24.8 and min(that_day) < 15.2, number
    # A year of them is the field between the two, from its first day to its last
    svg = draw(daily, {}, NOON, CELSIUS, "year").svg
    assert 'class="line"' not in svg and 'aria-label="from 15 °C to 25 °C"' in svg
    area = re.search(r'<path class="area" d="([^"]*)"', svg)[1]
    heights = {round(float(y)) for y in re.findall(r" (-?[\d.]+)", area)}
    assert max(heights) - min(heights) > 200
    assert not [y for y in heights if min(heights) + 25 < y < max(heights) - 25]
    # So is one with many waves in its cycle, and one that a program's step follows
    many = Schedule(Cycle.DAY, shape=Sine(5, 200, 0, 20))
    assert 'class="area"' in draw(many, {}, NOON, CELSIUS).svg
    grow = Program((Step("a", "", 100, Counted.DAYS, does=Does.FOLLOW, schedule="daily"),))
    assert 'class="area"' in draw(grow, {"daily": daily}, NOON, CELSIUS).svg


def test_values_that_differ_by_what_calculating_loses_are_one():
    low, high = 20.0, 20.000000000000004
    assert ticks(low, high) == ticks(20.0, 20.0)
    assert draw(day(("08:00", low), ("20:00", high)), {}, NOON, CELSIUS, small=True).svg


def test_what_is_laid_over_it_is_drawn_with_it():
    half = day(("00:00", 50))
    scaled = day(("08:00", 20), ("20:00", 10), laid=(Laid(How.TIMES, "half"),))
    drawn = draw(scaled, {"half": half}, NOON, CELSIUS)
    assert drawn.now == "10 °C" and 'aria-label="from 5 °C to 10 °C"' in drawn.svg


def test_a_small_one_is_only_its_line():
    drawn = draw(day(("08:00", 20), ("20:00", 15)), {}, NOON, CELSIUS, small=True)
    assert "<text" not in drawn.svg and 'class="now"' not in drawn.svg and "data-" not in drawn.svg
    assert 'class="line"' in drawn.svg
    # A jump in a Bezier curve, and a value that's the same all day
    assert draw(Schedule(Cycle.DAY, shape=Bezier(0, 0, 0, 1, 2, 2, 4, 3, 1)), {}, NOON, Values(), small=True).svg
    assert draw(day(("08:00", 20)), {}, NOON, CELSIUS, small=True).svg


def test_labels_along_the_bottom_dont_run_into_each_other():
    for number in range(28):
        now = NOON + datetime.timedelta(days=number)
        for span in ("", *drawing.SPANS):
            svg = draw(day(("08:00", 20), ("20:00", 15)), {}, now, CELSIUS, span).svg
            ends = 0.0
            for side, x, text in re.findall(r'class="along([^"]*)" x="([\d.]+)"[^>]*>([^<]*)', svg):
                wide = 6 * len(text)
                left = float(x) - {" first": 0, " last": wide}.get(side, wide / 2)
                assert left >= ends, (now, span, text)
                ends = left + wide


def test_numbers_and_lengths_in_words():
    assert [tidy(one) for one in (0, 20.0, 0.12342, 1234.4, -5.5, 1e-7)] == [
        "0",
        "20",
        "0.1234",
        "1234",
        "-5.5",
        "0.0000001",
    ]
    assert [lasts(one) for one in (0, 90, 5400, 91 * 86400, 86400, 2551392)] == [
        "0 s", "1 min 30 s", "1 h 30 min", "91 days", "1 day", "29 days 12 h 43 min",
    ]  # fmt: skip
    assert ticks(15, 20) == [14, 16, 18, 20] or len(ticks(15, 20)) >= 4
    for low, high in ((15, 20), (0, 0), (-3, 1e6), (0.001, 0.0011), (5, 5)):
        found = ticks(low, high)
        assert found[0] <= low and found[-1] >= high and 2 <= len(found) <= 8, (low, high)


def test_a_schedule_with_a_program_over_it_is_drawn_from_the_stretchs_beginning():
    rises = Program(
        id="rises",
        steps=(
            Step("a", length=10, counted=Counted.DAYS, does=Does.LINE, value=50.0),
            Step("b", length=1, counted=Counted.DAYS, value=100.0),
        ),
        end=End.LAST,
    )
    lamp = day(("00:00", 40), id="lamp", laid=(Laid(How.TIMES, "rises"),))
    drawn = draw(lamp, {"rises": rises}, NOON, Values(), "month")
    found = values(drawn.svg)
    assert (found[0][1], found[-1][1]) == (pytest.approx(20, abs=0.05), pytest.approx(40, abs=0.05))
    # Half way after five days
    near = min(found, key=lambda one: abs(one[0] - 5 * 86400))
    assert near[1] == pytest.approx(30, abs=0.3)
    # Now depends on when it's activated, so there's none
    assert drawn.now == "" and 'class="now"' not in drawn.svg
    assert "beginning of what's shown" in drawn.about and drawn.stretches
    # A cycle without a start, two deep, is the same
    slow = Schedule(Cycle.EVERY, (Point(1.0), Point(2.0, after=3600)), length=7200, id="slow")
    over = day(("00:00", 40), id="over", laid=(Laid(How.PLUS, "slow"),))
    deep = day(("00:00", 40), laid=(Laid(How.PLUS, "over"),))
    assert "beginning of what's shown" in draw(deep, {"over": over, "slow": slow}, NOON, Values()).about


def test_the_steps_of_what_is_laid_over_it_are_all_drawn():
    # Every ten minutes, over a day: 240 looks alone would miss most of what's between
    steps = tuple(Step(f"s{index}", length=600, value=float(100 * (index % 2))) for index in range(2))
    blinks = Program(id="blinks", steps=steps, repeat=Repeat.FOREVER)
    lamp = day(("00:00", 10), laid=(Laid(How.TIMES, "blinks"),))
    found = values(draw(lamp, {"blinks": blinks}, NOON, Values()).svg)
    turns = [round(one[0] / 60) for one, other in itertools.pairwise(found) if abs(one[1] - other[1]) > 5]
    assert len(turns) == 143 and all(abs(turn - 10 * number) <= 1 for number, turn in enumerate(turns, start=1))
    # Over a week it's a field between the two, and over a year it's too much
    week = draw(lamp, {"blinks": blinks}, NOON, Values(), "week").svg
    assert 'class="area"' in week and 'aria-label="from 0 to 10"' in week
    assert draw(lamp, {"blinks": blinks}, NOON, Values(), "year").problem == drawing.TOO_MUCH


def test_a_program_that_holds_schedules_says_when_it_is_drawn_to_begin():
    lights = day(("06:00", 20), ("20:00", 15), id="lights")
    grow = Program(steps=(Step("a", length=3, counted=Counted.DAYS, does=Does.FOLLOW, schedule="lights"),))
    assert "as if it began at midnight today" in draw(grow, {"lights": lights}, NOON, CELSIUS).about
    alone = Program(steps=(Step("a", length=3, counted=Counted.DAYS, value=1.0),))
    assert "midnight" not in draw(alone, {}, NOON, CELSIUS).about


def test_a_unit_that_is_not_linear_has_its_lines_bent_and_one_that_falls_its_edges_the_right_way():
    ramp = Schedule(Cycle.ONCE, (Point(1.0, Then.LINE, at=NAIVE), Point(100.0, at=NAIVE + 10 * HOUR)), end=End.LAST)
    curved = Values(lambda value: 100 / value, linear=False)
    found = values(draw(ramp, {}, NOON, curved).svg)
    # Half way it's 50.5, which is 1.98 there, and not half way between 100 and 1
    middle = found[len(found) // 2]
    assert middle[1] < 5
    fast = Schedule(Cycle.EVERY, shape=Sine(40.0, 1.0, 0.0, 50.0), length=60, start=NOON)
    drawn = draw(fast, {}, NOON, curved, "day").svg
    assert 'class="area"' in drawn
    low, high = (float(text) for text in re.search(r'aria-label="from ([\d.]+) to ([\d.]+)"', drawn).groups())
    assert (low, high) == (pytest.approx(100 / 90, rel=0.02), pytest.approx(10, rel=0.02))


def test_what_cannot_be_drawn_says_so_and_does_not_raise():
    def none(value):
        raise ExpressionError("no logarithm of 0")

    assert "can't be shown in dB" in draw(day(("08:00", 0)), {}, NOON, Values(none, "dB", linear=False)).problem
    huge = Program(steps=(Step("a", length=1e300, value=1.0),))
    for method in (
        Schedule(Cycle.EVERY, (Point(1.0),), length=1e12, start=NOON),
        Schedule(Cycle.ONCE, (Point(1.0, at=datetime.datetime(1, 1, 1)), Point(1.0, at=NAIVE))),
        dataclasses.replace(huge, steps=huge.steps * 3),
        Program(steps=(Step("a", length=math.inf, value=1.0),)),
    ):
        drawn = draw(method, {}, NOON, CELSIUS)
        assert drawn.problem and not drawn.svg
    assert lasts(math.inf) == lasts(math.nan) == lasts(1e300) == "more than 30,000 years"


def test_a_small_drawing_is_kept_for_the_day():
    drawing._small.cache_clear()
    for hour in (1, 14, 23):
        assert drawing.draw_small(day(("08:00", 20)), {}, NOON.replace(hour=hour)).svg
    assert drawing._small.cache_info().misses == 1
    # Another day, another value or another method it holds is drawn again
    drawing.draw_small(day(("08:00", 20)), {}, NOON + 24 * HOUR)
    drawing.draw_small(day(("08:00", 21)), {}, NOON)
    drawing.draw_small(day(("08:00", 20)), {"b": day(("08:00", 1), id="b")}, NOON)
    assert drawing._small.cache_info().misses == 4
