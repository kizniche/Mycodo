"""A schedule's values: against Mycodo 8's own numbers, across the end of each cycle, and on days the clock changes."""

import datetime
from zoneinfo import ZoneInfo

import pytest

from mycodo.methods import (
    LAST_DAY,
    Bezier,
    Cycle,
    End,
    Is,
    MethodError,
    Point,
    Schedule,
    Sine,
    Then,
    check,
    curve,
    value,
)
from mycodo.methods.schedule import moment

UTC = datetime.UTC
BERLIN = ZoneInfo("Europe/Berlin")
NEW_YORK = ZoneInfo("America/New_York")
LINE = Then.LINE


def clock(text: str) -> datetime.time:
    return datetime.time.fromisoformat(text)


def at(text: str, zone: datetime.tzinfo = UTC) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text).replace(tzinfo=zone)


def utc(text: str) -> datetime.datetime:
    return at(text, UTC)


def given(schedule: Schedule, when: datetime.datetime, **more: object) -> object:
    """The number, the switch, or what else it is in place of one."""
    check(schedule)
    answer = value(schedule, when, **more)  # type: ignore[arg-type]
    return answer.value if answer.what is Is.VALUE else answer.what


# Mycodo 8's daily method with the spans 00:00 to 08:00 at 18, 08:00 to 12:00 from 18 to 25, 12:00 to
# 20:00 at 25, and 20:00 to 23:59:59 from 25 to 18, as points.
DAILY = Schedule(
    Cycle.DAY,
    (
        Point(18, time=clock("00:00")),
        Point(18, LINE, time=clock("08:00")),
        Point(25, time=clock("12:00")),
        Point(25, LINE, time=clock("20:00")),
        Point(18, time=clock("23:59:59")),
    ),
)


@pytest.mark.parametrize(
    ("time", "mycodo_8"),
    [
        ("04:10:07", 18.0),
        ("09:17:23", 20.25701388888889),
        ("15:00:01", 25.0),
        ("22:41:13", 20.297520661157023),
    ],
)
def test_a_day_gives_what_mycodo_8s_daily_method_gives(time, mycodo_8):
    # The numbers are from Mycodo 8's own code (mycodo/utils/method.py on 8.x), run on these spans
    assert given(DAILY, at(f"2026-06-15 {time}", BERLIN)) == pytest.approx(mycodo_8, abs=1e-12)


# Mycodo 8's date method with the spans 1 March 06:00 to 3 March 18:00 from 20 to 30, and 5 March 00:00
# to 6 March 00:00 from 30 to 10. The gap between them is a point that says "nothing from here".
DATES = Schedule(
    Cycle.ONCE,
    (
        Point(20, LINE, at=datetime.datetime(2026, 3, 1, 6)),
        Point(30, at=datetime.datetime(2026, 3, 3, 18)),
        Point(None, at=datetime.datetime(2026, 3, 3, 18)),
        Point(30, LINE, at=datetime.datetime(2026, 3, 5)),
        Point(10, at=datetime.datetime(2026, 3, 6)),
    ),
)


@pytest.mark.parametrize(
    ("when", "mycodo_8"),
    [
        ("2026-03-02 11:11:11", 24.864398148148148),
        ("2026-03-04 12:00:00", Is.NOTHING),
        ("2026-03-05 07:30:10", 23.747685185185183),
        ("2026-03-07 00:00:00", Is.FINISHED),
    ],
)
def test_once_gives_what_mycodo_8s_date_method_gives(when, mycodo_8):
    # Where Mycodo 8 gives no setpoint, this says which: a gap, or that it's over
    result = given(DATES, at(when, BERLIN))
    assert result == (pytest.approx(mycodo_8, abs=1e-12) if isinstance(mycodo_8, float) else mycodo_8)


@pytest.mark.parametrize(
    ("shape", "time", "mycodo_8"),
    [
        (Sine(4, 1, 120, 22), "04:10:07", 18.627528712652072),
        (Sine(4, 1, 120, 22), "09:17:23", 23.325077093782717),
        (Sine(4, 1, 120, 22), "15:00:01", 25.86362800753135),
        (Sine(4, 1, 120, 22), "22:41:13", 19.41261903757522),
        (Sine(2.5, 3, 45, 60), "04:10:07", 61.98570523194575),
        (Sine(2.5, 3, 45, 60), "09:17:23", 57.56444343504906),
        (Sine(2.5, 3, 45, 60), "15:00:01", 59.999454584613076),
        (Sine(2.5, 3, 45, 60), "22:41:13", 60.60850853185056),
    ],
)
def test_a_sine_over_a_day_gives_what_mycodo_8s_gives(shape, time, mycodo_8):
    schedule = Schedule(Cycle.DAY, shape=shape)
    assert given(schedule, at(f"2026-06-15 {time}", BERLIN)) == pytest.approx(mycodo_8, abs=1e-12)


