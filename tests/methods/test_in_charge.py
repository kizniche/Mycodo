"""What a user does with a program that runs: stops it, sets one of its values for this step, and has a sensor tick off
what's to do."""

import dataclasses
import json
from datetime import timedelta

import pytest

from mycodo import methods as calc
from mycodo.methods import Answer, Counted, Does, Is, MethodError, Record, Side, Soak, Task
from mycodo.methods.words import says

from .test_endings import FILL, LAST, MINUTE, NEAR, Run, program, step

MASH = step("mash", 60, {"hot": 72.0, "pump": True}, value=66.0, **NEAR)
BOIL = step("boil", 60, {"power": 75.0, "pump": True}, attended=True)


def set_(run, id, value, seconds=None, back=False):
    given = {"seconds": seconds, "back": back}
    return run.now(calc.set_value(run.program, run.record, id, value, run.at, **given))


# Stop


@pytest.mark.parametrize("first", [MASH, BOIL, step("rest", 60, {"pump": True}, value=20.0)])
def test_stopped_it_gives_nothing_and_goes_on_where_it_was(first):
    run = Run(program(first, LAST))
    run.for_(600, own=66.0)
    run.do(calc.stop)
    run.at += timedelta(hours=5)
    place, answer = run.do(calc.place), run.answer()
    assert place.cut and place.stopped and place.left == pytest.approx(3000, abs=11)
    assert answer.what is Is.NOTHING and answer.why == "It stands since it was stopped"
    assert set(answer.others.values()) == {None} and answer.other("pump").why == answer.why
    assert says(answer) == f'{first.name}, stands since it was stopped, waits for "Resume"'
    assert Answer.from_plain(json.loads(json.dumps(answer.plain()))) == answer
    run.do(calc.resume)
    assert not run.last_place.cut and not run.last_place.stopped
    assert run.answer().other("pump").value is True
    assert run.last_place.left == pytest.approx(3000, abs=11)


def test_one_of_days_can_be_stopped_too():
    run = Run(program(step("grow", 14 / 60, value=24.0, counted=Counted.DAYS), LAST))
    run.at += timedelta(days=3, hours=1)
    assert run.do(calc.stop).day == 4
    run.at += timedelta(days=30)
    assert run.do(calc.resume).day == 4 and run.passed == []


def test_whatever_it_was_in_it_can_be_stopped():
    waits = step("grain", 0, value=66.0, tasks=(Task("grain", "Add the grain", waits=True),))
    run = Run(program(waits, LAST))
    assert run.do(calc.place).waiting
    run.do(calc.stop)
    assert run.answer().what is Is.NOTHING
    # What's done meanwhile is ticked off, and the next step begins with "Resume"
    assert run.do(calc.done, "grain").cut
    run.do(calc.resume)
    assert run.record.step == "last"
    run.do(calc.freeze)
    assert run.do(calc.stop).cut and run.answer().what is Is.NOTHING
    assert not run.do(calc.resume).frozen


def test_stopped_it_doesnt_go_on_by_itself_once_its_known_how_long_mycodo_was_off():
    run = Run(program(MASH, LAST))
    run.for_(600, own=66.0)
    off = calc.cut(run.program, run.record, run.at, None, asks=True)
    stopped = calc.stop(run.program, off.record, run.at)
    soak = Soak.of_more(stopped.record.more)
    assert soak.cut and soak.stopped and not soak.asks
    # One that was stopped already stays as it is
    again = calc.stop(run.program, stopped.record, run.at + timedelta(hours=1))
    assert again.record == stopped.record


def test_its_longest_time_stands_while_its_stopped():
    run = Run(program(FILL, LAST))
    run.for_(300, full=0.0)
    run.do(calc.stop)
    run.at += timedelta(hours=1)
    run.do(calc.resume)
    assert run.last_place.longest_left == pytest.approx(600, abs=1)


def test_one_that_doesnt_run_cant_be_stopped():
    whole = program(step("only", 1, value=20.0))
    run = Run(whole)
    run.at += timedelta(minutes=2)
    with pytest.raises(MethodError, match="It's finished"):
        run.do(calc.stop)
    with pytest.raises(MethodError, match="hasn't started"):
        calc.stop(whole, calc.begin(run.at + timedelta(days=1)), run.at)


# A value of its own


