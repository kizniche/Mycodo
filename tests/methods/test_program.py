"""A program: its steps, the place it's at, and what it gives.

Mycodo 8's duration method gave the numbers of the first test, for the same rows.
"""

import dataclasses
import datetime
import itertools
import json
import math
from zoneinfo import ZoneInfo

import pytest

from mycodo import methods as calculation
from mycodo.methods import (
    MOST_DEEP,
    After,
    Answer,
    Counted,
    Cycle,
    Does,
    End,
    Ended,
    Ends,
    How,
    Is,
    Laid,
    MethodError,
    Passed,
    Place,
    Point,
    Program,
    Record,
    Repeat,
    Schedule,
    Step,
    Then,
    TooMuchToDraw,
    at_day,
    band,
    begin,
    carried,
    check,
    check_laid,
    counts_from_start,
    curve,
    freeze,
    next_step,
    over_in,
    place,
    previous_step,
    resume,
    settled,
    shifted,
    value,
    where,
)

UTC = datetime.UTC
NEW_YORK = ZoneInfo("America/New_York")
HOUR = 3600.0
SIX = datetime.time(6)


def at(text: str, zone: datetime.tzinfo = NEW_YORK) -> datetime.datetime:
    return datetime.datetime.fromisoformat(text).replace(tzinfo=zone)


def after(start: datetime.datetime, seconds: float = 0.0, *, hours: float = 0.0) -> datetime.datetime:
    """So long after a moment in real time, which adding to a time with a zone isn't."""
    later = start.astimezone(UTC) + datetime.timedelta(seconds=seconds, hours=hours)
    return later.astimezone(start.tzinfo)


def stands(program: Program, record: Record, when: datetime.datetime, day_begins: datetime.time | None = None) -> Place:
    return place(program, record, when, day_begins)


def given(program: Program, record: Record, when: datetime.datetime, **more: object) -> Answer:
    return value(program, when, place=place(program, record, when), **more)  # type: ignore[arg-type]


START = at("2026-06-01 12:00")
# Mycodo 8's rows (600 s, 20 to 30), (300 s, 30 to 30), (600 s, 25 to 20)
EIGHT = Program(
    id="eight",
    name="Eight",
    steps=(
        Step("a", "Up", length=600, does=Does.LINE, value=20.0),
        Step("b", "Rest", length=300, value=30.0),
        Step("c", "Down", length=600, does=Does.LINE, value=25.0),
        Step("d", "End", length=0, value=20.0),
    ),
)


@pytest.mark.parametrize(
    "seconds, mycodo_8",
    [
        (0, 20.0),
        (137.5, 22.291666666666668),
        (300, 25.0),
        (600, 30.0),
        (754.25, 30.0),
        (900, 25.0),
        (1200, 22.5),
        (1499, 20.008333333333333),
        (1500, None),
        (1600, None),
    ],
)
def test_steps_give_what_mycodo_8s_duration_method_gives(seconds, mycodo_8):
    check(EIGHT)
    answer = given(EIGHT, begin(START), after(START, seconds))
    if mycodo_8 is None:
        assert answer.what is Is.FINISHED
        assert answer.finishes == after(START, 1500)
    else:
        assert answer.what is Is.VALUE
        assert answer.value == pytest.approx(mycodo_8, rel=1e-12)


def test_a_place_is_walked_forward_and_says_the_steps_it_passed():
    found = stands(EIGHT, begin(START), after(START, 700))
    assert found.what is Is.VALUE
    assert (found.index, found.step_time, found.time) == (1, 100.0, 700.0)
    assert found.ends == after(START, 900)
    assert found.passed == (Passed("a", 0, 0, START.astimezone(UTC), after(START, 600), "Up"),)
    assert (found.record.step, found.record.number, found.record.entered) == ("b", 1, after(START, 600))

    # Walked again from where it stands, nothing is passed twice
    again = stands(EIGHT, found.record, after(START, 700))
    assert again.record == found.record
    assert again.passed == ()

    over = stands(EIGHT, begin(START), after(START, 1600))
    assert over.what is Is.FINISHED
    assert [each.step for each in over.passed] == ["a", "b", "c", "d"]
    assert over.record.finished == after(START, 1500)
    assert over.time == 1500.0
    assert over.ends is None


def test_what_an_answer_says_of_where_the_program_stands():
    answer = given(EIGHT, begin(START), after(START, 137.5))
    assert answer.moving
    assert answer.next_change == after(START, 600)
    found = answer.stands
    assert found is not None
    assert (found.step, found.number, found.of, found.name, found.round) == ("a", 1, 4, "Up", 1)
    assert found.ends == after(START, 600)
    assert not found.frozen and not found.waiting
    # A program of minutes has no days to show
    assert (found.day, found.days, found.run_day, found.run_days) == (0, 0, 0, 0)
    assert Answer.from_plain(json.loads(json.dumps(answer.plain()))) == answer


def test_before_it_starts_and_without_steps():
    assert given(EIGHT, begin(START), after(START, -1)).what is Is.NOT_STARTED
    assert given(EIGHT, Record(), START).what is Is.NOT_STARTED
    alone = value(EIGHT, START)
    assert (alone.what, alone.why) == (Is.NOT_STARTED, "It hasn't started")
    empty = given(Program(id="none"), begin(START), START)
    assert (empty.what, empty.why) == (Is.NO_VALUE, "It has no steps yet")


def test_each_way_it_can_end():
    late = after(START, 5000)
    goes_on = dataclasses.replace(EIGHT, end=End.LAST)
    answer = given(goes_on, begin(START), late)
    assert (answer.what, answer.value, answer.moving) == (Is.VALUE, 20.0, False)
    assert answer.stands is not None and answer.stands.number == 4

    typed = dataclasses.replace(EIGHT, end=End.VALUE, end_value=5.0)
    assert given(typed, begin(START), late).value == 5.0
    assert given(typed, begin(START), after(START, 1499)).value == pytest.approx(20.008333333333333)


def test_a_number_of_times():
    twice = dataclasses.replace(EIGHT, repeat=Repeat.TIMES, times=2)
    answer = given(twice, begin(START), after(START, 1500 + 137.5))
    assert answer.value == pytest.approx(22.291666666666668)
    assert answer.stands is not None and answer.stands.round == 2
    over = stands(twice, begin(START), after(START, 3100))
    assert over.what is Is.FINISHED
    assert over.record.finished == after(START, 3000)
    assert [(each.step, each.round) for each in over.passed][-4:] == [("a", 1), ("b", 1), ("c", 1), ("d", 1)]
    assert over.time == 3000.0


PULSE = Program(
    id="pulse",
    steps=(Step("low", length=30, value=20.0), Step("high", length=30, value=30.0)),
    repeat=Repeat.FOREVER,
)