def test_at_each_point_it_gives_that_points_value_and_before_a_jump_the_one_before():
    schedule = Schedule(
        Cycle.DAY,
        (Point(10, time=clock("06:00")), Point(20, LINE, time=clock("12:00")), Point(40, time=clock("18:00"))),
    )
    assert given(schedule, utc("2026-06-15 06:00")) == 10
    assert given(schedule, utc("2026-06-15 12:00")) == 20
    assert given(schedule, utc("2026-06-15 18:00")) == 40
    # 12:00 is a jump from 10 to 20, and the line arrives at 18:00
    assert given(schedule, utc("2026-06-15 12:00"), before=True) == 10
    assert given(schedule, utc("2026-06-15 18:00"), before=True) == 40
    assert given(schedule, utc("2026-06-15 15:00")) == 30


def test_two_points_at_one_place_are_a_jump_and_the_later_one_counts():
    schedule = Schedule(
        Cycle.DAY,
        (Point(10, time=clock("00:00")), Point(20, time=clock("12:00")), Point(30, time=clock("12:00"))),
    )
    assert given(schedule, utc("2026-06-15 11:59:59")) == 10
    assert given(schedule, utc("2026-06-15 12:00")) == 30
    assert given(schedule, utc("2026-06-15 12:00"), before=True) == 10


def test_a_day_carries_its_value_over_midnight():
    schedule = Schedule(Cycle.DAY, (Point(10, time=clock("06:00")), Point(20, LINE, time=clock("22:00"))))
    # Nothing is listed at 00:00: the line from 22:00 goes on to 06:00 the next day
    assert given(schedule, utc("2026-06-15 23:00")) == pytest.approx(18.75)
    assert given(schedule, utc("2026-06-16 02:00")) == pytest.approx(15)
    assert given(schedule, utc("2026-06-16 06:00")) == 10


def test_a_week_of_on_and_off_from_one_schedule():
    points = tuple(
        point
        for weekday in range(5)
        for point in (
            Point(True, weekday=weekday, time=clock("08:00")),
            Point(False, weekday=weekday, time=clock("18:00")),
        )
    )
    for begins in (0, 6):
        week = Schedule(Cycle.WEEK, points, on_off=True, week_begins=begins)
        # 15 June 2026 is a Monday. Over the weekend it stays at what Friday 18:00 said.
        assert given(week, utc("2026-06-13 12:00")) is False
        assert given(week, utc("2026-06-14 23:59")) is False
        assert given(week, utc("2026-06-15 07:59")) is False
        assert given(week, utc("2026-06-15 08:00")) is True
        assert given(week, utc("2026-06-15 18:00")) is False
        assert given(week, utc("2026-06-19 12:00")) is True


def test_a_month_goes_from_its_last_point_to_the_first_of_the_next():
    month = Schedule(Cycle.MONTH, (Point(10, LINE, day=1), Point(40, LINE, day=31, time=clock("12:00"))))
    # April has no 31st: the point stands on the 30th
    assert given(month, at("2026-04-30 12:00", BERLIN)) == 40
    assert given(month, at("2026-04-15 18:00", BERLIN)) == pytest.approx(25)
    assert given(month, at("2026-04-30 18:00", BERLIN)) == pytest.approx(25)
    assert given(month, at("2026-05-01 00:00", BERLIN)) == 10
    assert given(month, at("2026-05-31 12:00", BERLIN)) == 40


def test_a_months_last_day_in_each_length_of_month():
    month = Schedule(Cycle.MONTH, (Point(1, day=1), Point(2, day=LAST_DAY)))
    for last in ("2026-02-28", "2028-02-29", "2026-04-30", "2026-12-31"):
        day = datetime.date.fromisoformat(last)
        before = datetime.datetime.combine(day - datetime.timedelta(days=1), clock("23:59"), tzinfo=UTC)
        assert given(month, before) == 1
        assert given(month, datetime.datetime.combine(day, clock("00:00"), tzinfo=UTC)) == 2


