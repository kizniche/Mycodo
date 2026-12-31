"""A program's other values, and the ways a step ends: at a value or beyond it, by a switch, by "done", by the first of
them, or since it lasted the longest it can. And a step where somebody should be there."""

import dataclasses
import datetime
import json
from datetime import timedelta

import pytest

from mycodo import methods as calc
from mycodo.methods import (
    Answer,
    Away,
    Counts,
    Cycle,
    Does,
    End,
    Ends,
    Is,
    Measured,
    MethodError,
    Other,
    Overdue,
    Passed,
    Program,
    Record,
    Repeat,
    Schedule,
    Side,
    Step,
    Task,
)
from mycodo.methods.words import says

UTC = datetime.UTC
BEGAN = datetime.datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
MINUTE, HOUR = 60.0, 3600.0

HOT = Other("hot", "Hot water", kind="temperature", near=0.5)
PUMP = Other("pump", "Pump", on_off=True)
FULL = Other("full", "Tun full", on_off=True)
POWER = Other("power", "Power", lowest=0.0, highest=100.0)
NEAR = {"counts": Counts.NEAR}
IS_FULL = Task("is_full", "Say when it's full", ends=True)


def program(*steps, **more):
    given = {"id": "p", "kind": "temperature", "near": 1.0, "others": (HOT, PUMP, FULL, POWER)} | more
    return Program(steps=steps, **given)


def step(id, minutes=0.0, others=None, **more):
    return Step(id, id.title(), minutes * MINUTE, others=tuple((others or {}).items()), **more)


LAST = step("last", 60)
FILL = step(
    "fill",
    others={"pump": True, "full": True},
    by="full",
    tasks=(IS_FULL,),
    longest=15 * MINUTE,
    attended=True,
    **NEAR,
)


class Run:
    def __init__(self, program, every=10.0):
        self.program, self.every, self.at = program, every, BEGAN
        self.record, self.passed, self.last = calc.begin(BEGAN), [], None

    def now(self, place):
        self.last_place = place
        self.record = Record.from_plain(json.loads(json.dumps(place.record.plain())))
        self.passed += place.passed
        return place

    def told(self, seconds=None, **measured):
        """Told its values by their IDs, ``own`` for the program's own."""
        self.at += timedelta(seconds=self.every if seconds is None else seconds)
        passed = None if self.last is None else (self.at - self.last).total_seconds()
        self.last = self.at
        given = {"" if id == "own" else id: Measured(value, self.at.timestamp()) for id, value in measured.items()}
        return self.now(calc.told(self.program, self.record, self.at, given, passed))

    def for_(self, seconds, **measured):
        place = None
        for _ in range(round(seconds / self.every)):
            place = self.told(**measured)
        return place

    def do(self, change, *given):
        return self.now(change(self.program, self.record, *given, self.at))

    def answer(self, method=None):
        place = calc.place(self.program, self.record, self.at)
        if method is not None:
            return calc.value(method, self.at, by=place)
        return calc.value(self.program, self.at, place=place)


def test_a_step_gives_each_of_its_values():
    whole = program(step("mash", 60, {"hot": 72.0, "pump": True}, value=66.0), step("rest", 60, {"power": 75.0}))
    given = calc.value(whole, BEGAN, BEGAN)
    assert given.value == 66.0 and given.others == {"hot": 72.0, "pump": True, "full": None, "power": None}
    assert Answer.from_plain(json.loads(json.dumps(given.plain()))) == given
    hot, pump, power = given.other("hot"), given.other("pump"), given.other("power")
    assert (hot.what, hot.value, hot.next_change) == (Is.VALUE, 72.0, BEGAN + timedelta(hours=1))
    assert pump.value is True and power.what is Is.NOTHING and given.other("") is given
    assert given.other("cold").what is Is.NO_VALUE and "cold" in given.other("cold").why
    later = calc.value(whole, BEGAN + timedelta(minutes=61), BEGAN)
    assert later.what is Is.NOTHING and later.other("power").value == 75.0