def test_forever_after_a_year_off_passes_whole_rounds_by_dividing():
    year = 365 * 86400
    found = stands(PULSE, begin(START), after(START, year + 45))
    assert found.record.round == year // 60
    assert (found.index, found.step_time, found.time) == (1, 15.0, year + 45.0)
    # The first round, the last whole one and the step before this: not half a million rounds
    assert len(found.passed) == 5
    assert found.passed[-1] == Passed("low", 0, year // 60, after(START, year), after(START, year + 30))
    assert value(PULSE, after(START, year + 45), place=found).value == 30.0


def test_dividing_gives_the_place_that_walking_every_step_gives():
    for seconds in (59.5, 60, 3600, 3629.999999, 3630, 86399.25):
        when = after(START, seconds)
        divided = place(PULSE, begin(START), when)
        walked = place(PULSE, begin(START), when, whole_rounds=False)
        assert divided.record == walked.record
        assert (divided.index, divided.step_time, divided.time) == (walked.index, walked.step_time, walked.time)


def test_for_so_long_ends_in_the_middle_of_a_round():
    so_long = dataclasses.replace(EIGHT, repeat=Repeat.FOR, lasts=2000.0, end=End.LAST)
    assert given(so_long, begin(START), after(START, 1999)).value == pytest.approx(20 + 10 * 499 / 600)
    over = stands(so_long, begin(START), after(START, 2500))
    assert over.what is Is.FINISHED
    assert over.record.finished == after(START, 2000)
    assert (over.record.step, over.record.round, over.time) == ("a", 1, 2000.0)
    # Its last value goes on: where the line stood when the time was up
    assert value(so_long, after(START, 2500), place=over).value == pytest.approx(20 + 10 * 500 / 600)
    # The step it was in then isn't among those it passed
    last = over_in(so_long, over.record)
    assert last == Passed("a", 0, 1, over.record.entered, after(START, 2000), "Up", ended=Ended.PROGRAM)
    assert last not in over.passed
    assert over_in(so_long, stands(so_long, begin(START), after(START, 1999)).record) is None
    assert over_in(dataclasses.replace(so_long, steps=so_long.steps[1:]), over.record) is None


def test_for_so_long_that_a_step_of_days_is_past_when_its_entered():
    # Entered at 15:12 with days that change at 06:00, the step begins 9 hours along: more than the 700 seconds
    short = Program(
        id="short",
        steps=(
            Step("d", length=2, counted=Counted.DAYS, does=Does.LINE, value=18.0),
            Step("e", length=86400, value=38.0),
        ),
        repeat=Repeat.FOR,
        lasts=700.0,
        end=End.LAST,
    )
    found = stands(short, begin(ENTERED), ENTERED, SIX)
    assert found.what is Is.FINISHED
    assert (found.step_time, found.time) == (700.0, 700.0)
    # It stands where its time ran out, for itself and for what reads by it
    where_it_ran_out = pytest.approx(18 + 20 * 700 / 172800)
    assert value(short, ENTERED, place=found).value == where_it_ran_out
    assert value(short, ENTERED, by=found).value == where_it_ran_out


def test_until_a_date_ends_in_the_middle_of_a_step():
    until = dataclasses.replace(EIGHT, repeat=Repeat.UNTIL, until=after(START, 700))
    found = stands(until, begin(START), after(START, 650))
    assert found.ends == after(START, 700)
    assert value(until, after(START, 650), place=found).value == 30.0
    over = stands(until, begin(START), after(START, 700))
    assert over.what is Is.FINISHED
    assert over.record.finished == after(START, 700)


def a(**more: object) -> Step:
    return Step("a", **{"length": 60, "value": 1.0, **more})  # type: ignore[arg-type]


def b(**more: object) -> Step:
    return Step("b", **{"length": 60, "value": 2.0, **more})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "program, says, row",
    [
        (Program(steps=(Step("", value=1.0),)), "Step 1 has no ID", 1),
        (Program(steps=(a(), a())), "Steps 1 and 2 have the same ID", 2),
        (Program(steps=(a(length=-1),)), "Step 1 needs a length of 0 or more", 1),
        (Program(steps=(a(length=float("inf")),)), "Step 1 needs a length of 0 or more", 1),
        (Program(steps=(a(counted=Counted.DAYS, length=1.5),)), "a whole number of them", 1),
        (Program(steps=(a(counted=Counted.DAYS, length=0),)), "a whole number of them", 1),
        (Program(steps=(a(does=Does.FOLLOW),)), "follows a schedule, and none is picked", 1),
        (Program(steps=(a(), b(does=Does.LINE))), "Step 2 is the last, so it can only stay", 2),
        (Program(steps=(a(does=Does.LINE, value=None), b())), '"nothing from here", so it can only stay', 1),
        (Program(steps=(a(does=Does.LINE), b(value=None))), 'step 2, which says "nothing from here"', 1),
        (Program(steps=(a(does=Does.LINE), b(does=Does.FOLLOW, schedule="s"))), "which follows a schedule", 1),
        (Program(steps=(a(does=Does.LINE, value=True), b(value=False)), on_off=True), "on and off can only stay", 1),
        (Program(steps=(a(value=True),)), "Step 1", 1),
        (Program(steps=(a(value=1.0),), on_off=True), "Step 1", 1),
        (Program(steps=(a(value=float("nan")),)), "Step 1", 1),
        (Program(steps=(a(value=50.0),), highest=40.0), "Step 1", 1),
        (Program(steps=(a(),), repeat=Repeat.TIMES, times=0), "a whole number of times", None),
        (Program(steps=(a(),), repeat=Repeat.FOR), "has to be more than 0", None),
        (Program(steps=(a(),), repeat=Repeat.UNTIL), "until a date, which it needs", None),
        (Program(steps=(a(),), repeat=Repeat.UNTIL, until=datetime.datetime(2027, 1, 1)), "with its zone", None),
        (Program(steps=(a(length=0.5),), repeat=Repeat.FOREVER), "lasts at least a second", None),
        (Program(steps=(a(),), end=End.VALUE), "and has none", None),
        (Program(steps=(a(),), lowest=5.0, highest=1.0), "lowest value is above its highest", None),
        (Program(steps=(a(),), difference=True), "Only values of a kind of measurement", None),
    ],
)
def test_what_a_program_cant_be(program, says, row):
    with pytest.raises(MethodError, match=says) as refused:
        check(program)
    assert refused.value.row == row
    # And asked for a value all the same, it has none, in the same words
    answer = given(program, begin(START), START)
    assert answer.what is Is.NO_VALUE
    assert says in answer.why


def test_what_a_program_can_be():
    check(Program())
    # A round of no time is no trouble where it runs once, or where a step waits
    check(Program(steps=(a(length=0), b(length=0))))
    check(Program(steps=(a(length=0, ends=Ends.USER),), repeat=Repeat.FOREVER))
    check(Program(steps=[a(value=True), b(value=None)], on_off=True))
    # Steps given as a list are kept as a tuple, so a program can be a key
    assert {Program(steps=[a()]): 1}[Program(steps=(a(),))] == 1


def test_the_step_at_a_time_of_the_programs_own():
    def spot(program: Program, time: float, **more: bool) -> tuple[int, int, float, bool]:
        found = where(program, time, **more)
        return found.index, found.round, found.time, found.finished

    assert spot(EIGHT, 0) == (0, 0, 0.0, False)
    assert spot(EIGHT, 600) == (1, 0, 0.0, False)
    assert spot(EIGHT, 600, before=True) == (0, 0, 600.0, False)
    # At its end it's over, after its last step; from before it's at the end of the last that lasts
    assert spot(EIGHT, 1500) == (3, 0, 0.0, True)
    assert spot(EIGHT, 1500, before=True) == (2, 0, 600.0, False)
    assert spot(EIGHT, 99999) == (3, 0, 0.0, True)

    # A step that lasts 0 is a jump: it's never the one a time is in
    jump = Program(steps=(a(length=10), b(length=0), Step("c", length=10, value=3.0)), repeat=Repeat.FOREVER)
    assert spot(jump, 10) == (2, 0, 0.0, False)
    assert spot(jump, 10, before=True) == (0, 0, 10.0, False)
    assert spot(jump, 20) == (0, 1, 0.0, False)
    assert spot(jump, 20, before=True) == (2, 0, 10.0, False)
    assert spot(jump, 45) == (0, 2, 5.0, False)

    twice = dataclasses.replace(EIGHT, repeat=Repeat.TIMES, times=2)
    assert spot(twice, 1500) == (0, 1, 0.0, False)
    assert spot(twice, 3000) == (3, 1, 0.0, True)
    so_long = dataclasses.replace(EIGHT, repeat=Repeat.FOR, lasts=2000.0)
    assert spot(so_long, 2000) == (0, 1, 500.0, True)


def test_a_finished_place_and_a_reader_by_its_time_stand_at_the_same_step():
    # A step of no time at the end is the one a place finishes in, and the one a reader finishes in
    ends_in_a_jump = Program(id="j", steps=(a(length=10), b(length=0)), end=End.LAST)
    late = after(START, 50)
    found = stands(ends_in_a_jump, begin(START), late)
    assert value(ends_in_a_jump, late, place=found).value == 2.0
    assert value(ends_in_a_jump, late, by=found).value == 2.0


# Three days of growth up to flowering, then two of flowering
GROW = Program(
    id="grow",
    steps=(
        Step("veg", "Veg", length=3, counted=Counted.DAYS, does=Does.LINE, value=20.0),
        Step("flower", "Flower", length=2, counted=Counted.DAYS, value=26.0),
    ),
    end=End.LAST,
)
ENTERED = at("2026-06-01 15:12")


def test_a_step_of_days_entered_in_the_middle_of_one_has_a_short_first_day():
    def now(text: str) -> Place:
        return stands(GROW, begin(ENTERED), at(text), SIX)

    first = now("2026-06-01 15:12")
    # With days that change at 06:00, a line in a step entered at 15:12 begins 9 hours and 12 minutes along
    assert (first.day, first.step_time) == (1, 9.2 * HOUR)
    assert first.ends == at("2026-06-04 06:00")
    assert value(GROW, ENTERED, place=first).value == pytest.approx(20 + 6 * 9.2 / 72)

    assert now("2026-06-02 05:59").day == 1
    second = now("2026-06-02 06:00")
    assert (second.day, second.step_time) == (2, 24 * HOUR)
    assert now("2026-06-04 05:59").day == 3

    flower = now("2026-06-04 06:00")
    assert (flower.index, flower.day, flower.step_time, flower.time) == (1, 1, 0.0, 72 * HOUR)
    assert flower.record.entered == at("2026-06-04 06:00")
    assert flower.ends == at("2026-06-06 06:00")

    over = now("2026-06-06 06:00")
    assert over.what is Is.FINISHED
    assert over.time == 120 * HOUR


def test_the_days_an_answer_shows():
    def shows(text: str) -> tuple[int, int, int, int]:
        when = at(text)
        found = value(GROW, when, place=place(GROW, begin(ENTERED), when, SIX)).stands
        assert found is not None
        return found.day, found.days, found.run_day, found.run_days

    assert shows("2026-06-02 15:12") == (2, 3, 2, 5)
    assert shows("2026-06-04 07:00") == (1, 2, 4, 5)
    assert shows("2026-06-09 07:00") == (2, 2, 5, 5)


def test_without_a_setting_a_day_begins_at_the_time_of_day_the_program_began():
    found = stands(GROW, begin(ENTERED), at("2026-06-02 15:11"))
    assert (found.day, found.ends) == (1, at("2026-06-04 15:12"))
    assert stands(GROW, begin(ENTERED), at("2026-06-02 15:12")).day == 2


