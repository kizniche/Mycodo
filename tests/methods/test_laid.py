"""One method laid over another: it scales it by a percentage or shifts it by a difference."""

import datetime

import pytest

from mycodo.methods import (
    MOST_DEEP,
    MOST_LAID,
    After,
    Answer,
    Cycle,
    End,
    How,
    Is,
    Laid,
    MethodError,
    Part,
    Point,
    Schedule,
    Sine,
    Then,
    TooMuchToDraw,
    check,
    check_laid,
    curve,
    reading,
    value,
)

UTC = datetime.UTC
LINE = Then.LINE
TIMES, PLUS = How.TIMES, How.PLUS


def clock(text: str) -> datetime.time:
    return datetime.time.fromisoformat(text)


def utc(text: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text).replace(tzinfo=UTC)


def steady(number: float | None, **more: object) -> Schedule:
    """A schedule that gives one number all day."""
    return Schedule(Cycle.DAY, (Point(number),), **more)  # type: ignore[arg-type]


def among(*methods: Schedule) -> dict[str, Schedule]:
    return {method.id: method for method in methods}


NOON = utc("2026-06-15 12:00")

# The two members of a Mycodo 8 cascade: its daily method, and its sine
DAILY = Schedule(
    Cycle.DAY,
    (
        Point(18, time=clock("00:00")),
        Point(18, LINE, time=clock("08:00")),
        Point(25, time=clock("12:00")),
        Point(25, LINE, time=clock("20:00")),
        Point(18, time=clock("23:59:59")),
    ),
    id="daily",
    name="Daily",
)
SINE = Schedule(Cycle.DAY, shape=Sine(4, 1, 120, 22), id="sine", name="Sine")


@pytest.mark.parametrize(
    ("time", "daily", "sine"),
    [
        ("04:10:07", 18.0, 18.627528712652072),
        ("09:17:23", 20.25701388888889, 23.325077093782717),
        ("15:00:01", 25.0, 25.86362800753135),
        ("22:41:13", 20.297520661157023, 19.41261903757522),
    ],
)
def test_mycodo_8s_cascade_is_a_method_that_holds_100_times_each_member(time, daily, sine):
    # The members' numbers are from Mycodo 8's own code. Its cascade begins at 1, multiplies by each
    # member's over 100, and gives the product times 100: those three lines are worked out here.
    mycodo_8 = 1.0
    for member in (daily, sine):
        mycodo_8 *= member / 100.0
    mycodo_8 *= 100.0
    cascade = steady(100, laid=(Laid(TIMES, "daily", After.FINISHED), Laid(TIMES, "sine", After.FINISHED)))
    answer = value(cascade, utc(f"2026-06-15 {time}"), methods=among(DAILY, SINE))
    assert answer.value == pytest.approx(mycodo_8, abs=1e-12)
    assert answer.own == 100
    assert [part.value for part in answer.parts] == pytest.approx([daily, sine], abs=1e-12)


def test_a_cascade_whose_member_has_ended_has_ended_as_in_mycodo_8():
    member = Schedule(
        Cycle.ONCE,
        (Point(50, LINE, at=datetime.datetime(2026, 6, 1)), Point(100, at=datetime.datetime(2026, 6, 16))),
        id="rise",
        name="Rise",
    )
    cascade = steady(100, laid=(Laid(TIMES, "rise", After.FINISHED),))
    during = value(cascade, utc("2026-06-08 12:00"), methods=among(member))
    assert during.value == pytest.approx(75)
    assert during.finishes == utc("2026-06-16 00:00")
    after = value(cascade, utc("2026-06-20 00:00"), methods=among(member))
    assert (after.what, after.why, after.finishes) == (Is.FINISHED, "'Rise' has finished", utc("2026-06-16 00:00"))