def test_a_day_the_month_doesnt_have_doesnt_pass_its_neighbor():
    month = Schedule(
        Cycle.MONTH,
        (Point(0, day=1), Point(1, day=29, time=clock("20:00")), Point(2, day=30, time=clock("06:00"))),
    )
    # In February both stand on the 28th, where 06:00 would come before 20:00. They stay in the order
    # they're listed: the second is put at the first one's place.
    assert given(month, utc("2026-02-28 12:00")) == 0
    assert given(month, utc("2026-02-28 20:00")) == 2
    assert given(month, utc("2026-02-28 20:00"), before=True) == 0
    assert given(month, utc("2026-03-29 20:00")) == 1
    assert given(month, utc("2026-03-30 06:00")) == 2


def test_a_year_goes_from_december_to_january():
    year = Schedule(Cycle.YEAR, (Point(26, LINE, month=6, day=21), Point(16, LINE, month=12, day=21)))
    assert given(year, utc("2026-12-21 00:00")) == 16
    # 91 of the 182 days from 21 December to 21 June
    assert given(year, utc("2027-03-22 00:00")) == pytest.approx(21)
    assert given(year, utc("2027-06-21 00:00")) == 26


def test_the_29th_of_february_in_a_year_without_one():
    year = Schedule(Cycle.YEAR, (Point(5, month=2, day=29, time=clock("12:00")), Point(7, month=3, day=1)))
    assert given(year, utc("2026-02-28 11:59")) == 7
    assert given(year, utc("2026-02-28 12:00")) == 5
    assert given(year, utc("2028-02-28 12:00")) == 7
    assert given(year, utc("2028-02-29 12:00")) == 5


def test_a_time_the_clock_skips_stands_at_the_moment_it_jumps():
    assert moment(BERLIN, datetime.date(2026, 3, 29), clock("02:30")) == utc("2026-03-29 01:00")
    assert moment(NEW_YORK, datetime.date(2026, 3, 8), clock("02:30")) == utc("2026-03-08 07:00")
    day = Schedule(Cycle.DAY, (Point(0, time=clock("00:00")), Point(1, time=clock("02:30"))))
    assert given(day, utc("2026-03-29 00:59:59").astimezone(BERLIN)) == 0
    assert given(day, utc("2026-03-29 01:00:00").astimezone(BERLIN)) == 1


def test_a_time_that_comes_twice_stands_at_the_first():
    assert moment(BERLIN, datetime.date(2026, 10, 25), clock("02:30")) == utc("2026-10-25 00:30")
    assert moment(NEW_YORK, datetime.date(2026, 11, 1), clock("01:30")) == utc("2026-11-01 05:30")
    day = Schedule(Cycle.DAY, (Point(0, time=clock("00:00")), Point(1, time=clock("02:30"))))
    assert given(day, utc("2026-10-25 00:29:59").astimezone(BERLIN)) == 0
    assert given(day, utc("2026-10-25 00:30:00").astimezone(BERLIN)) == 1
    assert given(day, utc("2026-10-25 01:30:00").astimezone(BERLIN)) == 1


def test_a_line_goes_by_real_time_on_days_of_23_and_25_hours():
    day = Schedule(Cycle.DAY, (Point(0, LINE, time=clock("00:00")), Point(50, time=clock("06:00"))))
    # 29 March in Berlin: 00:00 to 06:00 is five hours, and 04:00 is three hours in
    assert given(day, at("2026-03-29 04:00", BERLIN)) == pytest.approx(30)
    # 25 October: seven hours. 02:30 comes twice, two and a half and three and a half hours in.
    assert given(day, utc("2026-10-25 00:30").astimezone(BERLIN)) == pytest.approx(50 * 2.5 / 7)
    assert given(day, utc("2026-10-25 01:30").astimezone(BERLIN)) == pytest.approx(25)
    # An ordinary day
    assert given(day, at("2026-06-15 03:00", BERLIN)) == pytest.approx(25)