ONE_DAY = Program(
    id="day",
    steps=(
        Step("one", length=1, counted=Counted.DAYS, does=Does.LINE, value=0.0),
        Step("two", length=1, counted=Counted.DAYS, value=24.0),
    ),
)


def test_a_step_of_days_across_the_clocks_going_back():
    # The day of 25 hours: it's over when the day changes, not an hour before
    start = at("2026-10-31 12:00")
    found = stands(ONE_DAY, begin(start), after(start, hours=24.5))
    assert found.index == 0
    assert found.ends == at("2026-11-01 12:00") == after(start, hours=25)
    # Its time is never more than 24 hours for a day
    assert found.step_time == 24 * HOUR
    assert stands(ONE_DAY, begin(start), after(start, hours=25)).index == 1


def test_a_step_of_days_across_the_clocks_going_forward():
    start = at("2026-03-07 12:00")
    found = stands(ONE_DAY, begin(start), after(start, hours=22.5))
    assert (found.index, found.step_time) == (0, 22.5 * HOUR)
    assert found.ends == at("2026-03-08 12:00") == after(start, hours=23)
    assert stands(ONE_DAY, begin(start), after(start, hours=23)).index == 1


def test_a_day_that_begins_at_a_time_the_clock_skips_begins_when_it_jumps():
    start = at("2026-03-07 12:00")
    found = stands(ONE_DAY, begin(start), start, datetime.time(2, 30))
    assert found.ends == at("2026-03-08 03:00")


def test_a_step_of_days_beside_a_step_of_hours():
    mixed = Program(
        id="mixed",
        steps=(
            Step("d1", length=1, counted=Counted.DAYS, value=1.0),
            Step("h", length=6 * HOUR, value=2.0),
            Step("d2", length=1, counted=Counted.DAYS, value=3.0),
        ),
    )
    start = at("2026-06-01 10:00")

    def now(text: str) -> Place:
        return stands(mixed, begin(start), at(text), SIX)

    assert now("2026-06-02 05:59").index == 0
    hours = now("2026-06-02 09:00")
    assert (hours.index, hours.step_time, hours.ends) == (1, 3 * HOUR, at("2026-06-02 12:00"))
    # Entered at noon, the day after it changes at 06:00 all the same: its one day is short
    last = now("2026-06-02 13:00")
    assert (last.index, last.day, last.ends) == (2, 1, at("2026-06-03 06:00"))
    assert last.time == (24 + 6 + 7) * HOUR
    assert now("2026-06-03 06:00").what is Is.FINISHED


def test_frozen_over_two_nights_the_days_dont_count():
    frozen = freeze(GROW, begin(ENTERED), at("2026-06-02 20:00"), SIX)
    assert (frozen.day, frozen.step_time, frozen.frozen, frozen.ends) == (2, 38 * HOUR, True, None)

    still = stands(GROW, frozen.record, at("2026-06-04 10:00"), SIX)
    assert (still.index, still.day, still.step_time, still.frozen) == (0, 2, 38 * HOUR, True)
    answer = value(GROW, at("2026-06-04 10:00"), place=still)
    assert answer.value == pytest.approx(20 + 6 * 38 / 72)
    assert not answer.moving
    assert answer.stands is not None and answer.stands.frozen and answer.stands.ends is None

    going = resume(GROW, still.record, at("2026-06-04 10:00"), SIX)
    # Still day 2, at the time of day it is now, and two days are left after today
    assert (going.day, going.step_time, going.frozen) == (2, 28 * HOUR, False)
    assert going.ends == at("2026-06-06 06:00")
    assert stands(GROW, going.record, at("2026-06-05 06:00"), SIX).day == 3
    assert stands(GROW, going.record, at("2026-06-06 06:00"), SIX).index == 1


def test_a_freeze_of_five_hours_in_a_day_moves_nothing_in_a_step_of_days():
    frozen = freeze(GROW, begin(ENTERED), at("2026-06-02 10:00"), SIX)
    going = resume(GROW, frozen.record, at("2026-06-02 15:00"), SIX)
    assert (going.day, going.ends) == (2, at("2026-06-04 06:00"))


def test_a_freeze_moves_a_step_of_exact_time_by_as_long_as_it_stood():
    frozen = freeze(EIGHT, begin(START), after(START, 100))
    still = stands(EIGHT, frozen.record, after(START, 500))
    assert (still.step_time, still.time, still.frozen, still.ends) == (100.0, 100.0, True, None)
    answer = value(EIGHT, after(START, 500), place=still)
    assert answer.value == pytest.approx(20 + 10 * 100 / 600)
    assert not answer.moving

    going = resume(EIGHT, still.record, after(START, 500))
    assert going.ends == after(START, 1000)
    assert stands(EIGHT, going.record, after(START, 600)).step_time == 200.0
    # Frozen or resumed twice, it's as it was
    assert freeze(EIGHT, frozen.record, after(START, 300)).record == frozen.record
    assert resume(EIGHT, going.record, after(START, 600)).record == going.record


WAITS = Program(
    id="waits",
    steps=(
        Step("heat", "Heat", length=600, does=Does.LINE, value=20.0, ends=Ends.USER),
        Step("rest", "Rest", length=300, value=30.0),
    ),
)
# What reads by a run has steps of its own
READER = Program(id="reader", steps=(Step("r1", length=600, value=1.0), Step("r2", length=300, value=2.0)))


def test_a_step_that_waits_stands_at_its_end_until_the_user_says_next():
    waiting = stands(WAITS, begin(START), after(START, 5000))
    assert (waiting.index, waiting.waiting, waiting.step_time, waiting.time) == (0, True, 600.0, 600.0)
    assert waiting.ends is None
    assert waiting.passed == ()
    answer = value(WAITS, after(START, 5000), place=waiting)
    # The line's end, and not yet the next step
    assert (answer.value, answer.moving) == (30.0, False)
    assert answer.stands is not None
    assert (answer.stands.number, answer.stands.waiting) == (1, True)

    # A reader gets the end of the step from before it
    assert value(READER, after(START, 5000), by=waiting).value == 1.0

    gone_on = next_step(WAITS, waiting.record, after(START, 5000))
    assert (gone_on.index, gone_on.waiting, gone_on.time) == (1, False, 600.0)
    heated = Passed("heat", 0, 0, START.astimezone(UTC), after(START, 5000), "Heat", ended=Ended.NEXT)
    assert gone_on.passed == (heated,)
    assert gone_on.record.entered == after(START, 5000)
    assert gone_on.ends == after(START, 5300)
    assert value(READER, after(START, 5000), by=gone_on).value == 2.0
    assert stands(WAITS, gone_on.record, after(START, 5300)).what is Is.FINISHED


def test_next_step_before_a_steps_time_is_over_and_at_the_last_step():
    early = next_step(EIGHT, begin(START), after(START, 100))
    assert (early.index, early.step_time, early.time) == (1, 0.0, 600.0)
    assert early.ends == after(START, 400)
    last = stands(EIGHT, begin(START), after(START, 1000))
    over = next_step(EIGHT, last.record, after(START, 1000))
    # After the step it was in comes the jump at the end, and the program is over with it
    assert over.what is Is.FINISHED
    assert [each.step for each in over.passed] == ["c", "d"]
    assert over.record.finished == after(START, 1000)
    assert next_step(EIGHT, over.record, after(START, 1100)).record == over.record


def test_previous_step_goes_to_the_beginning_of_the_step_before():
    back = previous_step(EIGHT, begin(START), after(START, 700))
    assert (back.index, back.step_time, back.time) == (0, 0.0, 0.0)
    assert back.record.entered == after(START, 700)
    assert [each.step for each in back.passed] == ["a"]
    # In the first step, to its own beginning
    again = previous_step(EIGHT, back.record, after(START, 800))
    assert (again.index, again.step_time) == (0, 0.0)
    assert again.record.entered == after(START, 800)


def test_a_reader_by_a_runs_time_when_its_finished_and_over_a_repeat():
    finished = stands(WAITS, next_step(WAITS, begin(START), after(START, 10)).record, after(START, 400))
    assert finished.what is Is.FINISHED
    assert finished.time == 900.0
    # Its end, from after it: a reader of that length is over too, and a longer one isn't
    assert value(READER, after(START, 400), by=finished).what is Is.FINISHED
    longer = Program(id="longer", steps=(Step("r1", length=900, value=1.0), Step("r2", length=300, value=2.0)))
    assert value(longer, after(START, 400), by=finished).value == 2.0

    # Over a repeat the run's time goes on counting
    run = stands(PULSE, begin(START), after(START, 1000))
    assert run.time == 1000.0
    assert value(READER, after(START, 1000), by=run).what is Is.FINISHED
    assert value(dataclasses.replace(READER, repeat=Repeat.TIMES, times=2), after(START, 1000), by=run).value == 1.0

    not_yet = stands(PULSE, begin(START), after(START, -5))
    waiting = value(READER, after(START, -5), by=not_yet)
    assert (waiting.what, waiting.why) == (Is.NOT_STARTED, "What it reads by hasn't started")


