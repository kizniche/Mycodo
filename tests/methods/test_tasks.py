"""What's to do in a program's steps: when it comes, a step that waits for it, and what wasn't done."""

import dataclasses
import datetime
import json

import pytest

from mycodo import methods as calc
from mycodo.methods import (
    Away,
    Counted,
    Counts,
    Does,
    Ends,
    Is,
    Measured,
    MethodError,
    Of,
    Passed,
    Program,
    Record,
    Repeat,
    Stands,
    Step,
    Task,
)
from mycodo.methods.words import says

UTC = datetime.UTC
BEGAN = datetime.datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
MINUTE, HOUR = 60.0, 3600.0

HOPS = Task("hops", "Add the first hops", 5 * MINUTE)
LATE = Task("late", "Add the last hops", 10 * MINUTE, Of.END)
LID = Task("lid", "Take the lid off", waits=True)


def boil(*tasks, **more):
    return Step("boil", "Boil", HOUR, value=100.0, tasks=tasks, **more)


def program(*steps, **more):
    return Program(**{"id": "p", "kind": "temperature", "near": 1.0} | more, steps=steps)


COOL = Step("cool", "Cool", HOUR, value=20.0)
DAY = program(boil(HOPS, LATE), COOL)


def after(minutes):
    return BEGAN + datetime.timedelta(minutes=minutes)


def kept(place):
    """What's kept of it, as it's read again."""
    return Record.from_plain(json.loads(json.dumps(place.record.plain())))


def stands(program, minutes, record=None):
    return calc.place(program, record or calc.begin(BEGAN), after(minutes))


def due(place):
    return [one.task for one in place.to_do if one.due and not one.done]


def test_when_each_comes():
    assert due(stands(DAY, 4.9)) == []
    assert due(stands(DAY, 5)) == ["hops"]
    assert due(stands(DAY, 49.9)) == ["hops"]
    assert due(stands(DAY, 50)) == ["hops", "late"]
    hops, late = stands(DAY, 2).to_do
    assert (hops.at, hops.left, late.at, late.left) == (after(5), 3 * MINUTE, after(50), 48 * MINUTE)
    # Those of the step it's in, and only those
    assert stands(DAY, 61).to_do == ()


def test_it_is_asked_again_when_the_next_one_comes():
    def next_change(minutes):
        return calc.value(DAY, after(minutes), place=stands(DAY, minutes)).next_change

    assert [next_change(at) for at in (0, 5, 50)] == [after(5), after(50), after(60)]


def test_done_also_before_it_comes():
    early = calc.done(DAY, calc.begin(BEGAN), "late", after(1))
    assert [(one.task, one.done, one.due) for one in early.to_do] == [("hops", False, False), ("late", True, False)]
    later = stands(DAY, 55, kept(early))
    assert due(later) == ["hops"]
    # Once more is as before
    assert calc.done(DAY, later.record, "late", after(55)).record == later.record
    with pytest.raises(MethodError, match="isn't to do in the step"):
        calc.done(DAY, later.record, "lid", after(55))


def test_what_wasnt_done_is_told_with_the_step():
    done = calc.done(DAY, calc.begin(BEGAN), "hops", after(6))
    (passed,) = stands(DAY, 61, kept(done)).passed
    assert passed.undone == (("late", "Add the last hops"),)
    assert Passed.from_plain(json.loads(json.dumps(passed.plain()))) == passed


def test_next_step_misses_only_what_had_come():
    (passed,) = calc.next_step(DAY, calc.begin(BEGAN), after(20)).passed
    assert [task for task, _ in passed.undone] == ["hops"]


def test_a_step_waits_at_its_end_until_its_done():
    whole = program(boil(LID, HOPS), COOL)
    place = stands(whole, 90)
    assert place.index == 0 and place.waiting and place.waits_for == ("Take the lid off",) and not place.passed
    answer = calc.value(whole, after(90), place=place)
    assert answer.what is Is.VALUE and answer.value == 100.0
    assert says(answer) == 'Boil, waits until "Take the lid off" is done'
    # It goes on when that's done, and not from when it would have been over
    after_that = calc.done(whole, kept(place), "lid", after(100))
    assert after_that.index == 1 and after_that.record.entered == after(100)
    assert [passed.undone for passed in after_that.passed] == [(("hops", "Add the first hops"),)]