def test_a_cycle_of_any_length_doesnt_notice_a_clock_change():
    every = Schedule(
        Cycle.EVERY,
        (Point(1, after=0), Point(2, after=43200)),
        length=86400,
        start=at("2026-03-28 00:00", BERLIN),
    )
    day = Schedule(Cycle.DAY, (Point(1, time=clock("00:00")), Point(2, time=clock("12:00"))))
    # After the clock went forward its turns begin at 01:00, and its 12 hours are over at 13:00
    assert given(every, at("2026-03-29 12:30", BERLIN)) == 1
    assert given(day, at("2026-03-29 12:30", BERLIN)) == 2
    assert given(every, at("2026-03-29 13:00", BERLIN)) == 2
    assert given(every, at("2026-03-30 00:30", BERLIN)) == 2
    assert given(every, at("2026-03-30 01:00", BERLIN)) == 1


def test_a_cycle_of_22_hours_from_the_start_of_what_reads_it():
    every = Schedule(Cycle.EVERY, (Point(True, after=0), Point(False, after=16 * 3600)), on_off=True, length=22 * 3600)
    assert value(every, utc("2026-06-15 00:00")).what is Is.NOT_STARTED
    start = utc("2026-06-15 06:00")
    assert given(every, utc("2026-06-15 06:00"), start=start) is True
    assert given(every, utc("2026-06-15 22:00"), start=start) is False
    assert given(every, utc("2026-06-16 04:00"), start=start) is True
    assert given(every, utc("2026-06-16 20:00"), start=start) is False
    # Before the start it's the same pattern, counted backwards
    assert given(every, utc("2026-06-15 05:59"), start=start) is False
    assert given(every, utc("2026-06-14 08:00"), start=start) is True


def test_once_before_it_begins_and_each_way_it_can_end():
    points = (Point(20, LINE, at=datetime.datetime(2026, 3, 1, 6)), Point(30, at=datetime.datetime(2026, 3, 3, 18)))
    last = utc("2026-03-03 18:00")
    assert given(Schedule(Cycle.ONCE, points), utc("2026-02-01 00:00")) == 20
    finished = value(Schedule(Cycle.ONCE, points), utc("2026-03-03 18:00"))
    assert (finished.what, finished.finishes) == (Is.FINISHED, last)
    assert value(Schedule(Cycle.ONCE, points), utc("2026-03-03 18:00"), before=True).value == pytest.approx(30)
    assert given(Schedule(Cycle.ONCE, points, end=End.LAST), utc("2027-01-01 00:00")) == 30
    assert given(Schedule(Cycle.ONCE, points, end=End.VALUE, end_value=15), utc("2027-01-01 00:00")) == 15
    assert value(Schedule(Cycle.ONCE, points), utc("2026-03-02 00:00")).finishes == last


def test_what_an_answer_says_beside_the_value():
    schedule = Schedule(
        Cycle.DAY,
        (Point(10, time=clock("06:00")), Point(20, LINE, time=clock("12:00")), Point(40, time=clock("18:00"))),
    )
    staying = value(schedule, utc("2026-06-15 08:00"))
    assert (staying.moving, staying.next_change) == (False, utc("2026-06-15 12:00"))
    along = value(schedule, utc("2026-06-15 13:00"))
    assert (along.moving, along.next_change) == (True, utc("2026-06-15 18:00"))
    overnight = value(schedule, utc("2026-06-15 20:00"))
    assert (overnight.moving, overnight.next_change) == (False, utc("2026-06-16 06:00"))


def test_without_points_it_has_no_value_and_says_why():
    empty = Schedule(Cycle.DAY)
    check(empty)
    answer = value(empty, utc("2026-06-15 00:00"))
    assert (answer.what, answer.why) == (Is.NO_VALUE, "It has no points yet")


def test_a_time_without_its_zone_is_refused():
    with pytest.raises(ValueError, match="zone"):
        value(DAILY, datetime.datetime(2026, 6, 15))


def test_a_sine_over_the_moons_cycle():
    moon = Schedule(Cycle.EVERY, shape=Sine(50, 1, 0, 50), length=29.53 * 86400, start=utc("2026-01-03 10:03"))
    quarter = datetime.timedelta(seconds=29.53 * 86400 / 4)
    assert given(moon, utc("2026-01-03 10:03")) == pytest.approx(50)
    assert given(moon, utc("2026-01-03 10:03") + quarter) == pytest.approx(100)
    assert given(moon, utc("2026-01-03 10:03") + 2 * quarter) == pytest.approx(50)
    assert given(moon, utc("2026-01-03 10:03") + 7 * quarter) == pytest.approx(0)