def test_an_older_answer_and_an_older_record_are_read():
    plain = calc.value(program(LAST), BEGAN, BEGAN).plain()
    del plain["others"]
    for name in ("by", "by_name", "to", "side", "longest_left", "attended", "too_long"):
        del plain["stands"][name]
    assert Answer.from_plain(plain).others == {}
    record = calc.begin(BEGAN).plain() | {"more": {"reached": True, "of": [66.0]}}
    assert calc.Soak.of_more(Record.from_plain(record).more) == calc.Soak(reached=True, of=(66.0,))


def test_after_its_end():
    whole = program(step("only", 1, {"pump": True}, value=20.0))
    after = BEGAN + timedelta(minutes=2)
    assert calc.value(whole, after, BEGAN).other("pump").what is Is.FINISHED
    last = dataclasses.replace(whole, end=End.LAST)
    assert calc.value(last, after, BEGAN).other("pump").value is True
    # Its own value goes on, and nobody said that of the pump
    value = dataclasses.replace(whole, end=End.VALUE, end_value=15.0)
    given = calc.value(value, after, BEGAN)
    assert given.value == 15.0 and given.other("pump").what is Is.NOTHING


def test_what_is_laid_over_it_is_for_its_own_value():
    more = Schedule(id="more", cycle=Cycle.DAY, points=(calc.Point(200.0),))
    whole = program(step("only", 60, {"hot": 72.0}, value=20.0), laid=(calc.Laid(calc.How.TIMES, "more", id="l"),))
    given = calc.value(whole, BEGAN, BEGAN, methods={"more": more})
    assert given.value == 40.0 and given.others["hot"] == 72.0


# At a value or beyond it


@pytest.mark.parametrize("boils_at", [96.0, 99.5, 100.5])
def test_at_or_above_never_stops_for_more(boils_at):
    run = Run(program(step("boil", 60, value=96.0, side=Side.ABOVE, **NEAR), LAST))
    assert not run.for_(600, own=95.9).reached
    assert run.told(own=96.0).reached
    assert run.for_(59 * MINUTE, own=boils_at).index == 0
    assert run.for_(MINUTE, own=boils_at).index == 1


def test_at_or_above_comes_back_as_far_as_close_enough():
    run = Run(program(step("boil", 60, value=96.0, side=Side.ABOVE, **NEAR), LAST))
    run.told(own=97.0)
    assert run.for_(60, own=95.0).step_time == 60
    place = run.for_(60, own=94.9)
    assert place.away and place.step_time == 60
    assert says(run.answer(), "96 °C") == "Boil, waits until it's back at 96 °C or more, 59 min left"


def test_at_or_below():
    run = Run(program(step("cool", value=21.0, side=Side.BELOW, **NEAR), LAST))
    # Not when it jumps past it upwards either, and one that's cooler from the start is there
    assert not run.told(own=30.0).reached
    assert says(run.answer(), "21 °C") == "Cool, until it's at 21 °C or less"
    assert run.told(own=12.0).index == 1


def test_it_waits_for_another_of_its_values():
    run = Run(program(step("heat", 5, {"hot": 72.0}, value=20.0, by="hot", **NEAR), LAST))
    # What's measured for its own value is of no matter
    assert not run.for_(60, own=72.0).reached
    assert not run.told(own=20.0, hot=71.4).reached
    assert says(run.answer(), "72 °C") == 'Heat, until "Hot water" is at 72 °C'
    assert run.told(hot=71.5).reached
    stands = run.answer().stands
    assert (stands.by, stands.by_name, stands.to) == ("hot", "Hot water", 72.0)
    assert run.for_(5 * MINUTE, hot=72.0).index == 1


def test_another_value_to_wait_for_is_to_be_reached_anew():
    heat = step("heat", 5, {"hot": 72.0}, value=72.0, **NEAR)
    run = Run(program(heat, LAST))
    run.for_(120, own=72.0)
    run.program = program(dataclasses.replace(heat, by="hot"), LAST)
    place = run.told(own=72.0, hot=30.0)
    assert not place.reached and place.step_time == 110
    run.program = program(dataclasses.replace(heat, side=Side.ABOVE), LAST)
    assert not run.told(own=71.5, hot=30.0).reached


