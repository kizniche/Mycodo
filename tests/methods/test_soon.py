"""What's to do in a program that comes soon enough to be told of now, and what ended a step."""

import dataclasses
import datetime

import pytest

from mycodo import methods as calc
from mycodo.methods import (
    Counted,
    Counts,
    Ended,
    Ends,
    Measured,
    Of,
    Passed,
    Program,
    Repeat,
    Stands,
    Step,
    Task,
)

UTC = datetime.UTC
BEGAN = datetime.datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
MINUTE, HOUR = 60.0, 3600.0

HOPS = Task("hops", "Hops", 15 * MINUTE, Of.END, heads_up=5 * MINUTE)
HOSES = Task("hoses", "Connect the hoses", heads_up=10 * MINUTE)
BOIL, COOL = Step("boil", "Boil", HOUR, tasks=(HOPS,)), Step("cool", "Cool", HOUR, tasks=(HOSES,))


def program(*steps, **more):
    return Program(**{"id": "p", "kind": "temperature", "near": 1.0} | more, steps=steps)


def after(minutes):
    return BEGAN + datetime.timedelta(minutes=minutes)


def stands(program, minutes, record=None, **more):
    now = after(minutes)
    found = calc.place(program, record or calc.begin(BEGAN), now, **more)
    return calc.value(program, now, place=found).stands


def told(program, minutes, record=None):
    found = stands(program, minutes, record)
    return [(one.text, one.number, one.round, one.left / MINUTE) for one in found.soon], found.soon_in


def test_its_told_of_so_long_before_it_comes():
    brew = program(BOIL, COOL)
    # The hops come at 45 minutes, the hoses with the next step
    assert told(brew, 0) == ([], 40 * MINUTE)
    assert told(brew, 40) == ([("Hops", 1, 1, 5.0)], 10 * MINUTE)
    assert told(brew, 45) == ([], 5 * MINUTE)
    assert told(brew, 52) == ([("Connect the hoses", 2, 1, 8.0)], None)
    assert told(brew, 60) == ([], None)


def test_one_thats_done_or_has_no_such_time_isnt():
    brew = program(dataclasses.replace(BOIL, tasks=(HOPS, Task("lid", "Lid", 30 * MINUTE))), COOL)
    assert told(brew, 26) == ([], 14 * MINUTE)
    done = calc.done(brew, calc.begin(BEGAN), "hops", after(41)).record
    assert told(brew, 42, done) == ([], 8 * MINUTE)


def test_it_looks_through_short_steps():
    brew = program(BOIL, Step("rest", "Rest", 4 * MINUTE), COOL)
    assert told(brew, 55) == ([("Connect the hoses", 3, 1, 9.0)], None)


@pytest.mark.parametrize(
    "between",
    [
        Step("wait", "Wait", 0.0, ends=Ends.USER),
        Step("lid", "Lid", MINUTE, tasks=(Task("lid", "Lid", waits=True),)),
        Step("fill", "Fill", MINUTE, tasks=(Task("full", "Full", ends=True),)),
        Step("heat", "Heat", 0.0, value=100.0, counts=Counts.NEAR),
        Step("days", "Days", 1, counted=Counted.DAYS),
    ],
)
def test_not_past_a_step_that_ends_nobody_knows_when(between):
    assert told(program(BOIL, between, COOL), 59) == ([], None)


def test_a_step_that_waits_for_the_measurement():
    heats = Step("heat", "Heat", 10 * MINUTE, value=100.0, counts=Counts.NEAR)
    brew = program(heats, COOL)
    waits = calc.told(brew, calc.begin(BEGAN), BEGAN, Measured(20.0, 0.0), None)
    # Its time doesn't go on yet: when the next begins isn't known
    assert calc.value(brew, BEGAN, place=waits).stands.soon == ()
    there = calc.told(brew, waits.record, after(5), Measured(100.0, 1.0), 300.0)
    found = calc.value(brew, after(5), place=there).stands
    assert [one.left for one in found.soon] == [10 * MINUTE]


def test_not_while_it_stands():
    brew = program(BOIL, COOL)
    frozen = calc.freeze(brew, calc.begin(BEGAN), after(42)).record
    assert told(brew, 43, frozen) == ([], None)
    assert told(brew, 43, calc.stop(brew, calc.begin(BEGAN), after(42)).record) == ([], None)
    # With more time it comes later
    more = calc.more_time(brew, calc.begin(BEGAN), 600.0, after(20)).record
    assert told(brew, 45, more) == ([], 5 * MINUTE)
    assert told(brew, 62, more) == ([("Connect the hoses", 2, 1, 8.0)], None)