def test_a_run_that_cant_say_where_it_is_gives_its_reader_no_value():
    broken = Program(id="broken", steps=(Step("", value=1.0),))
    found = stands(broken, begin(START), START)
    answer = value(READER, START, by=found)
    assert answer.what is Is.NO_VALUE
    assert "Step 1 has no ID" in answer.why
    # Also a program that's laid over what's read
    scaled = dataclasses.replace(STEADY, laid=(Laid(How.TIMES, "dim"),))
    answer = value(scaled, START, by=found, methods={"dim": DIM})
    assert answer.what is Is.NO_VALUE
    assert "can't say where it is: Step 1 has no ID" in answer.why


def test_a_changed_program_leaves_the_place_in_its_step():
    at_754 = after(START, 754.25)
    record = stands(EIGHT, begin(START), at_754).record
    assert (record.step, record.number) == ("b", 1)

    # A step put in before it: the same step, under another number, with its time in it
    put_in = dataclasses.replace(EIGHT, steps=(Step("new", length=50, value=1.0), *EIGHT.steps))
    found = stands(put_in, record, at_754)
    assert (found.index, found.record.step, found.record.number, found.step_time) == (2, "b", 2, 154.25)
    assert found.time == 50 + 600 + 154.25

    # Its step taken out: the step that's now at its number begins
    taken_out = dataclasses.replace(EIGHT, steps=tuple(step for step in EIGHT.steps if step.id != "b"))
    found = stands(taken_out, record, at_754)
    assert (found.index, found.record.step, found.step_time) == (1, "c", 0.0)
    assert found.record.entered == at_754

    # And with no step at its number, it's over
    only = dataclasses.replace(EIGHT, steps=(Step("a", length=600, value=20.0),))
    found = stands(only, record, at_754)
    assert found.what is Is.FINISHED
    assert found.record.finished == at_754


def test_a_step_made_shorter_than_the_time_in_it_is_over_at_the_change():
    at_754 = after(START, 754.25)
    shorter = dataclasses.replace(
        EIGHT, steps=tuple(dataclasses.replace(step, length=100) if step.id == "b" else step for step in EIGHT.steps)
    )
    # What's counted is written into the record before the change, so the next step begins at the change
    record = settled(EIGHT, begin(START), at_754)
    assert (record.counted, record.counting_since) == (154.25, at_754)
    found = stands(shorter, record, at_754)
    assert (found.index, found.step_time, found.record.entered) == (2, 0.0, at_754)
    # Made longer, the step goes on with its time in it
    longer = dataclasses.replace(
        EIGHT, steps=tuple(dataclasses.replace(step, length=900) if step.id == "b" else step for step in EIGHT.steps)
    )
    found = stands(longer, record, after(START, 800))
    assert (found.index, found.step_time, found.ends) == (1, 200.0, after(START, 1500))


def test_the_record_as_plain_data():
    record = freeze(GROW, begin(ENTERED), at("2026-06-02 20:00"), SIX).record
    record = dataclasses.replace(record, more={"reached": 21.5})
    again = Record.from_plain(json.loads(json.dumps(record.plain())))
    assert again == record
    # What's missing or isn't what it should be has its default
    assert Record.from_plain({}) == Record()
    odd = Record.from_plain({"began": "yesterday", "number": -3, "round": "2", "counted": "x", "more": 7, "waiting": 1})
    assert odd == Record()
    # A time without a zone isn't one
    assert Record.from_plain({"began": "2026-06-01T12:00:00"}).began is None


DAILY = Schedule(
    Cycle.DAY,
    (Point(25.0, time=datetime.time(8)), Point(18.0, time=datetime.time(20))),
    id="daily",
    name="Day and night",
)
FOLLOWS = Program(
    id="follows",
    steps=(
        Step("s1", length=2, counted=Counted.DAYS, does=Does.FOLLOW, schedule="daily"),
        Step("s2", length=1, counted=Counted.DAYS, value=10.0),
    ),
)


def test_a_step_follows_a_schedule():
    methods = {"daily": DAILY}
    check(FOLLOWS)
    check_laid(FOLLOWS, methods)
    start = at("2026-06-01 06:00")

    def now(text: str) -> Answer:
        return value(FOLLOWS, at(text), place=place(FOLLOWS, begin(start), at(text)), methods=methods)

    assert now("2026-06-01 10:00").value == 25.0
    night = now("2026-06-01 22:00")
    assert night.value == 18.0
    # It changes when the schedule does, or when the step ends, whichever is first
    assert night.next_change == at("2026-06-02 08:00")
    assert now("2026-06-02 22:00").next_change == at("2026-06-03 06:00")
    assert now("2026-06-03 10:00").value == 10.0
    assert night.stands is not None and night.stands.number == 1


def test_a_cycle_of_any_length_in_a_step_counts_from_when_the_step_was_entered():
    every = Schedule(Cycle.EVERY, (Point(1.0, after=0), Point(2.0, after=50)), length=100, id="every")
    program = Program(
        id="p",
        steps=(Step("wait", length=130, value=0.0), Step("cycle", length=1000, does=Does.FOLLOW, schedule="every")),
    )

    def now(seconds: float) -> object:
        when = after(START, seconds)
        return value(program, when, place=place(program, begin(START), when), methods={"every": every}).value

    assert [now(130), now(179), now(180), now(230), now(280)] == [1.0, 1.0, 2.0, 1.0, 2.0]


def test_a_schedule_in_a_step_that_ran_once_goes_on_with_its_last_value():
    once = Schedule(Cycle.ONCE, (Point(5.0, at=datetime.datetime(2026, 1, 1)),), id="once")
    program = Program(id="p", steps=(Step("s", length=600, does=Does.FOLLOW, schedule="once"),))
    answer = value(program, START, place=place(program, begin(START), START), methods={"once": once})
    assert (answer.what, answer.value) == (Is.VALUE, 5.0)


@pytest.mark.parametrize(
    "methods, says",
    [
        ({}, "isn't there any more"),
        ({"daily": dataclasses.replace(EIGHT, id="daily")}, "Step 1 follows a program, which a step can't"),
        ({"daily": dataclasses.replace(DAILY, kind="temperature")}, "gives other values than the program"),
        (
            {"daily": Schedule(Cycle.DAY, (Point(True),), on_off=True, id="daily", name="Lights")},
            "'Lights' gives other values than the program",
        ),
    ],
)
def test_a_schedule_a_step_cant_follow(methods, says):
    with pytest.raises(MethodError, match=says) as refused:
        check_laid(FOLLOWS, methods)
    assert refused.value.row == 1
    answer = value(FOLLOWS, START, place=place(FOLLOWS, begin(START), START), methods=methods)
    assert answer.what is Is.NO_VALUE
    assert says.removeprefix("Step 1 ") in answer.why or "isn't there any more" in answer.why


DIM = Program(
    id="dim",
    name="Dim",
    steps=(Step("full", length=600, value=100.0), Step("half", length=300, value=50.0)),
)
STEADY = Schedule(Cycle.DAY, (Point(20.0),), id="steady", name="Steady")


def test_a_program_laid_over_a_schedule_goes_by_the_run_its_read_by():
    methods = {"dim": DIM}
    scaled = dataclasses.replace(STEADY, laid=(Laid(How.TIMES, "dim"),))
    check_laid(scaled, methods)
    run = begin(START)

    def now(seconds: float, method: Schedule = scaled) -> Answer:
        when = after(START, seconds)
        return value(method, when, by=place(EIGHT, run, when), methods=methods)

    assert now(100).value == 20.0
    assert now(700).value == 10.0
    # When it's over its last value goes on, or the whole is over, as its entry says
    assert now(1000).value == 10.0
    ends = dataclasses.replace(STEADY, laid=(Laid(How.TIMES, "dim", After.FINISHED),))
    over = now(1000, ends)
    assert (over.what, over.why) == (Is.FINISHED, "'Dim' has finished")

    alone = value(scaled, START, methods=methods)
    assert (alone.what, alone.why) == (Is.NOT_STARTED, "'Dim' hasn't started")


def test_a_schedule_laid_over_a_program_and_the_programs_lowest_and_highest():
    half = Schedule(Cycle.DAY, (Point(50.0),), id="half", name="Half")
    scaled = dataclasses.replace(EIGHT, laid=(Laid(How.TIMES, "half"),), lowest=11.0)
    check_laid(scaled, {"half": half})
    when = after(START, 300)
    answer = value(scaled, when, place=place(scaled, begin(START), when), methods={"half": half})
    assert (answer.value, answer.own) == (12.5, 25.0)
    assert answer.stands is not None and answer.stands.number == 1
    first = value(scaled, START, place=place(scaled, begin(START), START), methods={"half": half})
    assert (first.value, first.limit) == (11.0, "lowest")


def test_a_cycle_laid_over_a_program_counts_from_when_the_program_began():
    every = Schedule(Cycle.EVERY, (Point(100.0, after=0), Point(50.0, after=50)), length=100, id="every")
    scaled = dataclasses.replace(PULSE, laid=(Laid(How.TIMES, "every"),))
    when = after(START, 3060)
    # An hour in, in a step entered a minute ago: 60 seconds into its cycle by the program, not by the step
    answer = value(scaled, when, place=place(scaled, begin(START), when), methods={"every": every})
    assert (answer.own, answer.value) == (20.0, 10.0)