def test_a_step_that_follows_a_schedule_can_wait_for_another_value():
    held = {"s": Schedule(id="s", kind="temperature", cycle=Cycle.DAY, points=(calc.Point(20.0),))}
    whole = program(step("day", 1, {"full": True}, does=Does.FOLLOW, schedule="s", by="full", **NEAR), LAST)
    calc.check_laid(whole, held)
    run = Run(whole)
    assert not run.told(full=0.0).reached
    assert calc.value(whole, run.at, place=calc.place(whole, run.record, run.at), methods=held).value == 20.0
    run.told(full=1.0)
    assert run.for_(60, full=1.0).index == 1


# A switch, and "done"


def test_a_switch_ends_it():
    run = Run(program(FILL, LAST))
    assert run.for_(120, full=0.0).index == 0
    assert run.answer().other("pump").value is True
    assert says(run.answer()) == 'Fill, until "Tun full" is on, at most 13 min more'
    assert run.told(full=1.0).index == 1
    (passed,) = run.passed
    # Nobody said that it's full, and nobody has to any more
    assert passed.reached and passed.undone == () and not passed.overdue
    assert run.answer().other("pump").what is Is.NOTHING


def test_so_does_done_whichever_is_first():
    run = Run(program(FILL, LAST))
    place = run.told(full=0.0)
    assert [(one.task, one.due, one.ends) for one in place.to_do] == [("is_full", True, True)]
    after = run.do(calc.done, "is_full")
    assert after.index == 1 and after.record.entered == run.at
    assert [(one.step, one.undone) for one in run.passed] == [("fill", ())]


def test_done_ends_it_without_a_sensor():
    run = Run(program(FILL, LAST))
    assert run.for_(60).index == 0
    assert run.do(calc.done, "is_full").index == 1


def test_done_ends_a_step_of_time_before_it():
    whole = program(step("rest", 30, tasks=(IS_FULL, Task("stir", "Stir", 5 * MINUTE))), LAST)
    at = BEGAN + timedelta(minutes=10)
    after = calc.done(whole, calc.begin(BEGAN), "is_full", at)
    assert after.index == 1 and after.passed[0].undone == (("stir", "Stir"),)
    # And its time does, when nobody says so
    assert calc.place(whole, calc.begin(BEGAN), BEGAN + timedelta(minutes=30)).index == 1


def test_done_in_a_frozen_step_leaves_the_next_frozen():
    run = Run(program(FILL, LAST))
    run.told(full=0.0)
    run.do(calc.freeze)
    after = run.do(calc.done, "is_full")
    assert after.index == 1 and after.frozen


@pytest.mark.parametrize("off", [5.0, None])
def test_done_while_it_stands_is_over_once_that_goes_on(off):
    run = Run(program(FILL, LAST))
    run.told(full=0.0)
    run.now(calc.cut(run.program, run.record, run.at, off, asks=off is None))
    run.at += timedelta(minutes=5)
    place = run.do(calc.done, "is_full")
    assert (place.index, place.cut, place.off, place.to_do[0].done) == (0, True, off, True)
    assert run.answer().other("pump").value is None and not run.passed
    # However it goes on: since somebody says so, or since it turns out that Mycodo was off for a short while
    if off is None:
        run.record = calc.go_on(run.record)
        place = run.do(calc.place)
    else:
        place = run.do(calc.resume)
    assert place.index == 1 and not place.cut and [one.step for one in run.passed] == ["fill"]
    assert run.passed[0].undone == ()


def test_a_step_that_its_put_into_again_isnt_done():
    run = Run(program(dataclasses.replace(FILL, length=600.0), LAST))
    run.told(full=0.0)
    run.now(calc.cut(run.program, run.record, run.at, 5.0))
    run.do(calc.done, "is_full")
    place = run.now(calc.shifted(run.program, run.record, run.at, seconds=60.0)[0])
    assert place.index == 0 and not place.cut and not place.to_do[0].done


# The longest it can last


def test_it_stops_when_it_lasts_too_long():
    run = Run(program(FILL, LAST))
    assert run.for_(15 * MINUTE - 10, full=0.0).index == 0
    place = run.told(full=0.0)
    assert place.cut and place.too_long and place.off is None and place.index == 0
    answer = run.answer()
    assert answer.what is Is.NOTHING and set(answer.others.values()) == {None}
    assert "longest" in answer.why and "longest" in answer.other("pump").why
    assert says(answer) == 'Fill, stands since it lasted the longest it can, waits for "Resume"'
    # What's measured then is of no matter
    assert run.for_(60, full=1.0).cut