def test_a_shape_over_a_week_and_a_month_goes_by_the_cycles_real_length():
    wave = Sine(1, 1, 0, 0)
    # A quarter of a week from Monday 15 June, and from Sunday 14 June when the week begins then
    assert given(Schedule(Cycle.WEEK, shape=wave), utc("2026-06-16 18:00")) == pytest.approx(1)
    assert given(Schedule(Cycle.WEEK, shape=wave, week_begins=6), utc("2026-06-15 18:00")) == pytest.approx(1)
    # A quarter of February is 7 days, of March 7 days and 18 hours
    assert given(Schedule(Cycle.MONTH, shape=wave), utc("2026-02-08 00:00")) == pytest.approx(1)
    assert given(Schedule(Cycle.MONTH, shape=wave), utc("2026-03-08 18:00")) == pytest.approx(1)
    # The week the clock goes forward in Berlin has 167 hours: a quarter is 41 hours and 45 minutes
    quarter = at("2026-03-23 00:00", BERLIN).astimezone(UTC) + datetime.timedelta(hours=41, minutes=45)
    assert given(Schedule(Cycle.WEEK, shape=wave), quarter.astimezone(BERLIN)) == pytest.approx(1)
    assert given(Schedule(Cycle.YEAR, shape=wave), utc("2026-07-02 12:00")) == pytest.approx(0, abs=1e-9)


def bezier_y(shape: Bezier, t: float) -> float:
    s = 1 - t
    return s**3 * shape.y0 + 3 * s**2 * t * shape.y1 + 3 * s * t**2 * shape.y2 + t**3 * shape.y3


def bezier_x(shape: Bezier, t: float) -> float:
    s = 1 - t
    return s**3 * shape.x0 + 3 * s**2 * t * shape.x1 + 3 * s * t**2 * shape.x2 + t**3 * shape.x3


def test_a_bezier_curve_whose_x_goes_evenly():
    # With its x points evenly apart, x is 1 - t, so the place on the curve is known without solving
    shape = Bezier(0, 1, 10, 2 / 3, 30, 1 / 3, 30, 0, 10)
    schedule = Schedule(Cycle.DAY, shape=shape)
    for hour in (0, 3, 7.5, 12, 20.25):
        when = utc("2026-06-15 00:00") + datetime.timedelta(hours=hour)
        assert given(schedule, when) == pytest.approx(bezier_y(shape, 1 - hour / 24), abs=1e-9)
    # Shifted by a quarter of the cycle, it's 6 hours ahead, and goes around at the end
    shifted = Schedule(Cycle.DAY, shape=Bezier(90, 1, 10, 2 / 3, 30, 1 / 3, 30, 0, 10))
    assert given(shifted, utc("2026-06-15 03:00")) == pytest.approx(bezier_y(shape, 1 - 9 / 24), abs=1e-9)
    assert given(shifted, utc("2026-06-15 21:00")) == pytest.approx(bezier_y(shape, 1 - 3 / 24), abs=1e-9)


@pytest.mark.parametrize("shape", [Bezier(0, 24, 5, 20, 40, 4, 40, 0, 5), Bezier(0, 10, 3, 8, 9, 4, -2, 2, 6)])
def test_a_bezier_curve_gives_the_y_where_its_x_is_the_time(shape):
    # What Mycodo 8 does with numpy's roots: the place on the curve whose x is the part of the cycle
    # that has passed. Here that place is looked for along the curve in small steps, and compared.
    schedule = Schedule(Cycle.DAY, shape=shape)
    check(schedule)
    places = [index / 200000 for index in range(200001)]
    for hour in (0.5, 4, 9.25, 13, 18.75, 23.5):
        x = shape.x3 + hour / 24 * (shape.x0 - shape.x3)
        nearest = min(places, key=lambda t: abs(bezier_x(shape, t) - x))
        when = utc("2026-06-15 00:00") + datetime.timedelta(hours=hour)
        assert given(schedule, when) == pytest.approx(bezier_y(shape, nearest), abs=1e-3)
    # The cycle goes from x3 to x0, whatever x3 is
    assert given(schedule, utc("2026-06-15 00:00")) == pytest.approx(shape.y3)
    assert given(schedule, utc("2026-06-15 23:59:59.999999")) == pytest.approx(shape.y0, abs=1e-3)