def test_a_step_that_says_nothing_from_here_and_on_and_off():
    rests = Program(id="rests", steps=(a(), b(value=None)))
    answer = given(rests, begin(START), after(START, 90))
    assert answer.what is Is.NOTHING
    assert answer.stands is not None and answer.stands.number == 2

    lights = Program(id="lights", steps=(a(value=True), b(value=False)), on_off=True)
    assert given(lights, begin(START), after(START, 30)).value is True
    assert given(lights, begin(START), after(START, 90)).value is False


def test_a_schedule_that_leads_back_through_a_step_is_a_loop():
    # The schedule is scaled by a program whose step follows that schedule
    loops = Program(id="loops", name="Loops", steps=(Step("s", length=600, does=Does.FOLLOW, schedule="steady"),))
    scaled = dataclasses.replace(STEADY, laid=(Laid(How.TIMES, "loops"),))
    methods = {"steady": scaled, "loops": loops}
    with pytest.raises(MethodError, match="leads back to itself"):
        check_laid(loops, methods)
    with pytest.raises(MethodError, match="leads back to itself"):
        check_laid(scaled, methods)
    when = after(START, 10)
    answer = value(loops, when, place=place(loops, begin(START), when), methods=methods)
    assert answer.what is Is.NO_VALUE
    assert "leads back to itself" in answer.why
    answer = value(scaled, when, by=place(loops, begin(START), when), methods=methods)
    assert answer.what is Is.NO_VALUE
    assert "leads back to itself" in answer.why


def chain(length: int) -> dict[str, Schedule]:
    """Schedules laid over each other: "0" has "1" laid over it, and so on."""
    methods = {}
    for number in range(length):
        laid = (Laid(How.TIMES, str(number + 1)),) if number + 1 < length else ()
        methods[str(number)] = Schedule(Cycle.DAY, (Point(100.0),), id=str(number), name=str(number), laid=laid)
    return methods


def test_a_schedule_in_a_step_is_a_level_of_how_deep_methods_hold_each_other():
    top = Program(id="top", steps=(Step("s", length=600, does=Does.FOLLOW, schedule="0"),))

    def now(methods: dict[str, Schedule]) -> Answer:
        return value(top, START, place=place(top, begin(START), START), methods=methods)

    fits = chain(MOST_DEEP)
    check_laid(top, fits)
    assert now(fits).value == 100.0

    too_deep = chain(MOST_DEEP + 1)
    with pytest.raises(MethodError, match=f"More than {MOST_DEEP}"):
        check_laid(top, too_deep)
    answer = now(too_deep)
    assert answer.what is Is.NO_VALUE
    assert f"More than {MOST_DEEP}" in answer.why
    # And from the other end: the last that holds another is that deep under the program
    with pytest.raises(MethodError, match=f"more than {MOST_DEEP}"):
        check_laid(too_deep[str(MOST_DEEP - 1)], {**too_deep, "top": top})
    check_laid(fits[str(MOST_DEEP - 2)], {**fits, "top": top})


def seconds(drawn: list[tuple[datetime.datetime, object]]) -> list[tuple[float, object]]:
    return [((when - START).total_seconds(), number) for when, number in drawn]


def test_a_program_is_drawn_by_where_its_steps_begin_with_both_sides_of_a_jump():
    drawn = curve(EIGHT, after(START, -100), after(START, 1700), record=begin(START))
    assert seconds(drawn) == [
        (-100.0, None),
        (0.0, None),
        (0.0, 20.0),
        # No jump where the line meets the step it goes to: one point
        (600.0, 30.0),
        (900.0, 30.0),
        (900.0, 25.0),
        (1500.0, 20.0),
        (1500.0, None),
        (1700.0, None),
    ]
    assert all(when.tzinfo is UTC for when, _ in drawn)


def test_a_program_is_drawn_from_its_record_as_it_goes_on_if_nobody_touches_it():
    frozen = freeze(EIGHT, begin(START), after(START, 100)).record
    flat = 20 + 10 * 100 / 600
    assert seconds(curve(EIGHT, START, after(START, 1700), record=frozen)) == [(0.0, flat), (1700.0, flat)]

    waiting = curve(WAITS, after(START, 300), after(START, 2000), record=begin(START))
    assert seconds(waiting) == [(300.0, 25.0), (600.0, 30.0), (2000.0, 30.0)]

    # In the middle of it, from the place it's at
    record = place(EIGHT, begin(START), after(START, 1000)).record
    assert seconds(curve(EIGHT, after(START, 1000), after(START, 1600), record=record)) == [
        (1000.0, pytest.approx(25 - 5 * 100 / 600)),
        (1500.0, 20.0),
        (1500.0, None),
        (1600.0, None),
    ]
    with pytest.raises(ValueError, match="drawn from the record"):
        curve(EIGHT, START, after(START, 10))


def test_a_drawing_has_a_steps_schedule_only_while_the_program_is_in_that_step():
    every = Schedule(Cycle.EVERY, (Point(1.0, after=0), Point(2.0, after=50)), length=100, id="every")
    program = Program(
        id="p",
        steps=(
            Step("wait", length=130, value=0.0),
            Step("cycle", length=170, does=Does.FOLLOW, schedule="every"),
            Step("after", length=100, value=5.0),
        ),
    )
    drawn = curve(program, START, after(START, 400), record=begin(START), methods={"every": every})
    assert seconds(drawn) == [
        (0.0, 0.0),
        (130.0, 0.0),
        (130.0, 1.0),
        (180.0, 1.0),
        (180.0, 2.0),
        (230.0, 2.0),
        (230.0, 1.0),
        (280.0, 1.0),
        (280.0, 2.0),
        (300.0, 2.0),
        (300.0, 5.0),
        (400.0, 5.0),
    ]


def test_a_drawing_has_the_points_of_what_is_laid_over_a_program():
    every = Schedule(Cycle.EVERY, (Point(100.0, after=0), Point(50.0, after=400)), length=1000, id="every")
    scaled = dataclasses.replace(WAITS, laid=(Laid(How.TIMES, "every"),))
    drawn = curve(scaled, START, after(START, 700), record=begin(START), methods={"every": every})
    assert seconds(drawn) == [
        (0.0, 20.0),
        (400.0, pytest.approx(20 + 10 * 400 / 600)),
        (400.0, pytest.approx((20 + 10 * 400 / 600) / 2)),
        (600.0, 15.0),
        (700.0, 15.0),
    ]


NIGHT = Schedule(
    Cycle.DAY, (Point(22.0, time=datetime.time(8)), Point(16.0, time=datetime.time(20))), id="night", name="Flowering"
)
SEASON = Program(
    id="season",
    steps=(
        Step("veg", length=28, counted=Counted.DAYS, does=Does.FOLLOW, schedule="daily"),
        Step("flower", length=63, counted=Counted.DAYS, does=Does.FOLLOW, schedule="night"),
    ),
)


def test_a_grow_of_91_days_is_a_band_between_day_and_night():
    methods = {"daily": DAILY, "night": NIGHT}
    start = at("2026-06-01 06:00")
    end = at("2026-08-31 06:00")
    record = begin(start)

    # Point by point it's two for each change of day and night, and that can be too many
    assert len(curve(SEASON, start, end, record=record, methods=methods)) == 2 + 2 * 2 * 91 + 2
    with pytest.raises(TooMuchToDraw):
        curve(SEASON, start, end, record=record, methods=methods, most=100)

    by_day = band(SEASON, start, end, record=record, methods=methods, stretches=91)
    assert len(by_day) == 91
    assert (by_day[0].begin, by_day[0].end) == (start, at("2026-06-02 06:00"))
    assert by_day[-1].end == end
    assert [(each.lowest, each.highest) for each in by_day] == [(18.0, 25.0)] * 28 + [(16.0, 22.0)] * 63

    # A stretch that the change of step is in has both
    by_13_days = band(SEASON, start, end, record=record, methods=methods, stretches=7)
    assert [(each.lowest, each.highest) for each in by_13_days] == [(18.0, 25.0)] * 2 + [(16.0, 25.0)] + [
        (16.0, 22.0)
    ] * 4


def test_a_band_of_a_line_of_on_and_off_and_of_nothing():
    ramp = Schedule(
        Cycle.ONCE,
        (
            Point(0.0, Then.LINE, at=datetime.datetime(2026, 6, 1, 12)),
            Point(100.0, at=datetime.datetime(2026, 6, 1, 13)),
        ),
    )
    found = band(ramp, at("2026-06-01 11:00"), at("2026-06-01 13:00"), stretches=4)
    # A stretch's lowest and highest are a line's two ends in it
    assert [(each.lowest, each.highest) for each in found] == [(0.0, 0.0), (0.0, 0.0), (0.0, 50.0), (50.0, 100.0)]

    # Where it gives nothing there's no number
    half = Schedule(Cycle.DAY, (Point(None), Point(5.0, time=datetime.time(12))))
    found = band(half, at("2026-06-01 00:00"), at("2026-06-02 00:00"), stretches=2)
    assert [(each.lowest, each.highest) for each in found] == [(None, None), (5.0, 5.0)]

    lights = Schedule(
        Cycle.DAY, (Point(True, time=datetime.time(6)), Point(False, time=datetime.time(18))), on_off=True
    )
    found = band(lights, at("2026-06-01 00:00"), at("2026-06-02 00:00"), stretches=4)
    assert [(each.lowest, each.highest) for each in found] == [(0.0, 0.0), (1.0, 1.0), (1.0, 1.0), (0.0, 0.0)]
    found = band(lights, at("2026-06-01 00:00"), at("2026-06-02 00:00"), stretches=3)
    assert [(each.lowest, each.highest) for each in found] == [(0.0, 1.0), (1.0, 1.0), (0.0, 1.0)]

    assert band(lights, at("2026-06-02 00:00"), at("2026-06-01 00:00")) == []
    with pytest.raises(ValueError, match="at least one stretch"):
        band(lights, at("2026-06-01 00:00"), at("2026-06-02 00:00"), stretches=0)