def test_resume_gives_it_that_time_again():
    run = Run(program(FILL, LAST))
    run.for_(20 * MINUTE, full=0.0)
    assert not run.do(calc.resume).cut
    assert run.answer().other("pump").value is True
    assert not run.for_(15 * MINUTE - 10, full=0.0).cut
    assert run.told(full=0.0).cut
    # Somebody looked, and it's full: it's over once the program goes on
    assert run.do(calc.done, "is_full").cut
    assert run.do(calc.resume).index == 1


def test_the_time_it_stands_doesnt_count():
    run = Run(program(FILL, LAST))
    run.for_(5 * MINUTE, full=0.0)
    run.do(calc.freeze)
    assert run.for_(HOUR, full=0.0).longest_left == 10 * MINUTE
    run.do(calc.resume)
    run.for_(5 * MINUTE, full=0.0)
    # Twice, and with Mycodo off in between
    run.do(calc.freeze)
    run.at += timedelta(minutes=30)
    run.now(calc.cut(run.program, run.record, run.at, None))
    run.at += timedelta(minutes=30)
    run.do(calc.resume)
    assert run.for_(5 * MINUTE - 10, full=0.0).longest_left == 10
    assert run.told(full=0.0).too_long


def test_more_time_adds_to_it():
    run = Run(program(FILL, LAST))
    run.for_(14 * MINUTE, full=0.0)
    run.do(calc.more_time, 5 * MINUTE)
    assert run.for_(5 * MINUTE, full=0.0).longest_left == MINUTE


@pytest.mark.parametrize("minutes", [0, 20])
@pytest.mark.parametrize("comes", [590, 700, 800, 890])
def test_more_time_for_one_that_waits_is_more_to_wait(minutes, comes):
    fill = step("fill", minutes, {"pump": True, "full": True}, by="full", longest=(10 + minutes) * MINUTE, **NEAR)
    run = Run(program(fill, LAST))
    run.for_(540, full=0.0)
    place = run.do(calc.more_time, 5 * MINUTE)
    assert place.left == minutes * MINUTE and place.longest_left == (6 + minutes) * MINUTE
    run.for_(comes - 540 - 10, full=0.0)
    # It's as long as it was from there on, and the time added is all there
    run.for_(minutes * MINUTE, full=1.0)
    assert run.told(full=1.0).index == 1
    assert not run.last_place.cut


def test_less_time_and_the_same_again_is_as_it_was():
    run = Run(program(step("boil", 60, longest=70 * MINUTE), LAST))
    run.at += timedelta(minutes=10)
    before = run.do(calc.place)
    # The longest is never less than the program says
    less = run.do(calc.more_time, -10 * MINUTE)
    assert (less.left, less.longest_left) == (40 * MINUTE, 60 * MINUTE)
    again = run.do(calc.more_time, 10 * MINUTE)
    assert (again.left, again.longest_left) == (before.left, before.longest_left) == (50 * MINUTE, 60 * MINUTE)
    more = run.do(calc.more_time, 10 * MINUTE)
    assert (more.left, more.longest_left) == (60 * MINUTE, 70 * MINUTE)


def test_what_was_added_to_wait_can_be_taken_away():
    run = Run(program(dataclasses.replace(FILL, longest=600.0), LAST))
    run.for_(60, full=0.0)
    with pytest.raises(MethodError, match="It still waits"):
        run.do(calc.more_time, -MINUTE)
    run.do(calc.more_time, 5 * MINUTE)
    assert run.do(calc.more_time, -2 * MINUTE).longest_left == 12 * MINUTE
    # Not further than it has lasted
    run.for_(11 * MINUTE, full=0.0)
    assert run.do(calc.more_time, -MINUTE * 9).too_long


def test_it_goes_on_with_the_next_step():
    fill = dataclasses.replace(FILL, then=Overdue.NEXT, attended=False)
    run = Run(program(fill, LAST))
    place = run.for_(15 * MINUTE, full=0.0)
    assert place.index == 1 and place.record.entered == BEGAN + timedelta(minutes=15)
    (passed,) = run.passed
    assert passed.overdue and not passed.reached
    assert Passed.from_plain(json.loads(json.dumps(passed.plain()))) == passed