def test_done_in_time_it_doesnt_wait():
    whole = program(boil(LID), COOL)
    done = calc.done(whole, calc.begin(BEGAN), "lid", after(30))
    assert not done.waiting and stands(whole, 60, kept(done)).record.entered == after(60)


def test_it_waits_for_each_of_them():
    whole = program(boil(LID, dataclasses.replace(HOPS, waits=True)), COOL)
    place = calc.done(whole, stands(whole, 70).record, "lid", after(71))
    assert place.waiting and place.waits_for == ("Add the first hops",)
    assert calc.done(whole, kept(place), "hops", after(72)).index == 1


def test_next_step_goes_on_without_it():
    whole = program(boil(LID), COOL)
    gone = calc.next_step(whole, stands(whole, 70).record, after(75))
    assert gone.index == 1 and gone.passed[0].undone == (("lid", "Take the lid off"),)


def test_one_that_waits_for_the_user_too():
    whole = program(boil(LID, ends=Ends.USER), COOL)
    place = calc.done(whole, stands(whole, 70).record, "lid", after(71))
    assert place.index == 0 and place.waiting and place.waits_for == ()
    assert says(calc.value(whole, after(71), place=place)) == 'Boil, waits for "Next step"'
    assert calc.next_step(whole, place.record, after(72)).index == 1


def test_done_while_its_frozen_it_goes_on_at_resume():
    whole = program(boil(LID), COOL)
    frozen = calc.freeze(whole, stands(whole, 70).record, after(71))
    done = calc.done(whole, kept(frozen), "lid", after(80))
    assert done.index == 0 and done.frozen
    gone = calc.resume(whole, kept(done), after(90))
    assert gone.index == 1 and gone.record.entered == after(90)


def test_taken_out_of_the_program_it_waits_no_more():
    whole = program(boil(LID), COOL)
    record = stands(whole, 70).record
    assert calc.place(program(boil(), COOL), record, after(80)).index == 1


def test_more_time():
    whole = program(boil(HOPS, LATE, LID), COOL)
    # The last hops have come, and stay so. A new end is waited for as the old one was.
    longer = calc.more_time(whole, stands(whole, 55).record, 30 * MINUTE, after(55))
    assert due(longer) == ["lid", "hops", "late"]
    assert stands(whole, 89, kept(longer)).index == 0 and not stands(whole, 89, kept(longer)).waiting
    assert stands(whole, 91, kept(longer)).waiting
    # Those that hadn't come do later
    sooner = calc.more_time(whole, stands(whole, 40).record, 30 * MINUTE, after(40))
    assert due(stands(whole, 79, kept(sooner))) == ["lid", "hops"]
    assert due(stands(whole, 80, kept(sooner))) == ["lid", "hops", "late"]
    # From its end it goes on too
    again = calc.more_time(whole, stands(whole, 70).record, 10 * MINUTE, after(70))
    assert not again.waiting and stands(whole, 81, kept(again)).waiting


def test_not_moved_past_the_end_of_a_step_that_waits():
    whole = program(boil(LID), COOL)
    there, said = calc.shifted(whole, calc.begin(BEGAN), after(0), seconds=2 * HOUR)
    assert there.waiting and 'until "Take the lid off" is done' in said
    with pytest.raises(MethodError, match='until "Take the lid off" is done'):
        calc.shifted(whole, there.record, after(1), seconds=HOUR)
    assert calc.done(whole, kept(there), "lid", after(2)).index == 1