def copy_of(program: Program, **lengths: float) -> Program:
    """Another program with the same steps under new IDs, and other lengths for the steps that are named."""
    steps = tuple(
        dataclasses.replace(step, id=f"copy-{step.id}", length=lengths.get(step.id, step.length))
        for step in program.steps
    )
    return dataclasses.replace(program, id=f"copy-{program.id}", steps=steps)


def test_another_program_keeps_the_place_by_the_steps_number_and_the_time_in_it():
    at_754 = after(START, 754.25)
    record = stands(EIGHT, begin(START), at_754).record
    other = copy_of(EIGHT)
    kept = carried(EIGHT, record, other, at_754)
    found = stands(other, kept, at_754)
    assert (found.index, found.record.step, found.step_time) == (1, "copy-b", 154.25)
    assert found.record.entered == after(START, 600)
    assert found.ends == after(START, 900)

    # Without that it would be a step taken out, which begins again
    assert stands(other, record, at_754).step_time == 0.0

    # In a step that's shorter than the time in it, the step is over then
    found = stands(copy_of(EIGHT, b=100), carried(EIGHT, record, copy_of(EIGHT, b=100), at_754), at_754)
    assert (found.index, found.step_time, found.record.entered) == (2, 0.0, at_754)

    one_step = Program(id="one", steps=(Step("only", length=600, value=1.0),))
    with pytest.raises(MethodError, match="It's in step 2, and that program has only 1"):
        carried(EIGHT, record, one_step, at_754)
    with pytest.raises(MethodError, match="that program has none"):
        carried(EIGHT, record, Program(id="none"), at_754)


def test_another_program_keeps_the_day_frozen_and_waiting_or_not():
    now = at("2026-06-03 10:00")
    record = stands(GROW, begin(ENTERED), now, SIX).record
    longer = copy_of(GROW, veg=10)
    found = stands(longer, carried(GROW, record, longer, now, SIX), now, SIX)
    assert (found.index, found.day, found.step_time) == (0, 3, 52 * HOUR)
    assert found.ends == at("2026-06-11 06:00")

    # From a step of hours to a step of days: the whole days it has had
    hours = Program(id="hours", steps=(Step("h", length=72 * HOUR, value=1.0), Step("end", length=60, value=2.0)))
    record = stands(hours, begin(ENTERED), after(ENTERED, hours=30), SIX).record
    found = stands(GROW, carried(hours, record, GROW, after(ENTERED, hours=30), SIX), after(ENTERED, hours=30), SIX)
    assert (found.index, found.day) == (0, 2)
    # And from days to hours: the step's time
    record = stands(GROW, begin(ENTERED), now, SIX).record
    found = stands(hours, carried(GROW, record, hours, now, SIX), now, SIX)
    assert (found.index, found.step_time, found.ends) == (0, 52 * HOUR, after(now, hours=20))

    frozen = freeze(EIGHT, begin(START), after(START, 100)).record
    other = copy_of(EIGHT)
    found = stands(other, carried(EIGHT, frozen, other, after(START, 500)), after(START, 500))
    assert (found.frozen, found.step_time) == (True, 100.0)

    # One that waited at its step's end goes on where the other program's step is longer
    waiting = stands(WAITS, begin(START), after(START, 5000)).record
    other = dataclasses.replace(
        copy_of(WAITS, heat=900),
        steps=tuple(dataclasses.replace(step, ends=Ends.TIME) for step in copy_of(WAITS, heat=900).steps),
    )
    found = stands(other, carried(WAITS, waiting, other, after(START, 5000)), after(START, 5000))
    assert (found.waiting, found.step_time, found.ends) == (False, 600.0, after(START, 5300))

    # Not started or over, it stays so
    assert carried(EIGHT, Record(), other, START) == Record()
    over = stands(EIGHT, begin(START), after(START, 1600)).record
    assert carried(EIGHT, over, copy_of(EIGHT), after(START, 1700)) == over


def test_without_a_place_or_a_run_a_program_goes_by_the_time_since_the_start():
    # The light that rises over the first days, times a day's curve, on a Function that counts from its start
    scaled = dataclasses.replace(STEADY, laid=(Laid(How.TIMES, "dim"),))

    def now(seconds: float) -> Answer:
        return value(scaled, after(START, seconds), START, methods={"dim": DIM})

    assert now(100).value == 20.0
    assert now(700).value == 10.0
    assert now(700).next_change == after(START, 900)
    assert now(-1).what is Is.NOT_STARTED

    alone = value(EIGHT, after(START, 137.5), START)
    assert alone.value == pytest.approx(22.291666666666668)
    assert alone.stands is not None and alone.stands.ends == after(START, 600)
    assert value(EIGHT, after(START, 1500), START).what is Is.FINISHED

    with pytest.raises(ValueError, match="not by both"):
        found = stands(EIGHT, begin(START), START)
        value(EIGHT, START, place=found, by=found)


def test_a_reader_says_when_its_own_step_ends():
    other_steps = Program(id="other", steps=(Step("r1", length=250, value=1.0), Step("r2", length=1000, value=2.0)))

    def by_run(seconds: float, record: Record | None = None) -> Answer:
        when = after(START, seconds)
        return value(other_steps, when, by=place(EIGHT, record or begin(START), when))

    # Its step ends inside the run's: then
    first = by_run(100)
    assert first.next_change == after(START, 250)
    assert first.stands is not None and first.stands.ends == after(START, 250)
    # Its step ends after the run's, where the run could wait: it's asked again when the run's step ends
    second = by_run(300)
    assert second.next_change == after(START, 600)
    assert second.stands is not None and second.stands.ends is None

    # While the run stands, it stands, and says so
    frozen = by_run(400, freeze(EIGHT, begin(START), after(START, 300)).record)
    assert frozen.next_change is None
    assert frozen.stands is not None and frozen.stands.frozen
    waiting = value(READER, after(START, 5000), by=place(WAITS, begin(START), after(START, 5000)))
    assert waiting.next_change is None
    assert waiting.stands is not None and waiting.stands.waiting

    # In a step of days the run's time can jump where the day changes: no further than that
    hours = Program(
        id="hours", steps=(Step("h1", length=30 * HOUR, value=1.0), Step("h2", length=72 * HOUR, value=2.0))
    )
    now = at("2026-06-02 10:00")
    run = place(GROW, begin(ENTERED), now, SIX)
    assert (run.time, run.steady_until) == (28 * HOUR, at("2026-06-03 06:00"))
    assert value(hours, now, by=run).next_change == at("2026-06-02 12:00")
    later = at("2026-06-02 13:00")
    assert value(hours, later, by=place(GROW, begin(ENTERED), later, SIX)).next_change == at("2026-06-03 06:00")


def test_in_the_last_hour_of_a_day_of_25_a_reader_is_asked_again_when_the_day_changes():
    start = at("2026-10-31 12:00")
    now = after(start, hours=24.5)
    run = place(ONE_DAY, begin(start), now)
    assert (run.step_time, run.day_is_full, run.steady_until) == (24 * HOUR, True, after(start, hours=25))
    # Its own step would end ten minutes on by the run's time, which stands until the day changes
    reader = Program(id="r", steps=(Step("r1", length=24 * HOUR + 600, value=1.0), Step("r2", length=HOUR, value=2.0)))
    answer = value(reader, now, by=run)
    assert answer.next_change == after(start, hours=25)
    assert answer.stands is not None and answer.stands.ends is None
    assert not place(ONE_DAY, begin(start), after(start, hours=23)).day_is_full


def test_a_start_without_its_zone_is_refused_in_words():
    with pytest.raises(ValueError, match="A time needs its zone"):
        value(DAILY, START, datetime.datetime(2026, 6, 1))
    with pytest.raises(ValueError, match="A time needs its zone"):
        value(EIGHT, START, datetime.datetime(2026, 6, 1))


def test_a_place_that_isnt_walked_up_to_the_moment_says_so():
    hour = after(START, 3600)
    found = place(PULSE, begin(START), hour, whole_rounds=False, most=10)
    assert found.behind
    assert len(found.passed) == 10
    assert found.what is Is.NO_VALUE
    answer = value(PULSE, hour, place=found)
    assert (answer.what, answer.why) == (Is.NO_VALUE, "It was off for so long that it's still being brought up to now")
    assert "still being brought up to now" in value(READER, hour, by=found).why
    # Walked on from its record, it gets there
    assert place(PULSE, found.record, hour).record == place(PULSE, begin(START), hour).record
    assert not place(PULSE, found.record, hour).behind
    # One that walked just as many steps as it may and is at the moment isn't behind
    there = place(PULSE, begin(START), after(START, 45), whole_rounds=False, most=1)
    assert (len(there.passed), there.behind, there.what) == (1, False, Is.VALUE)
    assert place(PULSE, begin(START), after(START, 75), whole_rounds=False, most=1).behind