def test_a_value_is_another_one_until_the_step_is_over():
    run = Run(program(step("rest", 10, {"pump": True, "power": 50.0}, value=20.0), step("next", 10, {"pump": True})))
    set_(run, "", 25.0)
    set_(run, "pump", False)
    set_(run, "power", None)
    answer = run.answer()
    assert answer.value == 25.0 and answer.other("pump").value is False and answer.other("power").what is Is.NOTHING
    assert set(answer.stands.own) == {"", "pump", "power"}
    assert Answer.from_plain(json.loads(json.dumps(answer.plain()))) == answer
    assert set_(run, "pump", None, back=True).own == ("", "power")
    assert run.answer().other("pump").value is True
    # The program itself is as it was, and so is the next step
    assert run.program.steps[0].value == 20.0
    run.at += timedelta(minutes=11)
    run.do(calc.place)
    answer = run.answer()
    assert answer.stands.step == "next" and answer.other("pump").value is True and answer.stands.own == ()


def test_a_value_for_some_seconds():
    run = Run(program(step("rest", 10, {"pump": False}), LAST))
    set_(run, "pump", True, seconds=5)
    answer = run.answer()
    assert answer.other("pump").value is True
    # It's asked again as that's over
    assert answer.next_change == run.at + timedelta(seconds=5) == answer.other("pump").next_change
    run.at += timedelta(seconds=5)
    assert run.answer().other("pump").value is False and run.answer().stands.own == ()
    # The clock was set meanwhile: it's over as many seconds later
    set_(run, "pump", True, seconds=5)
    run.record, run.at = calc.moved(run.record, 3600), run.at + timedelta(seconds=3604)
    assert run.answer().other("pump").value is True
    run.at += timedelta(seconds=1)
    assert run.answer().other("pump").value is False


def test_after_some_seconds_its_back_at_what_a_user_set_before():
    run = Run(program(step("rest", 10, {"pump": False}), LAST))
    set_(run, "pump", True)
    set_(run, "pump", False, seconds=30)
    assert run.answer().other("pump").value is False and run.answer().stands.own == ("pump",)
    # Another one for some time takes the place of that
    set_(run, "pump", None, seconds=5)
    run.at += timedelta(seconds=5)
    assert run.answer().other("pump").value is True and run.answer().stands.own == ("pump",)
    set_(run, "pump", False, seconds=30)
    set_(run, "pump", None, back=True)
    assert run.answer().other("pump").value is False and run.answer().stands.own == ()
    # One for the rest of the step ends one for some time
    set_(run, "pump", True, seconds=30)
    set_(run, "pump", False)
    run.at += timedelta(seconds=31)
    assert run.answer().other("pump").value is False


def test_a_step_waits_for_the_value_it_has_now():
    run = Run(program(MASH, LAST))
    run.for_(600, own=66.0)
    left = run.last_place.left
    set_(run, "", 68.0)
    place = run.for_(60, own=66.0)
    assert not place.reached and not place.counting and place.left == left
    place = run.for_(60, own=68.2)
    assert place.reached and place.counting and place.left == pytest.approx(left - 50, abs=1)
    # Back at what the program says, that's to be reached again
    set_(run, "", None, back=True)
    assert not run.for_(60, own=68.2).counting
    assert run.for_(60, own=66.0).counting


def test_it_stays_while_the_step_has_yet_to_be_reached():
    run = Run(program(MASH, LAST))
    set_(run, "pump", False)
    run.for_(600, own=60.0)
    assert run.for_(60, own=66.0).own == ("pump",)


def test_frozen_what_was_set_before_is_off_and_whats_set_then_counts():
    run = Run(program(BOIL, LAST))
    set_(run, "power", 60.0)
    run.do(calc.freeze)
    assert run.answer().other("power").what is Is.NOTHING
    set_(run, "pump", True, seconds=5)
    assert run.answer().other("pump").value is True and run.answer().other("power").what is Is.NOTHING
    run.at += timedelta(seconds=5)
    assert run.answer().other("pump").what is Is.NOTHING
    run.do(calc.resume)
    assert run.answer().other("power").value == 60.0
    set_(run, "pump", True)
    run.do(calc.freeze)
    assert run.answer().other("pump").what is Is.NOTHING