def test_a_shape_is_kept_between_the_lowest_and_the_highest():
    schedule = Schedule(Cycle.DAY, shape=Sine(4, 1, 0, 22), lowest=20, highest=24)
    assert given(schedule, utc("2026-06-15 06:00")) == 24
    assert given(schedule, utc("2026-06-15 18:00")) == 20
    assert given(schedule, utc("2026-06-15 00:00")) == pytest.approx(22)


@pytest.mark.parametrize(
    ("schedule", "says", "row"),
    [
        (
            Schedule(Cycle.DAY, (Point(1, time=clock("07:30")), Point(2, time=clock("06:00")))),
            "Point 2 is at 06:00, before point 1 at 07:30",
            2,
        ),
        (
            Schedule(Cycle.WEEK, (Point(1, weekday=0), Point(2, weekday=6)), week_begins=6),
            "Point 2 is at Sunday 00:00, before point 1 at Monday 00:00",
            2,
        ),
        (
            Schedule(Cycle.MONTH, (Point(1, day=LAST_DAY), Point(2, day=31))),
            "Point 2 is at day 31, 00:00, before point 1 at the last day",
            2,
        ),
        (
            Schedule(Cycle.YEAR, (Point(1, month=3, day=1), Point(2, month=2, day=28))),
            "Point 2 is at 28 February, 00:00, before point 1 at 1 March",
            2,
        ),
        (Schedule(Cycle.YEAR, (Point(1, month=2, day=30),)), "February has no day 30", 1),
        (Schedule(Cycle.YEAR, (Point(1, month=13, day=1),)), "no month 13", 1),
        (Schedule(Cycle.MONTH, (Point(1, day=32),)), "no day 32", 1),
        (Schedule(Cycle.WEEK, (Point(1, weekday=7),)), "one of seven", 1),
        (Schedule(Cycle.WEEK, (Point(1),), week_begins=7), "begins on one of its seven days", None),
        (Schedule(Cycle.EVERY, (Point(1),)), "needs a length above 0", None),
        (Schedule(Cycle.EVERY, (Point(1, after=10),), length=10), "the cycle lasts 10 s", 1),
        (
            Schedule(Cycle.EVERY, (Point(1),), length=10, start=datetime.datetime(2026, 1, 1)),
            "start needs its zone",
            None,
        ),
        (Schedule(Cycle.ONCE, (Point(1),)), "Point 1 needs a date and time", 1),
        (Schedule(Cycle.ONCE, (Point(1, at=utc("2026-01-01 00:00")),)), "without a zone", 1),
        (
            Schedule(Cycle.ONCE, (Point(1, LINE, at=datetime.datetime(2026, 1, 1)),)),
            "Point 1 is the last, so it can only stay",
            1,
        ),
        (Schedule(Cycle.ONCE, (Point(1, at=datetime.datetime(2026, 1, 1)),), end=End.VALUE), "has none", None),
        (
            Schedule(Cycle.DAY, (Point(None, LINE), Point(2, time=clock("06:00")))),
            'Point 1 says "nothing from here", so it can only stay',
            1,
        ),
        (
            Schedule(Cycle.DAY, (Point(1, LINE), Point(None, time=clock("06:00")))),
            "Point 1 goes in a line to point 2",
            1,
        ),
        (
            Schedule(Cycle.DAY, (Point(None), Point(1, LINE, time=clock("06:00")))),
            "Point 2 goes in a line to point 1",
            2,
        ),
        (
            Schedule(Cycle.DAY, (Point(True, LINE), Point(False, time=clock("06:00"))), on_off=True),
            "on and off can only stay",
            1,
        ),
        (Schedule(Cycle.DAY, (Point(1),), on_off=True), "Point 1 has to be on or off", 1),
        (Schedule(Cycle.DAY, (Point(True),)), "Point 1 has to be a number", 1),
        (Schedule(Cycle.DAY, (Point(float("nan")),)), "Point 1 has to be a number", 1),
        (Schedule(Cycle.DAY, (Point(5),), lowest=10), "Point 1 is 5, below the lowest, 10", 1),
        (Schedule(Cycle.DAY, (Point(50),), highest=40), "Point 1 is 50, above the highest, 40", 1),
        (Schedule(Cycle.DAY, (Point(5),), lowest=10, highest=0), "lowest value is above its highest", None),
        (Schedule(Cycle.DAY, (Point(True),), on_off=True, lowest=0), "On and off have no lowest and highest", None),
        (Schedule(Cycle.DAY, (Point(1, time=clock("06:00").replace(tzinfo=UTC)),)), "no zone of its own", 1),
        (Schedule(Cycle.DAY, tuple(Point(1) for _ in range(1001))), "It has 1001 points; the most is 1000", None),
        (Schedule(Cycle.DAY, (Point(1),), shape=Sine(1, 1, 0, 0)), "can't have points too", None),
        (Schedule(Cycle.ONCE, shape=Sine(1, 1, 0, 0)), "this runs once", None),
        (Schedule(Cycle.DAY, shape=Sine(1, 1, 0, 0), on_off=True), "On and off can't follow a shape", None),
        (Schedule(Cycle.DAY, shape=Sine(1, float("inf"), 0, 0)), "settings have to be numbers", None),
        (Schedule(Cycle.DAY, shape=Bezier(0, 5, 1, 4, 2, 3, 3, 5, 4)), "begins and ends at the same x", None),
        (Schedule(Cycle.DAY, shape=Bezier(0, 1, 0, -1, 5, 2, 5, 0, 0)), "turns back on itself", None),
    ],
)
def test_what_cant_be_saved_is_said_in_words_with_the_points_number(schedule, says, row):
    with pytest.raises(MethodError) as caught:
        check(schedule)
    assert says in str(caught.value)
    assert caught.value.row == row