def test_light_that_rises_over_15_days_stays_at_100_percent_after_them():
    rise = Schedule(
        Cycle.ONCE,
        (Point(50, LINE, at=datetime.datetime(2026, 6, 1)), Point(100, at=datetime.datetime(2026, 6, 16))),
        id="rise",
        name="Rise",
    )
    lights = Schedule(
        Cycle.DAY, (Point(0, time=clock("00:00")), Point(80, time=clock("06:00"))), laid=(Laid(TIMES, "rise"),)
    )
    assert value(lights, utc("2026-06-01 12:00"), methods=among(rise)).value == pytest.approx(80 * (50 + 50 / 30) / 100)
    assert value(lights, utc("2026-06-08 12:00"), methods=among(rise)).value == pytest.approx(60)
    # Its last value goes on, where the whole being finished would switch the lights off on day 15
    after = value(lights, utc("2026-07-20 12:00"), methods=among(rise))
    assert (after.what, after.value, after.finishes) == (Is.VALUE, 80, None)
    # One that says itself that a value goes on after its end gives that
    typed = Schedule(Cycle.ONCE, rise.points, end=End.VALUE, end_value=90, id="rise", name="Rise")
    assert value(lights, utc("2026-07-20 12:00"), methods=among(typed)).value == pytest.approx(72)


def test_percentages_come_first_and_differences_after_however_theyre_listed():
    half = steady(50, id="half", name="Half")
    winter = steady(-2, id="winter", name="Winter", kind="temperature", difference=True)
    for laid in ((Laid(TIMES, "half"), Laid(PLUS, "winter")), (Laid(PLUS, "winter"), Laid(TIMES, "half"))):
        method = steady(24, kind="temperature", laid=laid)
        check_laid(method, among(half, winter))
        answer = value(method, NOON, methods=among(half, winter))
        assert answer.value == 10
        assert answer.own == 24
        assert answer.parts == (Part(TIMES, "half", "Half", Is.VALUE, 50), Part(PLUS, "winter", "Winter", Is.VALUE, -2))


def test_the_lowest_and_highest_count_last_and_each_methods_own_before():
    # The one laid over is kept between its own lowest and highest first
    much = Schedule(Cycle.DAY, shape=Sine(100, 1, 0, 100), id="much", name="Much", highest=150)
    method = steady(20, laid=(Laid(TIMES, "much"),), highest=28)
    morning = value(method, utc("2026-06-15 06:00"), methods=among(much))
    assert [part.value for part in morning.parts] == [150]
    assert (morning.value, morning.limit) == (28, "highest")
    low = steady(20, laid=(Laid(TIMES, "much"),), lowest=5)
    evening = value(low, utc("2026-06-15 18:00"), methods=among(much))
    assert (evening.value, evening.limit) == (5, "lowest")
    midnight = value(low, utc("2026-06-15 00:00"), methods=among(much))
    assert (midnight.value, midnight.limit) == (pytest.approx(20), "")


def test_one_laid_over_that_gives_nothing_is_left_out():
    night = Schedule(
        Cycle.DAY, (Point(None, time=clock("00:00")), Point(60, time=clock("12:00"))), id="some", name="Some"
    )
    method = steady(20, laid=(Laid(TIMES, "some"),))
    morning = value(method, utc("2026-06-15 06:00"), methods=among(night))
    assert morning.value == 20
    assert morning.parts == (Part(TIMES, "some", "Some", Is.NOTHING),)
    assert morning.next_change == utc("2026-06-15 12:00")
    assert value(method, utc("2026-06-15 13:00"), methods=among(night)).value == 12


def test_a_methods_own_nothing_is_the_wholes():
    half = steady(50, id="half", name="Half")
    method = Schedule(
        Cycle.DAY, (Point(None, time=clock("00:00")), Point(60, time=clock("12:00"))), laid=(Laid(TIMES, "half"),)
    )
    morning = value(method, utc("2026-06-15 06:00"), methods=among(half))
    assert (morning.what, morning.next_change) == (Is.NOTHING, utc("2026-06-15 12:00"))
    assert value(method, utc("2026-06-15 13:00"), methods=among(half)).value == 30