@pytest.mark.parametrize(
    ("id", "value", "said"),
    [
        ("cold", 1.0, "no such value"),
        ("pump", 1.0, "on or off"),
        ("", True, "has to be a number"),
        ("power", 120.0, "above the program's highest"),
        ("power", -1.0, "below the program's lowest"),
        ("", None, "the step waits for it"),
    ],
)
def test_what_a_value_cant_be(id, value, said):
    run = Run(program(MASH, LAST))
    with pytest.raises(MethodError, match=said):
        set_(run, id, value)


def test_a_value_that_changes_by_itself_cant_be_set():
    rise = step("rise", 60, value=20.0, does=Does.LINE)
    run = Run(program(rise, step("top", 60, value=80.0)))
    with pytest.raises(MethodError, match="changes in a line"):
        set_(run, "", 30.0)
    set_(run, "pump", True)
    assert run.answer().other("pump").value is True
    with pytest.raises(MethodError, match="Say for how long"):
        set_(run, "pump", True, seconds=0)
    run.do(calc.stop)
    with pytest.raises(MethodError, match='press "Resume" first'):
        set_(run, "pump", True)


# Ticked off by a sensor

IN = Task("in", "It's all in the kettle", by="full", to=True)


def test_a_switch_ticks_off_what_the_step_waits_for():
    run = Run(program(step("pump", 0, {"pump": True}, tasks=(dataclasses.replace(IN, waits=True),)), LAST))
    assert run.for_(60, full=0.0).waiting
    # Nothing measured says nothing
    assert run.for_(60).waiting
    assert not run.for_(10, full=1.0).waiting and run.record.step == "last"
    assert [one.step for one in run.passed] == ["pump"]


def test_a_switch_ends_a_step_that_has_a_time():
    run = Run(program(step("pump", 60, tasks=(dataclasses.replace(IN, ends=True),)), LAST))
    run.for_(60, full=0.0)
    run.told(full=1.0)
    assert run.record.step == "last" and len(run.passed) == 1


def test_only_what_has_come_is_ticked_off():
    task = Task("hot", "Heat the spoon", after=10 * MINUTE, by="hot", to=80.0)
    run = Run(program(step("rest", 60, tasks=(task,)), LAST))
    assert not run.for_(300, hot=90.0).to_do[0].done
    assert not run.for_(600, hot=79.0).to_do[0].done
    assert run.told(hot=80.0).to_do[0].done
    below = Task("cold", "Let it cool", by="hot", to=20.0, side=Side.BELOW)
    run = Run(program(step("rest", 60, tasks=(below,)), LAST))
    assert not run.told(hot=20.5).to_do[0].done and run.told(hot=20.0).to_do[0].done


def test_what_ends_a_step_that_repeats_ticks_off_nothing_in_the_next_round():
    ends = dataclasses.replace(IN, ends=True)
    later = Task("lid", "Close the lid", after=5 * MINUTE, by="full", to=True)
    run = Run(program(step("fill", 60, tasks=(ends, later)), repeat=calc.Repeat.TIMES, times=5))
    run.for_(600, full=0.0)
    run.told(full=1.0)
    assert run.record.round == 1
    assert [one.done for one in run.answer().stands.to_do] == [False, False]


def test_nothing_is_ticked_off_while_it_stands():
    for how in (calc.stop, calc.freeze):
        run = Run(program(step("rest", 60, tasks=(IN,)), LAST))
        run.do(how)
        assert not run.told(full=1.0).to_do[0].done


@pytest.mark.parametrize(
    ("task", "said"),
    [
        ({"by": "cold", "to": 1.0}, "isn't one of the program's values"),
        ({"by": "power", "to": 1.0}, "a plain number"),
        ({"by": "full"}, "say what"),
        ({"by": "full", "to": 1.0}, "on or off"),
        ({"by": "hot", "to": 80.0, "side": Side.NEAR}, "not near it"),
    ],
)
def test_what_cant_tick_something_off(task, said):
    with pytest.raises(MethodError, match=said):
        calc.check(program(step("rest", 60, tasks=(Task("t", "It", **task),)), LAST))


def test_an_older_record_is_read():
    record = calc.begin(Run(program(LAST)).at).plain()
    record["more"] = {"own": [{"id": "pump", "value": True}, {"value": 3}, "x"], "stopped": True}
    soak = Soak.of_more(Record.from_plain(record).more)
    assert [(one.id, one.value, one.until, one.anyway) for one in soak.own] == [("pump", True, None, False)]
    assert soak.stopped and Soak.of_more(json.loads(json.dumps(soak.more()))) == soak