def test_what_can_be_saved():
    for schedule in (
        DAILY,
        DATES,
        Schedule(Cycle.DAY),
        Schedule(Cycle.DAY, (Point(1, LINE),)),
        Schedule(Cycle.YEAR, (Point(1, month=2, day=29),)),
        Schedule(Cycle.MONTH, (Point(1, day=31), Point(2, day=LAST_DAY))),
        Schedule(Cycle.DAY, tuple(Point(1) for _ in range(1000))),
        Schedule(Cycle.DAY, shape=Bezier(0, 24, 5, 20, 40, 4, 40, 0, 5)),
        # x stands still at an end, and doesn't turn back
        Schedule(Cycle.DAY, shape=Bezier(0, 1, 0, 1, 5, 0.5, 5, 0, 0)),
    ):
        check(schedule)


def test_the_points_to_draw_a_day_with_a_jump_and_a_gap():
    schedule = Schedule(Cycle.DAY, (Point(20, time=clock("06:00")), Point(None, time=clock("18:00"))))
    day = utc("2026-06-15 00:00")
    hours = datetime.timedelta(hours=1)
    assert curve(schedule, day, day + 24 * hours) == [
        (day, None),
        (day + 6 * hours, None),
        (day + 6 * hours, 20.0),
        (day + 18 * hours, 20.0),
        (day + 18 * hours, None),
        (day + 24 * hours, None),
    ]


def test_the_points_to_draw_lines_are_the_points_themselves():
    schedule = Schedule(Cycle.DAY, (Point(10, LINE, time=clock("00:00")), Point(30, LINE, time=clock("12:00"))))
    day = utc("2026-06-15 00:00")
    drawn = curve(schedule, day, day + datetime.timedelta(days=2))
    assert [(when - day).total_seconds() / 3600 for when, _ in drawn] == [0, 12, 24, 36, 48]
    assert [number for _, number in drawn] == pytest.approx([10, 30, 10, 30, 10])


def test_the_points_to_draw_a_shape_are_spread_evenly():
    schedule = Schedule(Cycle.DAY, shape=Sine(1, 1, 0, 0))
    day = utc("2026-06-15 00:00")
    drawn = curve(schedule, day, day + datetime.timedelta(days=1), spread=4)
    assert [number for _, number in drawn] == pytest.approx([0, 1, 0, -1, 0], abs=1e-9)
    assert curve(schedule, day, day) == []


def test_too_long_a_stretch_to_draw_point_by_point_is_refused():
    day = utc("2026-06-15 00:00")
    with pytest.raises(MethodError, match="too long a stretch"):
        curve(DAILY, day, day + datetime.timedelta(days=3650))
    assert len(curve(DAILY, day, day + datetime.timedelta(days=30))) > 100