@pytest.mark.parametrize("waits", [{"tasks": (Task("t", "Look", waits=True),)}, {"ends": Ends.USER}])
def test_waiting_at_its_end_counts_too(waits):
    whole = program(step("empty", 5, {"pump": True}, longest=20 * MINUTE, value=20.0, **waits), LAST)
    begun = calc.begin(BEGAN)
    waiting = calc.place(whole, begun, BEGAN + timedelta(minutes=19))
    assert waiting.waiting and not waiting.cut
    assert calc.value(whole, BEGAN + timedelta(minutes=19), place=waiting).next_change == BEGAN + timedelta(minutes=20)
    # Whether it was looked at in between or not
    for record in (begun, waiting.record):
        stopped = calc.place(whole, record, BEGAN + timedelta(hours=1))
        assert stopped.cut and stopped.waiting and stopped.step_time == 5 * MINUTE
    resumed = calc.resume(whole, stopped.record, BEGAN + timedelta(hours=2))
    assert resumed.waiting and resumed.longest_left == 20 * MINUTE


def test_a_step_that_ends_in_time_isnt_stopped():
    whole = program(step("rest", 20, longest=20 * MINUTE), step("next", 1), LAST)
    place = calc.place(whole, calc.begin(BEGAN), BEGAN + timedelta(minutes=30))
    assert place.index == 2 and not place.cut and not any(one.overdue for one in place.passed)
    assert calc.place(whole, calc.begin(BEGAN), BEGAN + timedelta(minutes=5)).longest_at == BEGAN + timedelta(
        minutes=20
    )


def test_rounds_with_a_longest_time_arent_skipped():
    turn = step("turn", 10, longest=5 * MINUTE, then=Overdue.NEXT)
    whole = program(turn, step("rest", 10), repeat=Repeat.FOREVER)
    place = calc.place(whole, calc.begin(BEGAN), BEGAN + timedelta(minutes=15 * 7 + 1))
    assert (place.record.round, place.index) == (7, 0)


# Somebody should be there


def test_frozen_what_isnt_measured_is_off():
    values = {"hot": 72.0, "pump": True, "power": 100.0}
    whole = program(step("sparge", 30, values, value=76.0, attended=True), LAST)
    frozen = calc.freeze(whole, calc.begin(BEGAN), BEGAN + timedelta(minutes=5))
    answer = calc.value(whole, BEGAN + timedelta(minutes=6), place=frozen)
    assert answer.value == 76.0 and answer.others == {"hot": 72.0, "pump": None, "full": None, "power": None}
    assert "somebody should be there" in answer.other("pump").why and answer.stands.attended
    # In another step all of it goes on
    alone = dataclasses.replace(whole, steps=(dataclasses.replace(whole.steps[0], attended=False), LAST))
    frozen = calc.freeze(alone, calc.begin(BEGAN), BEGAN + timedelta(minutes=5))
    assert calc.value(alone, BEGAN + timedelta(minutes=6), place=frozen).other("pump").value is True


@pytest.mark.parametrize("kind", ["duty_cycle", "position_open", "brightness"])
def test_frozen_so_is_what_drives_an_output_whatever_its_kind(kind):
    power = Other("power", "Power", kind=kind)
    damp = Other("damp", "Humidity", kind="humidity")
    boil = step("boil", 60, {"power": 75.0, "damp": 60.0}, value=98.0, attended=True)
    whole = program(boil, step("rest", 60, {"damp": 60.0}, value=66.0, attended=True), others=(power, damp))
    frozen = calc.freeze(whole, calc.begin(BEGAN), BEGAN + timedelta(minutes=5))
    answer = calc.value(whole, BEGAN + timedelta(minutes=6), place=frozen)
    assert answer.value == 98.0 and answer.others == {"power": None, "damp": 60.0} and answer.off == ("power",)
    assert Answer.from_plain(json.loads(json.dumps(answer.plain()))) == answer
    assert "somebody should be there" in answer.other("power").why
    # A step that has none has nothing that's off
    later = calc.freeze(whole, calc.begin(BEGAN), BEGAN + timedelta(minutes=65))
    answer = calc.value(whole, BEGAN + timedelta(minutes=66), place=later)
    assert answer.value == 66.0 and answer.off == () and answer.other("power").why == ""
    # A program of nothing but that
    alone = Program(id="p", kind=kind, steps=(step("on", 60, value=75.0, attended=True),))
    frozen = calc.freeze(alone, calc.begin(BEGAN), BEGAN + timedelta(minutes=5))
    assert calc.value(alone, BEGAN + timedelta(minutes=6), place=frozen).what is Is.NOTHING