def test_one_laid_over_without_points_leaves_the_whole_without_a_value_and_says_which():
    empty = Schedule(Cycle.DAY, id="moon", name="Moon")
    method = steady(20, laid=(Laid(TIMES, "moon"),))
    answer = value(method, NOON, methods=among(empty))
    assert (answer.what, answer.why) == (Is.NO_VALUE, "'Moon': It has no points yet")
    # Also at a time of day when the method's own value is nothing: what's wrong shows always
    method = Schedule(Cycle.DAY, (Point(None),), laid=(Laid(TIMES, "moon"),))
    assert value(method, NOON, methods=among(empty)).what is Is.NO_VALUE
    # And two deep it's still named once, by the one that has none
    middle = steady(100, id="middle", name="Middle", laid=(Laid(TIMES, "moon"),))
    outer = steady(20, laid=(Laid(TIMES, "middle"),))
    assert value(outer, NOON, methods=among(empty, middle)).why == "'Moon': It has no points yet"


def test_one_laid_over_that_cant_be_used_says_what_is_wrong_with_it():
    broken = Schedule(
        Cycle.DAY, (Point(1, time=clock("07:30")), Point(2, time=clock("06:00"))), id="broken", name="Broken"
    )
    answer = value(steady(20, laid=(Laid(TIMES, "broken"),)), NOON, methods=among(broken))
    assert (answer.what, answer.why) == (Is.NO_VALUE, "'Broken': Point 2 is at 06:00, before point 1 at 07:30")


def test_everything_in_one_reading_goes_by_the_readers_one_start():
    # The moon as a cycle that counts from when what reads it started, laid over a 22-hour day that does too
    moon = Schedule(Cycle.EVERY, (Point(100, after=0), Point(50, after=3600)), length=7200, id="moon", name="Moon")
    day = Schedule(
        Cycle.EVERY, (Point(10, after=0), Point(20, after=11 * 3600)), length=22 * 3600, laid=(Laid(TIMES, "moon"),)
    )
    unstarted = value(day, NOON, methods=among(moon))
    assert unstarted.what is Is.NOT_STARTED
    start = utc("2026-06-15 06:00")
    assert value(day, utc("2026-06-15 06:30"), start, methods=among(moon)).value == 10
    assert value(day, utc("2026-06-15 07:30"), start, methods=among(moon)).value == 5
    assert value(day, utc("2026-06-15 17:30"), start, methods=among(moon)).value == 10
    # One laid over that hasn't started, under a method that needs no start
    answer = value(steady(20, laid=(Laid(TIMES, "moon"),)), NOON, methods=among(moon))
    assert (answer.what, answer.why) == (Is.NOT_STARTED, "'Moon' hasn't started")


def test_a_method_that_leads_back_to_itself_is_stopped_and_refused():
    one = steady(100, id="one", name="One", laid=(Laid(TIMES, "two"),))
    two = steady(100, id="two", name="Two", laid=(Laid(TIMES, "three"),))
    three = steady(100, id="three", name="Three", laid=(Laid(TIMES, "one"),))
    answer = value(one, NOON, methods=among(one, two, three))
    assert (answer.what, answer.why) == (Is.NO_VALUE, "'One' leads back to itself")
    with pytest.raises(MethodError, match="It leads back to itself, through 'Two', 'Three'"):
        check_laid(one, among(one, two, three))
    # Itself
    alone = steady(100, id="alone", name="Alone", laid=(Laid(TIMES, "alone"),))
    assert value(alone, NOON, methods=among(alone)).why == "'Alone' leads back to itself"
    with pytest.raises(MethodError, match="Entry 1: a method can't be laid over itself") as caught:
        check_laid(alone, among(alone))
    assert caught.value.row == 1
    # A changed copy that isn't in the mapping yet, which is what's checked before it's saved
    changed = steady(50, id="three", name="Three", laid=(Laid(TIMES, "one"),))
    with pytest.raises(MethodError, match="leads back to itself"):
        check_laid(changed, among(one, two, steady(100, id="three", name="Three")))


def chain(length: int) -> dict[str, Schedule]:
    """Methods 0 to length, each with the next laid over it."""
    methods = [
        steady(100, id=str(index), name=str(index), laid=(Laid(TIMES, str(index + 1)),)) for index in range(length)
    ]
    return among(*methods, steady(50, id=str(length), name=str(length)))