def test_in_a_step_that_waits_for_the_measurement():
    """0 minutes after its beginning is when its value is reached: that's when the grain goes in."""
    grain = Task("grain", "Add the grain", waits=True)
    stir = Task("stir", "Stir", 10 * MINUTE)
    whole = program(Step("mash", "Mash", HOUR, value=66.0, counts=Counts.NEAR, tasks=(stir, grain)), COOL)
    record, place = calc.begin(BEGAN), None
    for minutes, value in ((1, 50.0), (2, 60.0)):
        place = calc.told(whole, record, after(minutes), Measured(value, after(minutes).timestamp()), MINUTE)
        record = kept(place)
        assert due(place) == [] and all(one.at is None for one in place.to_do)
    for minutes in range(3, 14):
        place = calc.told(whole, record, after(minutes), Measured(66.0, after(minutes).timestamp()), MINUTE)
        record = kept(place)
        assert due(place) == (["grain"] if minutes < 13 else ["grain", "stir"])
    # What was done stays so when the step's value is changed
    record = kept(calc.done(whole, record, "grain", after(13)))
    other = dataclasses.replace(whole, steps=(dataclasses.replace(whole.steps[0], value=68.0), COOL))
    place = calc.told(other, record, after(14), Measured(66.0, after(14).timestamp()), MINUTE)
    assert not place.reached and [one.done for one in place.to_do if one.task == "grain"] == [True]
    # And what has come is still to do
    assert due(place) == ["stir"]


def test_what_has_come_stays_when_the_time_starts_over():
    grain = Task("grain", "Add the grain")
    mash = Step("mash", "Mash", HOUR, value=66.0, counts=Counts.NEAR, tasks=(grain, Task("stir", "Stir", 10 * MINUTE)))
    whole = program(mash, COOL, away=Away.OVER)
    record, place = calc.begin(BEGAN), None
    for minutes, value in ((1, 66.0), (2, 66.0), (3, 50.0), (4, 50.0), (5, 50.0)):
        place = calc.told(whole, record, after(minutes), Measured(value, after(minutes).timestamp()), MINUTE)
        record = kept(place)
        assert due(place) == ["grain"]
    assert not place.reached and record.counted == 0


def test_what_has_come_stays_when_a_line_goes_back():
    """After Resume a line goes on from what's measured, and the kettle has cooled."""
    rise = Step(
        "rise", "Up", 10 * MINUTE, value=20.0, does=Does.LINE, counts=Counts.NEAR, tasks=(Task("a", "Stir", MINUTE),)
    )
    whole = program(rise, dataclasses.replace(COOL, value=60.0))
    record, place = calc.begin(BEGAN), None

    def tell(minutes, value):
        return calc.told(whole, record, after(minutes), Measured(value, after(minutes).timestamp()), MINUTE)

    for minutes, value in ((1, 20.0), (2, 24.0), (3, 28.0)):
        place = tell(minutes, value)
        record = kept(place)
    assert due(place) == ["a"] and place.step_time > MINUTE
    record = kept(calc.resume(whole, kept(calc.freeze(whole, record, after(4))), after(5)))
    for minutes in (6, 7, 8):
        place = tell(minutes, 21.0)
        record = kept(place)
        assert due(place) == ["a"]
    assert place.step_time < MINUTE


def test_in_a_step_of_days():
    whole = program(Step("grow", "Grow", 3, Counted.DAYS, value=20.0, tasks=(Task("feed", "Feed", 2 * 86400.0),)), COOL)
    begun = calc.begin(BEGAN)
    midnight = datetime.time()
    first = calc.place(whole, begun, after(0), midnight)
    assert first.to_do[0].left is None and first.to_do[0].at is not None
    second = first.to_do[0].at
    assert due(calc.place(whole, begun, second - datetime.timedelta(seconds=1), midnight)) == []
    assert due(calc.place(whole, begun, second, midnight)) == ["feed"]


def test_each_round_has_its_own():
    whole = program(boil(HOPS), repeat=Repeat.FOREVER)
    done = calc.done(whole, calc.begin(BEGAN), "hops", after(6))
    later = stands(whole, 150, kept(done))
    assert [bool(passed.undone) for passed in later.passed] == [False, True] and due(later) == ["hops"]