def test_frozen_so_is_a_method_that_is_read_by_the_run():
    whole = program(step("sparge", 30, attended=True), LAST)
    frozen = calc.freeze(whole, calc.begin(BEGAN), BEGAN + timedelta(minutes=5))
    pump = Schedule(id="s", on_off=True, cycle=Cycle.DAY, points=(calc.Point(True),))
    warm = Schedule(id="w", kind="temperature", cycle=Cycle.DAY, points=(calc.Point(20.0),))
    assert calc.value(pump, BEGAN + timedelta(minutes=6), by=frozen).what is Is.NOTHING
    assert calc.value(warm, BEGAN + timedelta(minutes=6), by=frozen).value == 20.0


# What it can't be


@pytest.mark.parametrize(
    ("whole", "says"),
    [
        (program(LAST, others=(HOT, dataclasses.replace(PUMP, id="hot"))), "Two of its other values"),
        (program(LAST, others=(HOT, dataclasses.replace(PUMP, name="hot WATER"))), "Two of its other values"),
        (program(LAST, others=(Other("x"),)), "needs a name"),
        (program(LAST, others=(dataclasses.replace(PUMP, kind="temperature"),)), "on or off"),
        (program(LAST, others=(dataclasses.replace(HOT, near=0.0),)), "close enough"),
        (program(LAST, others=(dataclasses.replace(HOT, lowest=5.0, highest=1.0),)), "the lowest first"),
        (program(step("a", 1, {"cold": 1.0})), "doesn't have"),
        (program(step("a", 1, {"pump": 1.0})), "on or off"),
        (program(step("a", 1, {"power": 101.0})), "above the highest"),
        (program(step("a", 1, by="cold", **NEAR)), "doesn't have"),
        (program(step("a", 1, by="power", **NEAR)), "of a kind of measurement"),
        (program(step("a", 1, by="hot", **NEAR)), "nothing from here"),
        (program(step("a", 1, {"pump": True}, by="pump", side=Side.ABOVE, **NEAR)), "no more and no less"),
        (program(step("a", 1, value=1.0, does=Does.LINE, side=Side.ABOVE, **NEAR), step("b", value=2.0)), "in a line"),
        (program(step("a", 1, longest=-1.0)), "longest"),
        (program(step("a", 1, longest=9.0, then=Overdue.NEXT, attended=True)), "only stop"),
        (program(step("a", longest=0.001, then=Overdue.NEXT, value=9.0, **NEAR), repeat=Repeat.FOREVER), "a second"),
        (program(step("a", tasks=(IS_FULL,))), "lasts no time"),
        (program(step("a", 1, tasks=(dataclasses.replace(IS_FULL, waits=True),))), "not both"),
    ],
)
def test_whats_wrong_with_it_is_said(whole, says):
    with pytest.raises(MethodError, match=says):
        calc.check(whole)


def test_beyond_a_value_needs_no_close_enough():
    calc.check(program(step("a", 1, value=1.0, side=Side.ABOVE, **NEAR), near=None))
    calc.check(program(step("a", 1, {"full": False}, by="full", **NEAR), near=None))


# Water that boils at 100.5, or only at 95: it says so instead of waiting for ever


def test_a_kettle_that_never_gets_there():
    heat = step("heat", value=96.0, side=Side.ABOVE, longest=HOUR, others={"power": 100.0}, **NEAR)
    run = Run(program(heat, step("boil", 60, {"power": 75.0}), LAST, away=Away.WAIT))
    assert run.for_(HOUR, own=95.0).too_long
    run.do(calc.next_step)
    assert run.answer().other("power").value == 75.0 and run.for_(HOUR, own=95.0).index == 2