def test_ten_deep_is_the_most():
    ten = chain(MOST_DEEP)
    check_laid(ten["0"], ten)
    assert value(ten["0"], NOON, methods=ten).value == 50
    eleven = chain(MOST_DEEP + 1)
    with pytest.raises(MethodError, match="More than 10 methods are laid over each other"):
        check_laid(eleven["0"], eleven)
    answer = value(eleven["0"], NOON, methods=eleven)
    assert (answer.what, answer.why) == (Is.NO_VALUE, "More than 10 methods are laid over each other")


def test_one_thats_laid_over_many_is_asked_once_in_a_reading(monkeypatch):
    # Each of 9 levels has the next laid over it twice: 512 ways down to the last, and each asked once
    asked = []
    own = reading.by_itself.own
    monkeypatch.setattr(reading.by_itself, "own", lambda method, *more: asked.append(method.id) or own(method, *more))
    methods = [
        steady(100, id=str(index), name=str(index), laid=(Laid(TIMES, str(index + 1)), Laid(TIMES, str(index + 1))))
        for index in range(9)
    ]
    all_of_them = among(*methods, steady(50, id="9", name="9"))
    check_laid(all_of_them["0"], all_of_them)
    assert value(all_of_them["0"], NOON, methods=all_of_them).value == pytest.approx(100 * 0.5**512)
    assert sorted(asked) == [str(index) for index in range(10)]


def test_twenty_laid_over_one_is_the_most():
    half = steady(100, id="all", name="All")
    twenty = steady(7, laid=tuple(Laid(TIMES, "all") for _ in range(MOST_LAID)))
    check_laid(twenty, among(half))
    assert value(twenty, NOON, methods=among(half)).value == pytest.approx(7)
    more = steady(7, laid=tuple(Laid(TIMES, "all") for _ in range(MOST_LAID + 1)))
    with pytest.raises(MethodError, match="It has 21 methods laid over it; the most is 20"):
        check_laid(more, among(half))
    assert value(more, NOON, methods=among(half)).why == "It has 21 methods laid over it; the most is 20"


PLAIN = steady(50, id="plain", name="Plain")
WARMTH = steady(20, id="warmth", name="Warmth", kind="temperature")
WARMER = steady(2, id="warmer", name="Warmer", kind="temperature", difference=True)
DAMPER = steady(5, id="damper", name="Damper", kind="humidity", difference=True)
SWITCH = Schedule(Cycle.DAY, (Point(True),), on_off=True, id="switch", name="Switch")


@pytest.mark.parametrize(
    ("method", "how", "laid", "says"),
    [
        (WARMTH, TIMES, WARMTH, "'Warmth' has to give a plain number to scale by: a percentage"),
        (WARMTH, TIMES, WARMER, "'Warmer' has to give a plain number to scale by: a percentage"),
        (WARMTH, PLUS, PLAIN, "'Plain' has to give differences of the same kind to shift by"),
        (WARMTH, PLUS, WARMTH, "'Warmth' has to give differences of the same kind to shift by"),
        (WARMTH, PLUS, DAMPER, "'Damper' has to give differences of the same kind to shift by"),
        (PLAIN, PLUS, WARMER, "'Warmer' has to give a plain number to shift a plain number by"),
        (WARMTH, TIMES, SWITCH, "'Switch' gives on and off, which can't scale or shift"),
        (PLAIN, PLUS, SWITCH, "'Switch' gives on and off, which can't scale or shift"),
    ],
)
def test_what_cant_be_laid_over_what(method, how, laid, says):
    made = steady(20, kind=method.kind, laid=(Laid(PLUS, "fine"), Laid(how, laid.id)))
    fine = steady(1, id="fine", name="Fine", kind=method.kind, difference=bool(method.kind))
    with pytest.raises(MethodError) as caught:
        check_laid(made, among(fine, laid))
    assert (str(caught.value), caught.value.row) == (f"Entry 2: {says}", 2)
    # And one that's there all the same, from a database that was restored, gives no value
    answer = value(made, NOON, methods=among(fine, laid))
    assert (answer.what, answer.why) == (Is.NO_VALUE, says)