def test_a_drawing_doesnt_stop_at_one():
    whole = program(boil(LID), COOL)
    drawn = calc.as_if_there(whole)
    assert calc.place(drawn, calc.begin(BEGAN), after(90)).index == 1


def test_a_program_over_in_the_middle_of_a_step_has_only_what_came():
    whole = program(COOL, boil(HOPS, LATE), repeat=Repeat.FOR, lasts=65 * MINUTE)
    over = stands(whole, 100).record
    assert calc.over_in(whole, over).undone == (("hops", "Add the first hops"),)
    tasks = (Task("b", "Feed", 86400.0), Task("d", "Pick", 3 * 86400.0))
    days = Step("grow", "Grow", 5, Counted.DAYS, value=20.0, tasks=tasks)
    until = program(days, repeat=Repeat.UNTIL, until=BEGAN + datetime.timedelta(days=2))
    over = calc.place(until, calc.begin(BEGAN), BEGAN + datetime.timedelta(days=4), datetime.time()).record
    assert [task for task, _ in calc.over_in(until, over).undone] == ["b"]


def test_after_a_long_time_off_only_the_last_round_is_walked():
    """A year of rounds of 2 minutes: the last one's is missing. A step that waits isn't passed."""
    feed = Task("feed", "Feed them")
    steps = (Step("a", "On", MINUTE, value=1.0, tasks=(feed,)), Step("b", "Off", MINUTE, value=2.0))
    at = BEGAN + datetime.timedelta(days=365, seconds=90)
    place = calc.place(program(*steps, repeat=Repeat.FOREVER), calc.begin(BEGAN), at)
    assert not place.behind and len(place.passed) < 10 and place.record.round == 365 * 720 and place.index == 1
    assert [bool(one.undone) for one in place.passed[-3:]] == [True, False, True]
    waits = (dataclasses.replace(steps[0], tasks=(dataclasses.replace(feed, waits=True),)), steps[1])
    assert calc.place(program(*waits, repeat=Repeat.FOREVER), calc.begin(BEGAN), at).waits_for == ("Feed them",)


def test_none_when_its_over():
    assert stands(DAY, 200).to_do == ()


@pytest.mark.parametrize(
    ("steps", "why"),
    [
        ((boil(Task("a", " ")),), "say what's to do"),
        ((boil(Task("", "A")),), "has no ID"),
        ((boil(Task("a", "A"), Task("a", "B")),), "that of another"),
        ((boil(Task("a", "A")), dataclasses.replace(COOL, tasks=(Task("a", "B"),))), "that of another"),
        ((boil(Task("a", "A", -1.0)),), "0 or more"),
        ((boil(Task("a", "A", float("nan"))),), "0 or more"),
        ((boil(Task("a", "A", 2 * HOUR)),), "after the step's end"),
        ((boil(Task("a", "A", 2 * HOUR, Of.END)),), "before the step's beginning"),
        ((boil(*(Task(str(n), "A") for n in range(21))),), "the most is 20"),
        ((Step("a", "A", 0.0, value=1.0, tasks=(Task("a", "A"),)), COOL), "has to wait until that's done"),
    ],
)
def test_what_cant_be(steps, why):
    with pytest.raises(MethodError, match=why):
        calc.check(program(*steps))


def test_a_step_of_no_time_only_for_something_to_do():
    whole = program(Step("lid", "Lid", 0.0, value=20.0, tasks=(LID,)), repeat=Repeat.FOREVER)
    calc.check(whole)
    place = stands(whole, 5)
    assert place.waiting and place.record.round == 0
    assert calc.done(whole, place.record, "lid", after(6)).record.round == 1


def test_where_it_stands_as_plain_data():
    answer = calc.value(DAY, after(6), place=stands(DAY, 6))
    assert Stands.from_plain(json.loads(json.dumps(answer.stands.plain()))) == answer.stands