def test_one_that_repeats():
    first = dataclasses.replace(COOL, id="first")
    rounds = program(first, Step("rest", "Rest", HOUR), repeat=Repeat.TIMES, times=2)
    assert told(rounds, 115) == ([("Connect the hoses", 1, 2, 5.0)], None)
    # There's no third
    assert told(rounds, 235) == ([], None)
    assert told(dataclasses.replace(rounds, repeat=Repeat.ONCE), 115) == ([], None)
    for ends in ({"repeat": Repeat.FOR, "lasts": 119 * MINUTE}, {"repeat": Repeat.UNTIL, "until": after(118)}):
        assert told(dataclasses.replace(rounds, **ends), 115) == ([], None)


def test_its_told_in_a_step_of_days():
    feed = Task("feed", "Feed", 2 * HOUR, heads_up=30 * MINUTE)
    grow = program(Step("grow", "Grow", 3, counted=Counted.DAYS, tasks=(feed,)))
    assert told(grow, 80) == ([], 10 * MINUTE)
    assert told(grow, 100) == ([("Feed", 1, 1, 20.0)], None)


def test_it_arrives_as_it_was_sent():
    found = stands(program(BOIL, COOL), 41)
    assert found.soon and found.soon_in and Stands.from_plain(found.plain()) == found
    lacks = {name: value for name, value in found.plain().items() if name not in ("soon", "soon_in")}
    assert Stands.from_plain(lacks).soon == ()


# What ended a step


def ended(place):
    return [(one.step, one.ended, one.by) for one in place.passed]


def test_what_ended_a_step():
    fill = Task("full", "Full", ends=True)
    lid = Task("lid", "Lid off", waits=True)
    brew = program(
        Step("fill", "Fill", HOUR, tasks=(fill,)),
        Step("boil", "Boil", 10 * MINUTE, tasks=(lid,)),
        Step("rest", "Rest", 10 * MINUTE),
        Step("cool", "Cool", HOUR),
    )
    filled = calc.done(brew, calc.begin(BEGAN), "full", after(5))
    assert ended(filled) == [("fill", Ended.DONE, "Full")]
    waits = calc.place(brew, filled.record, after(30))
    boiled = calc.done(brew, waits.record, "lid", after(31))
    assert ended(boiled) == [("boil", Ended.DONE, "Lid off")]
    # Done before its end, the step ended by its time
    early = calc.done(brew, filled.record, "lid", after(6))
    assert ended(calc.place(brew, early.record, after(16))) == [("boil", Ended.TIME, "")]
    assert ended(calc.place(brew, boiled.record, after(41))) == [("rest", Ended.TIME, "")]
    assert ended(calc.next_step(brew, boiled.record, after(35))) == [("rest", Ended.NEXT, "")]


def test_what_a_measurement_ends():
    full = Task("full", "Full", ends=True, by="", to=90.0)
    heats = Step("heat", "Heat", 0.0, value=100.0, counts=Counts.NEAR)
    brew = program(Step("fill", "Fill", HOUR, tasks=(full,)), heats, COOL)
    filled = calc.told(brew, calc.begin(BEGAN), after(5), Measured(95.0, 0.0), None)
    assert ended(filled) == [("fill", Ended.SENSOR, "Full")]
    begun = calc.told(brew, filled.record, after(6), Measured(95.0, 1.0), 60.0)
    assert ended(calc.told(brew, begun.record, after(7), Measured(100.0, 2.0), 60.0)) == [("heat", Ended.REACHED, "")]
    too_long = dataclasses.replace(heats, longest=10 * MINUTE, then=calc.Overdue.NEXT)
    over = calc.place(program(too_long, COOL), calc.begin(BEGAN), after(11))
    assert ended(over) == [("heat", Ended.LONGEST, "")]


def test_what_ended_it_is_kept():
    one = Passed("a", 0, 0, BEGAN, after(5), "Fill", ended=Ended.SENSOR, by="Full")
    assert Passed.from_plain(one.plain()) == one
    assert Passed.from_plain(one.plain() | {"ended": "by magic"}).ended is Ended.TIME


def test_what_would_come_once_the_program_is_over_isnt_told_of():
    lid = Task("lid", "Lid", 15 * MINUTE, heads_up=10 * MINUTE)
    last = Step("last", "Last", HOUR, tasks=(lid,))
    limits = (
        {"repeat": Repeat.FOR, "lasts": 65 * MINUTE},
        {"repeat": Repeat.UNTIL, "until": after(65)},
    )
    for limit in limits:
        # It's over at 65 minutes, and the lid would come at 75: also seen from the step they're in
        assert told(program(BOIL, last, **limit), 58)[0] == []
        assert told(program(BOIL, last, **limit), 62) == ([], None)
    assert told(program(BOIL, last), 65)[0] == [("Lid", 2, 1, 10.0)]