def test_a_freeze_across_the_change_of_day_makes_the_step_a_day_longer():
    # Frozen at 05:00 and resumed at 07:00, with days that change at 06:00: that change doesn't count
    frozen = freeze(GROW, begin(ENTERED), at("2026-06-02 05:00"), SIX)
    assert (frozen.day, frozen.step_time) == (1, 23 * HOUR)
    going = resume(GROW, frozen.record, at("2026-06-02 07:00"), SIX)
    # Still day 1, an hour into it, and the answer says when the step ends now
    assert (going.day, going.step_time) == (1, 1 * HOUR)
    assert going.ends == at("2026-06-05 06:00")


def test_while_it_waits_a_date_it_runs_until_doesnt_end_it():
    until = dataclasses.replace(WAITS, repeat=Repeat.UNTIL, until=after(START, 700))
    waiting = stands(until, begin(START), after(START, 5000))
    assert (waiting.what, waiting.waiting) == (Is.VALUE, True)
    # It's over when it goes on
    assert next_step(until, waiting.record, after(START, 5000)).what is Is.FINISHED


def test_lengths_that_arent_whole_seconds_add_up_the_same_for_a_place_and_a_reader():
    tenths = Program(
        id="tenths",
        steps=(
            Step("x", length=0.1, value=1.0),
            Step("y", length=0.2, value=2.0),
            Step("z", length=0.7, value=3.0, ends=Ends.USER),
        ),
        repeat=Repeat.TIMES,
        times=3,
    )
    record = begin(START)
    for round in range(3):
        waiting = stands(tenths, record, after(START, 10 * (round + 1)))
        assert (waiting.index, waiting.waiting, waiting.record.round) == (2, True, round)
        # At the end of its last step it isn't past its end, and what reads by it isn't over before it is
        reads = value(tenths, after(START, 10 * (round + 1)), by=waiting)
        assert reads.what is Is.VALUE
        assert reads.stands is not None and (reads.stands.number, reads.stands.round) == (3, round + 1)
        record = next_step(tenths, waiting.record, after(START, 10 * (round + 1))).record
    over = stands(tenths, record, after(START, 40))
    assert over.what is Is.FINISHED
    assert value(tenths, after(START, 40), by=over).what is Is.FINISHED


def test_what_counts_from_a_start_is_found_however_deep_it_is():
    def lamp(id: str, *laid: str, **more: object) -> Schedule:
        return Schedule(**({"cycle": Cycle.DAY} | more), id=id, laid=tuple(Laid(How.TIMES, each) for each in laid))

    every = lamp("every", cycle=Cycle.EVERY, length=60.0)
    dated = lamp("dated", cycle=Cycle.EVERY, length=60.0, start=START)
    known = {each.id: each for each in (every, dated, DIM, lamp("a", "dated"), lamp("b", "a", "every"), lamp("c", "c"))}
    for method, does in (
        (EIGHT, True),
        (every, True),
        (dated, False),
        (known["a"], False),
        (lamp("top", "b"), True),
        (lamp("top", "dim"), True),
        # One that leads back to itself, or isn't there, is no reason to go on for ever
        (lamp("top", "c", "gone"), False),
    ):
        assert counts_from_start(method, known) is does, method.id


def test_a_drawing_has_the_steps_of_a_program_that_is_laid_over_it():
    laid = Program(id="laid", steps=(Step("a", length=100, value=100.0), Step("b", length=37.5, value=50.0)))
    laid = dataclasses.replace(laid, repeat=Repeat.TIMES, times=3, end=End.LAST)
    scaled = dataclasses.replace(STEADY, laid=(Laid(How.TIMES, "laid"),))
    # By the clock, from a start that's before what's drawn
    drawn = curve(scaled, after(START, 50), after(START, 500), START, methods={"laid": laid}, spread=1)
    jumps = [at for (at, one), (_, other) in itertools.pairwise(seconds(drawn)) if one != other]
    assert jumps == [100, 137.5, 237.5, 275, 375]

    # And by the time of the program that has the place, which was frozen for 60 seconds in its first step
    two = Program(id="two", steps=(Step("1", length=120, value=10.0), Step("2", length=300, value=10.0)))
    two = dataclasses.replace(two, laid=(Laid(How.TIMES, "laid"),))
    frozen = freeze(two, begin(START), after(START, 30)).record
    record = resume(two, frozen, after(START, 90)).record
    drawn = curve(two, after(START, 90), after(START, 400), methods={"laid": laid}, record=record, spread=1)
    jumps = [at for (at, one), (_, other) in itertools.pairwise(seconds(drawn)) if one != other]
    assert jumps == [160, 197.5, 297.5, 335]

    # The points of the schedule that one of its steps follows are looked at in that step
    ticks = Schedule(Cycle.EVERY, (Point(100.0), Point(0.0, after=10.0)), length=20.0, id="ticks")
    follows = Program(id="laid", steps=(Step("a", length=30, value=50.0), Step("b", length=35, does=Does.FOLLOW)))
    follows = dataclasses.replace(
        follows, steps=(follows.steps[0], dataclasses.replace(follows.steps[1], schedule="ticks")), end=End.LAST
    )
    held = {"laid": follows, "ticks": ticks}
    drawn = curve(scaled, START, after(START, 60), START, methods=held, spread=1)
    jumps = [at for (at, one), (_, other) in itertools.pairwise(seconds(drawn)) if one != other]
    assert jumps == [30, 40, 50]


def test_a_step_that_a_program_is_over_in_is_drawn_with_what_it_follows():
    ticks = Schedule(Cycle.EVERY, (Point(100.0), Point(0.0, after=10.0)), length=20.0, id="ticks")
    steps = (Step("a", length=30, value=50.0), Step("b", length=300, does=Does.FOLLOW, schedule="ticks"))
    for more in ({"repeat": Repeat.FOR, "lasts": 65.0}, {"repeat": Repeat.UNTIL, "until": after(START, 65)}):
        program = Program(id="p", steps=steps, **more)
        drawn = curve(program, START, after(START, 100), methods={"ticks": ticks}, record=begin(START))
        jumps = [at for (at, one), (_, other) in itertools.pairwise(seconds(drawn)) if one != other]
        assert jumps == [30, 40, 50, 60, 65]


def test_what_lasts_too_long_or_is_too_far_away_is_refused():
    far = datetime.datetime(26, 1, 1, tzinfo=UTC)
    step = Step("a", length=60, value=1.0)
    for steps, more, words in (
        ((Step("a", length=36526, counted=Counted.DAYS, value=1.0),), {}, "Step 1 lasts more than 100 years"),
        ((step, Step("b", length=1e308, value=1.0)), {}, "Step 2 lasts more than 100 years"),
        ((Step("a", length=2e9, value=1.0), Step("b", length=2e9, value=1.0)), {}, "100 years together"),
        ((step,), {"repeat": Repeat.FOR, "lasts": 1e12}, "at most 100 years"),
        ((step,), {"repeat": Repeat.UNTIL, "until": far}, "year 26: it has to be from 1900 to 2200"),
    ):
        with pytest.raises(MethodError, match=words):
            check(Program(steps=steps, **more))
    check(Program(steps=(Step("a", length=36525, counted=Counted.DAYS, value=1.0),)))
    # A cycle or a start like that would leave the calendar, in the daemon too
    for more, words in (
        ({"length": 1e11}, "at most 100 years"),
        ({"length": 60.0, "start": far}, "cycle's start is in"),
    ):
        with pytest.raises(MethodError, match=words):
            check(Schedule(Cycle.EVERY, (Point(1.0),), **more))


def test_what_is_laid_over_many_steps_is_counted_in_all_of_them():
    steps = tuple(Step(f"s{index}", length=100, value=1.0) for index in range(100))
    many = Program(id="many", steps=steps, laid=(Laid(How.TIMES, "quick"),))
    quick = Program(id="quick", steps=(Step("a", length=2, value=1.0), Step("b", length=2, value=2.0)))
    held = {"quick": dataclasses.replace(quick, repeat=Repeat.FOREVER)}
    # 50 in each step is less than the most, and 5000 in all is more
    with pytest.raises(TooMuchToDraw):
        curve(many, START, after(START, 10_000), methods=held, record=begin(START), most=300)


# Hours, days, hours, days: 72 hours is 3 days
MIXED = Program(
    id="mixed",
    steps=(
        Step("soak", length=72 * HOUR, value=1.0),
        Step("grow", length=4, counted=Counted.DAYS, value=2.0),
        Step("rinse", length=2 * HOUR, value=3.0),
        Step("dry", length=3, counted=Counted.DAYS, value=4.0),
    ),
)


def spot(found: Place) -> tuple[str, int, float]:
    """The step, the day in it, and the hours it has had of it."""
    return found.record.step, found.day, round(found.step_time / HOUR, 6)