@pytest.mark.parametrize(
    ("method", "how", "laid", "gives"),
    [
        (WARMTH, TIMES, PLAIN, 10),
        (WARMTH, PLUS, WARMER, 22),
        (PLAIN, PLUS, PLAIN, 100),
        (PLAIN, TIMES, PLAIN, 25),
        # A difference shifted by a difference is one
        (WARMER, PLUS, WARMER, 4),
    ],
)
def test_what_can_be_laid_over_what(method, how, laid, gives):
    made = Schedule(
        Cycle.DAY, method.points, kind=method.kind, difference=method.difference, laid=(Laid(how, laid.id),)
    )
    check_laid(made, among(laid))
    assert value(made, NOON, methods=among(laid)).value == gives


def test_on_and_off_cant_be_scaled_or_shifted():
    switch = Schedule(Cycle.DAY, (Point(True),), on_off=True, laid=(Laid(TIMES, "plain"),))
    check(switch)
    with pytest.raises(MethodError, match="On and off can't be scaled or shifted"):
        check_laid(switch, among(PLAIN))
    assert value(switch, NOON, methods=among(PLAIN)).why == "On and off can't be scaled or shifted"


def test_a_method_laid_over_that_isnt_there_any_more():
    method = steady(20, laid=(Laid(TIMES, "plain"), Laid(TIMES, "gone")))
    with pytest.raises(MethodError, match="Entry 2: the method isn't there any more") as caught:
        check_laid(method, among(PLAIN))
    assert caught.value.row == 2
    answer = value(method, NOON, methods=among(PLAIN))
    assert (answer.what, answer.why) == (Is.NO_VALUE, "A method that's laid over it isn't there any more")
    assert value(method, NOON).what is Is.NO_VALUE


def test_a_method_with_nothing_laid_over_it_needs_no_others():
    check_laid(steady(20), {})
    answer = value(steady(20), NOON)
    assert (answer.value, answer.own, answer.parts) == (20, None, ())


def test_what_the_whole_says_beside_its_value():
    moon = Schedule(Cycle.EVERY, shape=Sine(50, 1, 0, 50), length=29.53 * 86400, start=utc("2026-06-01 00:00"))
    moon = Schedule(moon.cycle, shape=moon.shape, length=moon.length, start=moon.start, id="moon", name="Moon")
    late = Schedule(Cycle.DAY, (Point(1, time=clock("00:00")), Point(2, time=clock("21:00"))), id="late", name="Late")
    night = Schedule(
        Cycle.DAY,
        (Point(0, time=clock("06:00")), Point(40, time=clock("22:00"))),
        laid=(Laid(TIMES, "moon"), Laid(PLUS, "late")),
    )
    answer = value(night, utc("2026-06-15 12:00"), methods=among(moon, late))
    # It follows the moon's wave, and the next jump is the earliest of them all
    assert answer.moving is True
    assert answer.next_change == utc("2026-06-15 21:00")
    assert answer.value == pytest.approx(1)
    back = Answer.from_plain(answer.plain())
    assert back == answer
    assert back.parts[1] == Part(PLUS, "late", "Late", Is.VALUE, 1)
    # A part that says something this version doesn't know is left out, and the rest is read
    plain = answer.plain()
    plain["parts"] = [{"how": "minus", "value": 3}, "text", *plain["parts"]]
    plain["limit"] = "middle"
    assert Answer.from_plain(plain) == answer


def test_the_points_to_draw_are_those_of_the_method_and_of_each_laid_over_it():
    half_day = Schedule(
        Cycle.DAY, (Point(100, time=clock("00:00")), Point(50, time=clock("12:00"))), id="half", name="Half"
    )
    method = Schedule(
        Cycle.DAY, (Point(10, time=clock("06:00")), Point(20, time=clock("18:00"))), laid=(Laid(TIMES, "half"),)
    )
    day = utc("2026-06-15 00:00")
    hours = datetime.timedelta(hours=1)
    assert curve(method, day, day + 24 * hours, methods=among(half_day)) == [
        (day, 20.0),
        (day + 6 * hours, 20.0),
        (day + 6 * hours, 10.0),
        (day + 12 * hours, 10.0),
        (day + 12 * hours, 5.0),
        (day + 18 * hours, 5.0),
        (day + 18 * hours, 10.0),
        (day + 24 * hours, 10.0),
    ]


