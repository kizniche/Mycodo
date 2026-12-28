"""A schedule's values: against Mycodo 8's own numbers, across the end of each cycle, and on days the clock changes."""

import datetime
from zoneinfo import ZoneInfo

import pytest

from mycodo.methods import (
    LAST_DAY,
    Answer,
    Bezier,
    Cycle,
    End,
    Is,
    MethodError,
    Point,
    Schedule,
    Sine,
    Then,
    TooMuchToDraw,
    check,
    curve,
    in_order,
    turn_at,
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
        (Schedule(Cycle.EVERY, (Point(1),)), "lasts at least a second", None),
        (Schedule(Cycle.EVERY, (Point(1),), length=0.5), "lasts at least a second", None),
        (
            Schedule(
                Cycle.ONCE, (Point(True, at=datetime.datetime(2026, 1, 1)),), on_off=True, end=End.VALUE, end_value=1
            ),
            "The value after its end has to be on or off",
            None,
        ),
        (
            Schedule(Cycle.ONCE, (Point(1, at=datetime.datetime(2026, 1, 1)),), end=End.VALUE, end_value=True),
            "The value after its end has to be a number",
            None,
        ),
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
    # It's not something wrong with the schedule, so it's not a MethodError
    with pytest.raises(TooMuchToDraw, match="too long a stretch") as caught:
        curve(DAILY, day, day + datetime.timedelta(days=3650))
    assert not isinstance(caught.value, MethodError)
    assert len(curve(DAILY, day, day + datetime.timedelta(days=30))) > 100


def test_a_line_whose_two_ends_stand_at_one_moment():
    month = Schedule(
        Cycle.MONTH,
        (Point(0, day=1), Point(10, LINE, day=29, time=clock("20:00")), Point(20, day=30, time=clock("06:00"))),
    )
    # In February both ends stand at the 28th, 20:00: the later one counts, and nothing is divided by 0
    assert given(month, utc("2026-02-28 12:00")) == 0
    assert given(month, utc("2026-02-28 20:00")) == 20
    assert given(month, utc("2026-02-28 20:00"), before=True) == 0
    assert given(month, utc("2026-03-30 01:00")) == pytest.approx(15)


def test_a_weeks_line_from_its_last_day_to_its_first():
    week = Schedule(
        Cycle.WEEK, (Point(0, weekday=0, time=clock("12:00")), Point(70, LINE, weekday=6, time=clock("12:00")))
    )
    assert given(week, utc("2026-06-14 12:00")) == 70
    assert given(week, utc("2026-06-15 00:00")) == pytest.approx(35)
    assert given(week, utc("2026-06-15 12:00")) == 0


@pytest.mark.parametrize(
    "schedule",
    [
        Schedule(Cycle.WEEK, (Point(0, weekday=0), Point(1, weekday=6, time=clock("02:30")))),
        Schedule(Cycle.MONTH, (Point(0, day=1), Point(1, day=29, time=clock("02:30")))),
        Schedule(Cycle.YEAR, (Point(0, month=1, day=1), Point(1, month=3, day=29, time=clock("02:30")))),
    ],
)
def test_a_point_of_a_week_a_month_and_a_year_on_the_day_the_clock_goes_forward(schedule):
    # Sunday 29 March 2026 in Berlin: 02:30 isn't there, and the point stands where the clock jumps
    assert given(schedule, utc("2026-03-29 00:59:59").astimezone(BERLIN)) == 0
    assert given(schedule, utc("2026-03-29 01:00:00").astimezone(BERLIN)) == 1


def test_a_point_of_a_week_on_the_day_the_clock_goes_back():
    week = Schedule(Cycle.WEEK, (Point(0, weekday=0), Point(1, weekday=6, time=clock("02:30"))))
    # Sunday 25 October 2026: 02:30 comes twice, and the point stands at the first
    assert given(week, utc("2026-10-25 00:29:59").astimezone(BERLIN)) == 0
    assert given(week, utc("2026-10-25 00:30:00").astimezone(BERLIN)) == 1


def test_a_fixed_offset_reads_every_time_of_day_with_that_one_offset():
    # What datetime.now().astimezone() gives is such a zone. It can't be told from a real one, so this
    # says what happens: on the other side of a clock change every point stands an hour off.
    winter = datetime.timezone(datetime.timedelta(hours=1))
    noon = clock("12:00")
    assert moment(BERLIN, datetime.date(2026, 7, 1), noon) == utc("2026-07-01 10:00")
    assert moment(winter, datetime.date(2026, 7, 1), noon) == utc("2026-07-01 11:00")
    day = Schedule(Cycle.DAY, (Point(0, time=clock("00:00")), Point(1, time=noon)))
    assert given(day, utc("2026-07-01 10:30").astimezone(BERLIN)) == 1
    assert given(day, utc("2026-07-01 10:30").astimezone(winter)) == 0


@pytest.mark.parametrize(
    ("schedule", "says"),
    [
        (Schedule(Cycle.ONCE, shape=Sine(1, 1, 0, 0)), "this runs once"),
        (Schedule(Cycle.EVERY, (Point(1),)), "at least a second"),
        (Schedule(Cycle.ONCE, (Point(1),)), "needs a date and time"),
        (Schedule(Cycle.EVERY, (Point(1),), length=10, start=datetime.datetime(2026, 1, 1)), "start needs its zone"),
        (Schedule(Cycle.DAY, (Point(1, LINE), Point(None, time=clock("06:00")))), "goes in a line to point 2"),
    ],
)
def test_what_check_refuses_gives_no_value_with_its_words_and_doesnt_raise(schedule, says):
    # A database that was restored can hold one, and it's asked in a Function's run
    answer = value(schedule, utc("2026-06-15 12:00"), start=utc("2026-06-01 00:00"))
    assert answer.what is Is.NO_VALUE
    assert says in answer.why
    day = utc("2026-06-15 00:00")
    assert {number for _, number in curve(schedule, day, day + datetime.timedelta(days=1))} == {None}


def test_a_start_on_a_schedule_that_has_no_use_for_one_is_left_alone():
    day = Schedule(Cycle.DAY, (Point(1),), start=datetime.datetime(2026, 1, 1))
    assert given(day, utc("2026-06-15 12:00")) == 1


def test_on_and_off_with_a_value_after_its_end():
    points = (Point(True, at=datetime.datetime(2026, 3, 1)), Point(True, at=datetime.datetime(2026, 3, 2)))
    once = Schedule(Cycle.ONCE, points, on_off=True, end=End.VALUE, end_value=False)
    assert given(once, utc("2026-03-01 12:00")) is True
    assert given(once, utc("2026-03-05 12:00")) is False


def test_a_bezier_curves_shift_goes_around_whatever_number_it_is():
    def shifted(angle: float) -> object:
        return given(Schedule(Cycle.DAY, shape=Bezier(angle, 24, 5, 20, 40, 4, 10, 0, 25)), utc("2026-06-15 07:00"))

    assert shifted(-90) == pytest.approx(shifted(270))
    assert shifted(450) == pytest.approx(shifted(90))
    assert shifted(360) == pytest.approx(shifted(0))
    assert shifted(90) != pytest.approx(shifted(0))


def test_where_a_shapes_end_meets_its_beginning_it_has_two_values():
    # A quarter of a wave in a day: it ends at 1 and begins at 0
    wave = Schedule(Cycle.DAY, shape=Sine(1, 0.25, 0, 0))
    midnight = utc("2026-06-16 00:00")
    assert given(wave, midnight) == pytest.approx(0)
    assert given(wave, midnight, before=True) == pytest.approx(1)
    drawn = curve(wave, utc("2026-06-15 12:00"), utc("2026-06-16 12:00"), spread=4)
    assert [(when, pytest.approx(number, abs=1e-9)) for when, number in drawn if when == midnight] == [
        (midnight, 1),
        (midnight, 0),
    ]
    # A curve that ends at 25 and begins at 5, as it is and shifted by a quarter of the day
    plain = Schedule(Cycle.DAY, shape=Bezier(0, 24, 25, 20, 40, 4, 40, 0, 5))
    assert given(plain, midnight) == pytest.approx(5)
    assert given(plain, midnight, before=True) == pytest.approx(25)
    shifted = Schedule(Cycle.DAY, shape=Bezier(90, 24, 25, 20, 40, 4, 40, 0, 5))
    assert given(shifted, utc("2026-06-15 18:00")) == pytest.approx(5)
    assert given(shifted, utc("2026-06-15 18:00"), before=True) == pytest.approx(25)
    drawn = curve(shifted, utc("2026-06-15 12:00"), utc("2026-06-16 12:00"), spread=2)
    assert [number for when, number in drawn if when == utc("2026-06-15 18:00")] == pytest.approx([25, 5])


def test_the_points_to_draw_across_a_clock_change():
    day = Schedule(Cycle.DAY, (Point(0, time=clock("00:00")), Point(1, time=clock("02:30"))))
    drawn = curve(day, at("2026-03-29 00:00", BERLIN), at("2026-03-30 00:00", BERLIN))
    assert drawn == [
        (utc("2026-03-28 23:00"), 0.0),
        (utc("2026-03-29 01:00"), 0.0),
        (utc("2026-03-29 01:00"), 1.0),
        (utc("2026-03-29 22:00"), 1.0),
    ]


def test_the_points_to_draw_once_from_before_it_begins_to_after_it_ends():
    drawn = curve(DATES, at("2026-02-28 00:00", BERLIN), at("2026-03-08 00:00", BERLIN))
    assert [number for _, number in drawn] == pytest.approx([20, 20, 30, None, None, 30, 10, None, None])
    assert drawn[2][0] == drawn[3][0] == at("2026-03-03 18:00", BERLIN)


def test_the_points_to_draw_a_cycle_of_any_length():
    start = utc("2026-06-15 00:00")
    every = Schedule(Cycle.EVERY, (Point(1, after=0), Point(2, after=1800)), length=3600, start=start)
    minutes = datetime.timedelta(minutes=1)
    drawn = curve(every, start + 10 * minutes, start + 130 * minutes)
    assert [((when - start) / minutes, number) for when, number in drawn] == [
        (10, 1.0),
        (30, 1.0),
        (30, 2.0),
        (60, 2.0),
        (60, 1.0),
        (90, 1.0),
        (90, 2.0),
        (120, 2.0),
        (120, 1.0),
        (130, 1.0),
    ]
    # Without a start of its own and none from what reads it, there's nothing to draw yet
    unstarted = Schedule(Cycle.EVERY, (Point(1),), length=3600)
    assert {number for _, number in curve(unstarted, start, start + 60 * minutes)} == {None}


def test_the_lowest_and_highest_count_last():
    schedule = Schedule(Cycle.DAY, shape=Sine(4, 1, 0, 22), highest=24)
    answer = value(schedule, utc("2026-06-15 06:00"))
    assert (answer.value, answer.moving) == (24, True)


def test_an_answer_to_plain_data_and_back():
    answer = value(DATES, at("2026-03-02 11:11:11", BERLIN))
    plain = answer.plain()
    assert plain["what"] == "value"
    assert plain["finishes"] == "2026-03-05T23:00:00+00:00"
    assert Answer.from_plain(plain) == answer
    assert Answer.from_plain(Answer(Is.NOTHING).plain()) == Answer(Is.NOTHING)
    switch = Answer(Is.VALUE, True)
    assert Answer.from_plain(switch.plain()).value is True
    # What's missing has its default, and what isn't known is left out
    assert Answer.from_plain({}) == Answer()
    assert Answer.from_plain({"what": "something new", "value": "text", "more": 1}) == Answer()


def test_a_shifted_curves_jump_is_drawn_where_the_moment_cant_be_written_exactly():
    # A shift of 100 degrees puts the jump at 17:20 by the clock, which no number of seconds divides evenly
    shifted = Schedule(Cycle.DAY, shape=Bezier(100, 24, 25, 20, 40, 4, 40, 0, 5), highest=24)
    jump = utc("2026-06-15 17:20")
    drawn = curve(shifted, utc("2026-06-15 12:00"), utc("2026-06-16 12:00"), spread=6)
    assert [number for when, number in drawn if when == jump] == pytest.approx([24, 5])
    assert given(shifted, jump - datetime.timedelta(seconds=1)) == pytest.approx(24)
    assert given(shifted, jump + datetime.timedelta(seconds=1)) == pytest.approx(5, abs=0.01)
    # Over a month the same jump is a part of the month's real length
    month = Schedule(Cycle.MONTH, shape=Bezier(180, 24, 25, 20, 40, 4, 40, 0, 5))
    drawn = curve(month, utc("2026-06-01 00:00"), utc("2026-07-01 00:00"), spread=3)
    assert [number for when, number in drawn if when == utc("2026-06-16 00:00")] == pytest.approx([25, 5])


def test_two_schedules_that_say_the_same_are_the_same_to_what_keeps_them():
    one = Schedule(Cycle.DAY, (Point(1, time=clock("06:00")),), highest=5)
    other = Schedule(Cycle.DAY, (Point(1, time=clock("06:00")),), highest=5)
    assert one == other
    assert hash(one) == hash(other)
    assert hash(one) == hash(one)
    assert one != Schedule(Cycle.DAY, (Point(2, time=clock("06:00")),), highest=5)
    assert "_hash" not in repr(one)


def test_whether_a_schedule_is_sound_isnt_taken_from_one_its_equal_to():
    # True, 1 and 1.0 are equal in Python, so these two are, and one of them can't be used
    def twins() -> tuple[Schedule, Schedule]:
        return (
            Schedule(Cycle.DAY, (Point(1, time=clock("06:00")),), on_off=True),
            Schedule(Cycle.DAY, (Point(True, time=clock("06:00")),), on_off=True),
        )

    refused, sound = twins()
    assert refused == sound
    noon = utc("2026-06-15 12:00")
    assert value(refused, noon).why == "Point 1 has to be on or off"
    assert value(sound, noon).value is True
    # And asked in the other order
    refused, sound = twins()
    assert value(sound, noon).value is True
    assert value(refused, noon).what is Is.NO_VALUE


def test_points_given_as_a_list_are_made_a_tuple():
    listed = Schedule(Cycle.DAY, [Point(1, time=clock("06:00"))])  # type: ignore[arg-type]
    assert listed.points == (Point(1, time=clock("06:00")),)
    assert given(listed, utc("2026-06-15 12:00")) == 1


def test_an_answer_from_plain_data_that_isnt_what_it_should_be():
    assert Answer.from_plain({"what": ["value"], "next_change": "soon", "finishes": 5}) == Answer()
    assert Answer.from_plain({"what": "value", "value": 3}).value == 3.0
    assert isinstance(Answer.from_plain({"what": "value", "value": 3}).value, float)


def test_when_the_turn_of_a_cycle_begins_and_ends():
    noon = at("2026-03-29 12:00", BERLIN)
    points = (Point(1, time=clock("06:00")),)
    # The day the clock goes forward has 23 hours, and both ends are midnight by the clock
    begin, end = turn_at(Schedule(Cycle.DAY, points), noon)
    assert (begin, end) == (at("2026-03-28 23:00"), at("2026-03-29 22:00"))
    begin, end = turn_at(Schedule(Cycle.WEEK, points, week_begins=0), noon)
    assert (begin.astimezone(BERLIN).date(), end.astimezone(BERLIN).date()) == (
        datetime.date(2026, 3, 23),
        datetime.date(2026, 3, 30),
    )
    begin, end = turn_at(Schedule(Cycle.YEAR, points), noon)
    assert (begin.astimezone(BERLIN).date(), end.astimezone(BERLIN).date()) == (
        datetime.date(2026, 1, 1),
        datetime.date(2027, 1, 1),
    )
    every = Schedule(Cycle.EVERY, (Point(1, after=0),), length=3600)
    assert turn_at(every, noon) is None
    start = noon - datetime.timedelta(minutes=90)
    assert turn_at(every, noon, start) == (
        start + datetime.timedelta(hours=1),
        start + datetime.timedelta(hours=2),
    )
    assert turn_at(Schedule(Cycle.ONCE, (Point(1, at=datetime.datetime(2026, 1, 1)),)), noon) is None


def test_points_are_put_in_order_and_two_at_one_time_stay_as_listed():
    listed = (Point(1, time=clock("20:00")), Point(2, time=clock("06:00")), Point(3, time=clock("20:00")))
    assert in_order(Schedule(Cycle.DAY, listed)) == [1, 0, 2]
    # A week is in the order of its first day
    days = (Point(1, time=clock("06:00"), weekday=0), Point(2, time=clock("06:00"), weekday=6))
    assert in_order(Schedule(Cycle.WEEK, days, week_begins=6)) == [1, 0]
    assert in_order(Schedule(Cycle.WEEK, days)) == [0, 1]