def test_it_is_day_so_and_so():
    noon, now = at("2026-06-01 12:00"), at("2026-06-02 15:00")
    record = begin(noon)
    # Two days and nine hours after 06:00, in the first step of hours
    third = at_day(MIXED, record, 3, now, SIX)
    assert spot(third) == ("soak", 3, 57.0) and third.ends == after(now, hours=15)
    # In the step it was in, that was entered when it was
    assert third.record.entered == noon.astimezone(UTC)

    fifth = at_day(MIXED, record, 5, now, SIX)
    assert spot(fifth) == ("grow", 2, 33.0) and fifth.ends == at("2026-06-05 06:00")
    assert fifth.record.entered == now.astimezone(UTC) and fifth.passed == ()
    # The next day it's one more
    assert spot(stands(MIXED, fifth.record, at("2026-06-03 06:00"), SIX)) == ("grow", 3, 48.0)
    # A step of two hours has no day
    assert [at_day(MIXED, record, day, now, SIX).record.step for day in (7, 8, 10)] == ["grow", "dry", "dry"]

    with pytest.raises(MethodError, match="It has 10 days"):
        at_day(MIXED, record, 11, now, SIX)
    with pytest.raises(MethodError, match="It has 10 days"):
        at_day(MIXED, record, 0, now, SIX)
    with pytest.raises(MethodError, match="no days"):
        at_day(EIGHT, record, 1, noon, SIX)
    with pytest.raises(MethodError, match="hasn't started"):
        at_day(MIXED, record, 1, at("2026-05-30 12:00"), SIX)


def test_it_is_day_so_and_so_while_its_frozen_and_in_a_later_round():
    now = at("2026-06-02 15:00")
    frozen = freeze(MIXED, begin(START), now, SIX).record
    moved = at_day(MIXED, frozen, 5, now, SIX)
    assert moved.frozen and spot(moved) == ("grow", 2, 33.0)
    assert spot(stands(MIXED, moved.record, at("2026-06-09 15:00"), SIX)) == ("grow", 2, 33.0)
    goes_on = resume(MIXED, moved.record, at("2026-06-09 15:00"), SIX)
    assert spot(goes_on) == ("grow", 2, 33.0) and goes_on.ends == at("2026-06-12 06:00")

    twice = dataclasses.replace(MIXED, id="twice", repeat=Repeat.TIMES, times=2)
    second = next_step(twice, at_day(twice, begin(START), 10, now, SIX).record, now, SIX).record
    assert second.round == 1
    assert at_day(twice, second, 5, now, SIX).record.round == 1


def test_moved_by_a_time():
    now = after(START, hours=10)
    record = begin(START)

    def by(hours: float, record: Record = record, program: Program = MIXED, now: datetime.datetime = now):
        found, left = shifted(program, record, now, SIX, seconds=hours * HOUR)
        return *spot(found), left

    assert by(2) == ("soak", 1, 12.0, "")
    assert by(-4) == ("soak", 1, 6.0, "")
    assert by(-11) == ("soak", 1, 0.0, "It's at its beginning: 1 h were left over")
    # It stops at the beginning of a step of days, which at 22:00 is 16 hours into its first
    assert by(70) == ("grow", 1, 16.0, "Step 2 is counted in days: 8 h were left over")
    in_days = next_step(MIXED, record, now, SIX).record
    with pytest.raises(MethodError, match="counted in days"):
        shifted(MIXED, in_days, now, SIX, seconds=HOUR)
    rinse = next_step(MIXED, in_days, now, SIX).record
    assert by(-5, rinse) == ("grow", 4, 88.0, "Step 2 is counted in days: 5 h were left over")

    # Over several steps, a jump and rounds of a program of minutes
    rounds = dataclasses.replace(EIGHT, repeat=Repeat.TIMES, times=3)
    began = begin(now)
    found, left = shifted(rounds, began, now, seconds=1500 + 700)
    assert (found.record.step, found.record.round, found.step_time, left) == ("b", 1, 100.0, "")
    back, left = shifted(rounds, found.record, now, seconds=-1500)
    assert (back.record.step, back.record.round, back.step_time, left) == ("b", 0, 100.0, "")
    assert found.passed == back.passed == ()
    over, left = shifted(rounds, began, now, seconds=5000)
    assert over.what is Is.FINISHED and over.record.finished == now.astimezone(UTC) and left == ""
    with pytest.raises(MethodError, match="finished"):
        shifted(rounds, over.record, now, seconds=-60)
    for wrong in ({}, {"seconds": 5.0, "days": 1}, {"seconds": math.nan}, {"days": 40000}):
        with pytest.raises(MethodError, match="by a time or by days"):
            shifted(rounds, began, now, **wrong)
    second = Program(id="second", steps=(Step("a", length=1, value=1.0),), repeat=Repeat.FOREVER)
    with pytest.raises(MethodError, match="too far"):
        shifted(second, began, now, seconds=1e8)


def test_moved_by_days():
    now = after(START, hours=10)

    def by(days: int, record: Record):
        found, left = shifted(MIXED, record, now, SIX, days=days)
        return *spot(found), left

    soak = begin(START)
    assert by(1, soak) == ("soak", 2, 34.0, "")
    # Ten hours in, five days are 130: 58 past its end, which is two days and ten hours
    assert by(5, soak) == ("grow", 3, 64.0, "Step 2 is counted in days: 10 h were left over")
    grow = next_step(MIXED, soak, now, SIX).record
    assert by(3, grow) == ("grow", 4, 88.0, "")
    assert by(4, grow) == ("rinse", 0, 0.0, "")
    assert by(5, grow) == ("dry", 1, 16.0, "Step 4 is counted in days: 22 h were left over")
    assert by(-1, grow) == ("soak", 3, 48.0, "")
    assert by(-9, grow) == ("soak", 1, 0.0, "It's at its beginning: 6 days were left over")
    dry = next_step(MIXED, next_step(MIXED, grow, now, SIX).record, now, SIX).record
    # The two hours between are passed too
    assert by(-1, dry) == ("grow", 4, 88.0, "")
    assert by(-3, dry) == ("grow", 3, 64.0, "Step 2 is counted in days: 22 h were left over")
    found, left = shifted(MIXED, dry, now, SIX, days=3)
    assert found.what is Is.FINISHED and left == ""


def test_moved_to_a_step_that_waits_for_the_user():
    asks = Program(
        id="asks",
        steps=(
            Step("a", length=600, value=1.0),
            Step("b", length=600, ends=Ends.USER, value=2.0),
            Step("c", length=60),
        ),
    )
    asks = dataclasses.replace(asks, steps=(*asks.steps[:2], dataclasses.replace(asks.steps[2], value=3.0)))
    found, left = shifted(asks, begin(START), START, seconds=1500)
    assert found.waiting and (found.record.step, found.step_time) == ("b", 600.0)
    assert left == 'It\'s at the end of step 2, which waits for "next step": 5 min were left over'
    with pytest.raises(MethodError, match="It waits"):
        shifted(asks, found.record, START, seconds=60)
    back, _ = shifted(asks, found.record, START, seconds=-60)
    assert not back.waiting and back.ends == after(START, 60)


def test_only_what_was_now_under_a_wrong_clock_is_moved():
    record = freeze(MIXED, begin(START), after(START, hours=2), SIX).record
    # A freeze writes down what it had up to then, so what it was entered at stays apart from it
    assert record.counted == 2 * HOUR and record.counting_since == record.frozen_since
    put_right = calculation.moved(record, 60.0, ("counting_since", "frozen_since"))
    assert (put_right.began, put_right.entered) == (record.began, record.entered)
    assert put_right.frozen_since == after(START, hours=2, seconds=60)
    assert spot(stands(MIXED, put_right, after(START, hours=9), SIX)) == ("soak", 1, 2.0)


def test_what_goes_by_a_run_is_drawn_along_it():
    """Where the run waits, is frozen or was put ahead, the method that's read by it does the same."""
    run = Program(
        id="run",
        name="run",
        steps=(
            Step("a", "", 600.0, value=1.0),
            Step("b", "", 600.0, value=2.0, ends=Ends.USER),
            Step("c", "", 900.0, value=3.0),
        ),
    )
    line = Program(
        id="line",
        name="line",
        steps=(Step("x", "", 1500.0, does=Does.LINE, value=0.0), Step("y", "", 600.0, value=15.0)),
    )
    began = datetime.datetime(2026, 3, 1, 8, tzinfo=datetime.UTC)
    end = began + datetime.timedelta(seconds=2100)
    # It waits at the end of its second step for the whole of the time that's drawn
    record = calculation.begin(began)
    drawn = calculation.curve(line, began, end, record=record, run=run)
    for when, given in drawn:
        by = calculation.place(run, record, when)
        beside = calculation.place(run, record, when, before=True)
        said = [calculation.value(line, when, by=one).value for one in (by, beside)]
        assert any(given == pytest.approx(one) for one in said), when
    assert dict(drawn)[end] == pytest.approx(12.0), "its time stands still at 1200 seconds"
    flat = [given for when, given in drawn if when > began + datetime.timedelta(seconds=1200)]
    assert flat and all(one == pytest.approx(12.0) for one in flat)
    stretches = calculation.band(line, began, end, record=record, run=run, stretches=7)
    assert stretches[-1].lowest == stretches[-1].highest == pytest.approx(12.0)
    with pytest.raises(ValueError, match="record"):
        calculation.curve(line, began, end, run=run)