def test_the_points_to_draw_are_spread_where_one_laid_over_follows_a_shape():
    wave = Schedule(Cycle.DAY, shape=Sine(50, 1, 0, 50), id="wave", name="Wave")
    method = Schedule(
        Cycle.DAY, (Point(10, time=clock("00:00")), Point(20, time=clock("09:00"))), laid=(Laid(TIMES, "wave"),)
    )
    day = utc("2026-06-15 00:00")
    drawn = curve(method, day, day + datetime.timedelta(days=1), methods=among(wave), spread=4)
    hours = [(when - day).total_seconds() / 3600 for when, _ in drawn]
    assert hours == [0, 6, 9, 9, 12, 18, 24]
    assert [number for _, number in drawn] == pytest.approx(
        [5, 10, 10 * 0.8535533905932737, 20 * 0.8535533905932737, 10, 0, 10]
    )
    # A loop is drawn as it runs, with no value, and doesn't go around for ever
    one = steady(100, id="one", name="One", laid=(Laid(TIMES, "two"),))
    two = steady(100, id="two", name="Two", laid=(Laid(TIMES, "one"),))
    assert {number for _, number in curve(one, day, day + datetime.timedelta(days=1), methods=among(one, two))} == {
        None
    }


def test_a_method_missing_two_deep_is_said_with_the_one_its_missing_from():
    middle = steady(100, id="middle", name="Middle", laid=(Laid(TIMES, "gone"),))
    answer = value(steady(20, laid=(Laid(TIMES, "middle"),)), NOON, methods=among(middle))
    assert answer.why == "A method that's laid over 'Middle' isn't there any more"


def test_how_deep_counts_from_the_top_one_also_when_the_bottom_one_is_changed():
    # Ten deep as it is. One more laid over the last passes for the last alone, and would leave the
    # first eleven deep, where nobody saved anything wrong.
    ten = chain(MOST_DEEP)
    more = {**ten, "more": steady(50, id="more", name="More")}
    last = steady(50, id=str(MOST_DEEP), name=str(MOST_DEEP), laid=(Laid(TIMES, "more"),))
    with pytest.raises(
        MethodError, match="With the methods it's laid over itself, more than 10 are laid over each other"
    ):
        check_laid(last, more)
    # In the middle of a shorter chain there's room for it
    five = {**chain(5), "more": steady(50, id="more", name="More")}
    check_laid(steady(50, id="5", name="5", laid=(Laid(TIMES, "more"),)), five)
    # Two that lead to each other above it don't keep the check going
    one = steady(100, id="one", name="One", laid=(Laid(TIMES, "two"), Laid(TIMES, "low")))
    two = steady(100, id="two", name="Two", laid=(Laid(TIMES, "one"),))
    low = steady(100, id="low", name="Low", laid=(Laid(TIMES, "more"),))
    with pytest.raises(MethodError, match="more than 10 are laid over each other"):
        check_laid(low, among(one, two, low, steady(50, id="more", name="More")))


def test_a_last_value_that_goes_on_goes_on_through_every_level():
    # Over A is L, whose last value goes on. Over L is X, and L says it's finished when X is.
    over = Schedule(
        Cycle.ONCE,
        (Point(50, LINE, at=datetime.datetime(2026, 6, 1)), Point(100, at=datetime.datetime(2026, 6, 16))),
        id="x",
        name="X",
    )
    middle = steady(100, id="l", name="L", laid=(Laid(TIMES, "x", After.FINISHED),))
    top = steady(80, laid=(Laid(TIMES, "l", After.LAST),))
    methods = among(over, middle)
    assert value(top, utc("2026-06-08 12:00"), methods=methods).value == pytest.approx(60)
    after = value(top, utc("2026-07-01 12:00"), methods=methods)
    assert (after.what, after.value, after.finishes) == (Is.VALUE, 80, None)
    # Asked by itself, L is finished when X is, as it says
    alone = value(middle, utc("2026-07-01 12:00"), methods=methods)
    assert (alone.what, alone.why) == (Is.FINISHED, "'X' has finished")
    # And a top that says the whole is finished with L is finished with X
    strict = steady(80, laid=(Laid(TIMES, "l", After.FINISHED),))
    assert value(strict, utc("2026-07-01 12:00"), methods=methods).what is Is.FINISHED
    assert value(strict, utc("2026-06-08 12:00"), methods=methods).finishes == utc("2026-06-16 00:00")


def test_what_the_whole_is_when_its_own_value_isnt_a_number():
    ended = Schedule(
        Cycle.ONCE,
        (Point(50, at=datetime.datetime(2026, 6, 1)), Point(100, at=datetime.datetime(2026, 6, 2))),
        id="ended",
        name="Ended",
    )
    empty = Schedule(Cycle.DAY, id="moon", name="Moon")
    # Its own nothing, with one laid over that has finished: it's over
    nothing = steady(None, laid=(Laid(TIMES, "ended", After.FINISHED),))
    assert value(nothing, NOON, methods=among(ended)).what is Is.FINISHED
    assert value(steady(None, laid=(Laid(TIMES, "ended"),)), NOON, methods=among(ended)).what is Is.NOTHING
    # Not started itself, with one laid over that has no value: what can't be said comes first
    unstarted = Schedule(Cycle.EVERY, (Point(1),), length=3600, laid=(Laid(TIMES, "moon"),))
    answer = value(unstarted, NOON, methods=among(empty))
    assert (answer.what, answer.why) == (Is.NO_VALUE, "'Moon': It has no points yet")
    # Not started itself, with one laid over that has finished: not started
    waiting = Schedule(Cycle.EVERY, (Point(1),), length=3600, laid=(Laid(TIMES, "ended", After.FINISHED),))
    assert value(waiting, NOON, methods=among(ended)).what is Is.NOT_STARTED


def test_a_chain_of_thousands_is_refused_in_words():
    long = chain(3000)
    with pytest.raises(MethodError, match="More than 10 methods are laid over each other"):
        check_laid(long["0"], long)
    assert value(long["0"], NOON, methods=long).why == "More than 10 methods are laid over each other"
    day = utc("2026-06-15 00:00")
    assert {number for _, number in curve(long["0"], day, day + datetime.timedelta(days=1), methods=long)} == {None}


def test_a_method_missing_two_deep_is_refused_too():
    middle = steady(100, id="middle", name="Middle", laid=(Laid(TIMES, "gone"),))
    with pytest.raises(MethodError, match="A method that's laid over 'Middle' isn't there any more"):
        check_laid(steady(20, laid=(Laid(TIMES, "middle"),)), among(middle))


@pytest.mark.parametrize(
    ("schedule", "says"),
    [
        (Schedule(Cycle.DAY, (Point(True),), on_off=True, kind="temperature"), "On and off is no kind of measurement"),
        (Schedule(Cycle.DAY, (Point(True),), on_off=True, difference=True), "On and off is no kind of measurement"),
        (Schedule(Cycle.DAY, (Point(1),), difference=True), "Only values of a kind of measurement can be differences"),
    ],
)
def test_what_a_methods_values_cant_be(schedule, says):
    with pytest.raises(MethodError, match=says):
        check(schedule)
    assert says in value(schedule, NOON).why


def test_a_cycle_of_a_second_over_a_year_is_counted_and_not_listed():
    began = datetime.datetime.now(UTC)
    year = datetime.timedelta(days=365)
    quick = Schedule(Cycle.EVERY, (Point(1), Point(2, after=0.5)), length=1, start=utc("2026-01-01 00:00"))
    with pytest.raises(TooMuchToDraw):
        curve(quick, utc("2026-01-01 00:00"), utc("2026-01-01 00:00") + year)
    wave = Schedule(Cycle.EVERY, shape=Sine(1, 1, 0, 0), length=1, start=utc("2026-01-01 00:00"))
    assert len(curve(wave, utc("2026-01-01 00:00"), utc("2026-01-01 00:00") + year, spread=100)) == 101
    assert datetime.datetime.now(UTC) - began < datetime.timedelta(seconds=2)
