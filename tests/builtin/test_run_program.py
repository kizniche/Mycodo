"""The Function that runs a program: which Actions it runs as steps pass, what it shows and what it records."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from mycodo.builtin.functions import run_program
from mycodo.methods import Answer as MethodAnswer
from mycodo.methods import Is, Passed, Side, Soon, Stands, ToDo
from mycodo.module import ModuleError
from mycodo.module.program import Missed
from mycodo.module.testing import FakeContext, create

GROW = "0b7c3a52-6f0e-4d57-9d3e-3a1f6c2b9e10"
NOW = datetime.now(UTC)
STEPS = [("a", "Germinate", 3), ("b", "Vegetative", 28), ("c", "Flower", 60)]


def at(number, round=1, day=1, value=24.0, **more):
    """An answer of a program that stands in its step of that number."""
    step, name, days = STEPS[number - 1]
    before = sum(days for _, _, days in STEPS[: number - 1])
    stands = Stands(step, number, 3, name, round, day, days, before + day, 91, NOW + timedelta(days=9), **more)
    return MethodAnswer(Is.VALUE, value, stands=stands)


def left(*numbers, round=1):
    return [Passed(STEPS[one - 1][0], one - 1, round - 1, NOW, NOW, STEPS[one - 1][1]) for one in numbers]


@pytest.fixture
def grow():
    """The Function set up in its first step, and its context."""
    return made()


def made(answer=None, **options):
    context = FakeContext(methods={GROW: answer or at(1)})
    return create(run_program.RunProgram, {"program": {"method": GROW}} | options, context), context


def ran(context):
    """The lists that were run since this was asked, each with the step it was run for."""
    lists = [(which, values["step"]) for which, values in zip(context.lists_run, context.actions_run, strict=True)]
    context.lists_run.clear()
    return context.actions_run.clear() or lists


def goes(function, context, answer, passed=()):
    context.method_values[GROW], context.program_passed = answer, list(passed)
    function.run()
    return ran(context)


def test_a_step_that_ends_and_one_that_begins(grow):
    function, context = grow
    function.run()
    values = dict(context.actions_run[0])
    assert ran(context) == [("begins", 1)]
    assert values["message"] == "Step 1, Germinate, begins" and values["value"] == 24.0
    assert (values["step_name"], values["round"], values["day"], values["run_day"]) == ("Germinate", 1, 1, 1)
    # Once for a step, however often it's run in it
    assert goes(function, context, at(1, day=3)) == []
    assert goes(function, context, at(2), left(1)) == [("ends", 1), ("begins", 2)]
    # The same step in the next round is another
    assert goes(function, context, at(2, round=2), [*left(2, 3), *left(1, round=2)]) == [("begins", 2)]


def test_its_not_begun_again_after_a_restart(grow):
    function, context = grow
    function.run()
    after = FakeContext(methods={GROW: at(1)})
    after.run_state = dict(context.run_state)
    later = create(run_program.RunProgram, {"program": {"method": GROW}}, after)
    later.run()
    assert ran(after) == []
    # One step passed while Mycodo was off: seen to, late
    assert goes(later, after, at(2), left(1)) == [("ends", 1), ("begins", 2)]


@pytest.mark.parametrize(
    ("wanted", "lists"),
    [
        ("current", [("begins", 3)]),
        ("every", [("ends", 1), ("begins", 2), ("ends", 2), ("begins", 3)]),
        ("none", []),
    ],
)
def test_more_than_one_step_passed(wanted, lists):
    function, context = made(after_time_off=wanted)
    function.run()
    ran(context)
    assert goes(function, context, at(3), left(1, 2)) == lists
    # Seen to, also when nothing was run for it
    assert goes(function, context, at(3)) == []


def test_every_step_that_passed_is_told_from_the_oldest_that_is_kept():
    function, context = made(after_time_off="every")
    function.run()
    ran(context)
    # The step it had seen to isn't among those that are kept: the first of them began and ended
    lists = goes(function, context, at(2, round=5), [*left(2, 3, round=4), *left(1, round=5)])
    assert lists[:2] == [("begins", 2), ("ends", 2)] and lists[-1] == ("begins", 2) and len(lists) == 7


def test_its_finished(grow):
    function, context = grow
    function.run()
    ran(context)
    over = at(3, finished=True, value=18.0)
    over = MethodAnswer(over.what, over.value, finishes=NOW, stands=over.stands)
    assert goes(function, context, over, left(3)) == [("begins", 3), ("ends", 3), ("finished", 3)]
    assert context.shown.startswith("Finished ")
    # Its value goes on, and is recorded alone
    assert context.stored[-1][0] == {run_program.VALUE: 18.0}
    assert goes(function, context, over) == []


def over(number, finishes, **more):
    found = at(number, finished=True, value=None, **more)
    return MethodAnswer(Is.FINISHED, finishes=finishes, stands=found.stands)


LATER = NOW + timedelta(hours=1)


def ends_in(number, round=1):
    step, name, _ = STEPS[number - 1]
    return Passed(step, number - 1, round - 1, NOW, LATER, name)


@pytest.mark.parametrize(
    ("before", "answer", "passed", "over_in", "lists"),
    [
        # A program for so long, or until a date: over in the middle of its second step
        (2, over(2, LATER), [], ends_in(2), [("ends", 2), ("finished", 2)]),
        # Over as a step ended: that one's among those it passed. When the answer says it's over is of no use:
        # with a method laid over the program, that's when both are, or not known
        (3, over(3, NOW), left(3), ends_in(3), [("ends", 3), ("finished", 3)]),
        (3, over(3, None), left(3), ends_in(3), [("ends", 3), ("finished", 3)]),
        (2, over(2, NOW - timedelta(days=9)), [], ends_in(2), [("ends", 2), ("finished", 2)]),
        # Over as it was to enter its last step, or the one it was in was taken out
        (2, over(3, NOW), left(2), None, [("ends", 2), ("finished", 3)]),
        (3, over(2, NOW), [], None, [("finished", 2)]),
    ],
)
def test_the_step_it_finishes_in_ends(grow, before, answer, passed, over_in, lists):
    function, context = grow
    goes(function, context, at(before))
    context.program_over_in = over_in
    assert goes(function, context, answer, passed) == lists
    assert goes(function, context, answer) == []


@pytest.mark.parametrize(
    ("wanted", "lists"),
    [
        ("current", [("finished", 2)]),
        ("every", [("ends", 1), ("begins", 2), ("ends", 2), ("finished", 2)]),
        ("none", []),
    ],
)
def test_the_step_it_finishes_in_counts_as_one_that_passed(wanted, lists):
    function, context = made(after_time_off=wanted)
    goes(function, context, at(1))
    context.program_over_in = ends_in(2)
    assert goes(function, context, over(2, LATER), left(1)) == lists


def test_a_step_that_gives_nothing_runs_its_actions_and_says_why(grow):
    function, context = grow
    goes(function, context, at(1))
    empty = MethodAnswer(Is.NO_VALUE, why="Lights has no points yet", stands=at(2).stands)
    assert goes(function, context, empty, left(1)) == [("ends", 1), ("begins", 2)]
    assert context.problems[-1] == "Lights has no points yet" and context.shown.startswith("Day 4 of 91, Vegetative")
    goes(function, context, at(2))
    assert context.problems[-1] == ""


def test_what_passed_is_kept_while_it_isnt_known_where_it_is(grow):
    function, context = grow
    goes(function, context, at(1))
    with pytest.raises(ModuleError, match="still being brought up"):
        goes(function, context, MethodAnswer(Is.NO_VALUE, why="It's still being brought up to now"), left(1))
    assert ran(context) == []
    # And the step it was in hasn't begun again after that
    assert goes(function, context, at(2), context.program_passed) == [("ends", 1), ("begins", 2)]


def test_another_program_goes_on_in_a_step_that_has_begun(grow):
    function, context = grow
    goes(function, context, at(2))
    context.program_carried = {"b": "z"}
    other = MethodAnswer(Is.VALUE, 25.0, stands=Stands("z", 2, 3, "Leaf"))
    assert goes(function, context, other) == []
    # Its end is that step's
    passed = [Passed("z", 1, 0, NOW, NOW, "Leaf")]
    assert goes(function, context, at(3), passed) == [("ends", 2), ("begins", 3)]


def test_what_it_shows_and_records(grow):
    function, context = grow
    goes(function, context, at(2, day=9))
    assert context.shown.startswith("Day 12 of 91, Vegetative, day 9 of 28, until ")
    assert context.stored[-1][0] == {0: 12, 1: 2, 2: 9, 3: 24.0}
    goes(function, context, at(2, day=9, frozen=True))
    assert context.shown == "Day 12 of 91, Vegetative, day 9 of 28, frozen"
    goes(function, context, at(2, day=9, waiting=True))
    assert context.shown.endswith('day 9 of 28, waits for "Next step"')
    # Minutes, in a step without a name: there are no days
    short = MethodAnswer(Is.VALUE, True, stands=Stands("x", 2, 4, round=3))
    goes(function, context, short)
    assert context.shown == "Step 2 of 4, round 3"
    assert context.stored[-1][0] == {1: 2, 3: 1.0}


def test_before_its_date_nothing_is_run(grow):
    function, context = grow
    function.run()
    ran(context)
    waits = MethodAnswer(Is.NOT_STARTED, why="It hasn't started", next_change=datetime(2031, 5, 4, 12, tzinfo=UTC))
    stored = len(context.stored)
    assert goes(function, context, waits) == [] and len(context.stored) == stored
    assert context.shown.startswith("Starts 2031-05-04 ")
    # And its first step begins then, also when it was in that one before
    assert goes(function, context, at(1)) == [("begins", 1)]


def test_a_program_that_cant_be_used_is_said(grow):
    function, context = grow
    context.method_values[GROW] = MethodAnswer(Is.NO_VALUE, why="Grow has no steps")
    with pytest.raises(ModuleError, match="Grow has no steps"):
        function.run()


def test_its_commands(grow):
    function, context = grow
    function.run()
    ran(context)
    assert function.freeze().startswith("Day 1 of 91, Germinate, day 1 of 3")
    function.resume()
    function.next_step()
    function.at_day(12)
    function.move(-2, "days")
    function.move(1.5, "hours")
    function.move(10, "minutes")
    assert ran(context) == []
    asked = [("freeze", {}), ("resume", {}), ("next_step", {}), ("at_day", {"day": 12})]
    asked += [("moved", {"seconds": 0.0, "days": -2}), ("moved", {"seconds": 5400.0, "days": 0})]
    assert context.program_asked == [*asked, ("moved", {"seconds": 600.0, "days": 0})]
    # A part of a day isn't one
    with pytest.raises(ModuleError, match="whole ones"):
        function.move(1.5, "days")
    # Its step begins again with these, also when it's the one it was in
    function.previous_step()
    assert ran(context) == [("begins", 1)]
    function.start_over(date(2031, 5, 4))
    assert ran(context) == [("begins", 1)]
    assert context.program_asked[-1] == ("start_over", {"on": "2031-05-04"})


# Steps that wait for the measurement

PROBE = {"measurement": "0b7c3a52-6f0e-4d57-9d3e-3a1f6c2b9e11"}


def waits(number=1, round=1, **more):
    """An answer of a program in such a step, with an hour left."""
    step, name, _ = STEPS[number - 1]
    stands = Stands(step, number, 3, name, round, **{"near": True, "left": 3600.0} | more)
    return MethodAnswer(Is.VALUE, 66.0, stands=stands)


def test_its_reached_once_for_each_time_the_step_begins():
    function, context = made(waits(), measurement=PROBE)
    context.program_goal = 66.0
    function.run()
    assert ran(context) == [("begins", 1)] and context.shown.endswith("Germinate, until it's at 66")
    assert context.stored[-1][0][run_program.COUNTING] == 0.0
    there = waits(reached=True, counting=True)
    context.method_values[GROW] = there
    function.run()
    assert context.actions_run[0]["message"] == "Step 1, Germinate, is at 66"
    assert ran(context) == [("reached", 1)] and context.shown.endswith("Germinate, 1 h left")
    assert context.stored[-1][0][run_program.COUNTING] == 1.0
    assert goes(function, context, there) == []
    # Away again, and back: that's not another time
    assert goes(function, context, waits(reached=True, away=True)) == []
    assert context.shown.endswith("waits until it's back at 66, 1 h left")
    # Without a measurement it isn't known to be away
    assert goes(function, context, waits(reached=True)) == []
    assert context.shown.endswith("waits for the measurement, 1 h left")
    assert goes(function, context, there) == []
    assert goes(function, context, waits(2, reached=True), left(1)) == [("ends", 1), ("begins", 2), ("reached", 2)]
    assert goes(function, context, waits(1, round=2), left(2)) == [("ends", 2), ("begins", 1)]
    assert goes(function, context, waits(1, round=2, reached=True)) == [("reached", 1)]
    # Started over by a user: from the beginning
    context.run_state.clear()
    assert goes(function, context, there) == [("begins", 1), ("reached", 1)]


def test_one_that_was_reached_and_over_between_two_runs():
    function, context = made(waits(), measurement=PROBE)
    function.run()
    ran(context)
    [passed] = left(1)
    passed = Passed(passed.step, passed.number, passed.round, passed.entered, passed.left, passed.name, True)
    assert goes(function, context, waits(2), [passed]) == [("reached", 1), ("ends", 1), ("begins", 2)]


def test_late_is_said_once_and_it_goes_on_waiting():
    function, context = made(waits(), measurement=PROBE)
    function.run()
    ran(context)
    context.program_goal = 66.0
    late = waits(late=True)
    context.method_values[GROW] = late
    function.run()
    assert context.actions_run[0]["message"] == "Step 1, Germinate, isn't at 66 yet"
    assert ran(context) == [("late", 1)] and context.shown.endswith("until it's at 66, later than it should be")
    assert goes(function, context, late) == []


def test_what_it_waits_for_isnt_there():
    function, context = made(waits(), measurement=PROBE)
    context.program_measured = False
    # Not at once: as it starts, its sensor may not have measured yet
    function.run()
    assert context.problems[-1] == "" and context.again == pytest.approx(120, abs=1)
    function._first_since -= 121
    function.run()
    assert context.problems[-1] == "The step waits: its measurement has no value that's new enough"
    # It had one, which is too old now: that's said at once
    context.program_measured = True
    function.run()
    assert context.problems[-1] == ""
    function._first_since = None
    context.program_measured = False
    function.run()
    assert "new enough" in context.problems[-1]
    function, context = made(waits())
    function.run()
    assert context.problems[-1] == "The step waits for a measurement, and none is chosen"
    # Not while it stands for another reason, nor for a step by the clock
    for answer in (waits(frozen=True), waits(waiting=True), at(1, counting=True)):
        function, context = made(answer)
        function.run()
        assert not any(context.problems)


def test_it_stands_since_mycodo_was_off(monkeypatch):
    def stands(off):
        found = waits(cut=True, off=off)
        return MethodAnswer(Is.NOTHING, stands=found.stands)

    function, context = made(stands(10_800.0), measurement=PROBE)
    context.run_state[run_program.AT] = [STEPS[0][0], 1]
    function.run()
    assert context.actions_run[-1]["message"] == 'Mycodo was off for 3 h. "Resume" goes on with step 1, Germinate'
    assert ran(context) == [("stands", 1)]
    assert context.shown.endswith('Germinate, stands since Mycodo was off for 3 h, waits for "Resume"')
    assert goes(function, context, stands(10_800.0)) == []
    # In the same step: its beginning isn't one again
    assert goes(function, context, waits()) == [("goes_on", 1)]
    assert goes(function, context, waits()) == []
    # It isn't known how long it was: that can come with the right time, and it goes on by itself
    now = 1000.0
    monkeypatch.setattr(run_program.time, "monotonic", lambda: now)
    assert goes(function, context, stands(None)) == []
    now += 299
    assert goes(function, context, stands(None)) == []
    now += 2
    assert goes(function, context, stands(None)) == [("stands", 1)]


def test_a_step_it_stands_before_begins_as_it_goes_on():
    task = ToDo("s", "Stir", due=True)
    function, context = made(at(1, cut=True, off=5.0, attended=True, to_do=(task,)))
    function.run()
    assert ran(context) == [("stands", 1)]
    # As one it came to while the step before was over
    assert goes(function, context, at(1, to_do=(task,))) == [("begins", 1), ("to_do", 1)]
    assert goes(function, context, at(2, cut=True, off=5.0), left(1)) == [("ends", 1), ("stands", 2)]
    assert goes(function, context, at(2)) == [("begins", 2), ("all_done", 2)]


def test_more_time():
    function, context = made(waits(reached=True, counting=True), measurement=PROBE)
    assert function.more_time(5) == "Germinate, 1 h left"
    assert context.program_asked == [("more_time", {"seconds": 300})]


# What's to do in a step

GRAIN, STIR = ToDo("g", "Add the grain", due=True, waits=True), ToDo("s", "Stir", left=600.0)


def test_each_thing_to_do_is_told_once_when_it_comes():
    function, context = made(at(1, to_do=(STIR,)))
    function.run()
    assert ran(context) == [("begins", 1)]
    come = ToDo("s", "Stir", due=True)
    context.method_values[GROW] = at(1, to_do=(GRAIN, come))
    function.run()
    said = [(values["message"], values["task"]) for values in context.actions_run]
    assert said == [
        ("To do in step 1, Germinate: Add the grain", "Add the grain"),
        ("To do in step 1, Germinate: Stir", "Stir"),
    ]
    assert ran(context) == [("to_do", 1), ("to_do", 1)]
    assert goes(function, context, at(1, to_do=(GRAIN, come))) == []
    # In the next round of the step they come again, but not one that was done before that
    done = ToDo("g", "Add the grain", due=True, done=True)
    again = goes(function, context, at(1, round=2, to_do=(done, come)), left(1))
    assert again == [("ends", 1), ("begins", 1), ("to_do", 1)]


def test_done_is_for_what_has_waited_longest():
    function, context = made(at(1, to_do=(GRAIN, STIR)))
    assert function.done().startswith('"Add the grain" is done. Day 1 of 91')
    context.method_values[GROW] = at(1, to_do=(ToDo("g", "Add the grain", due=True, done=True), STIR))
    # What was missed comes after that, and what hasn't come yet isn't guessed
    context.program_missed = [Missed("l", "Take the lid off", 1)]
    assert function.done().startswith('"Take the lid off" is done')
    context.program_missed = []
    with pytest.raises(ModuleError, match="nothing to do now"):
        function.done()
    # By what it's called, or its ID
    function.done("stir")
    function.done("s")
    assert [given["task"] for do, given in context.program_asked if do == "done"] == ["g", "l", "s", "s"]
    with pytest.raises(ModuleError, match='no "x" to do'):
        function.done("x")
    # Pressed twice
    for again in ("g", "Add the grain"):
        with pytest.raises(ModuleError, match='^"Add the grain" is done already$'):
            function.done(again)
    with pytest.raises(ModuleError, match="^That's done already$"):
        function.done("l", 1)


def test_done_is_for_the_round_it_was_to_do_in():
    function, context = made(at(1, round=2, to_do=(GRAIN,)))
    context.program_missed = [Missed("g", "Add the grain", 1, round=1)]
    for given in ({"round": 1}, {"round": 2}, {}):
        function.done("g", **given)
    assert [given["round"] for do, given in context.program_asked if do == "done"] == [1, 2, 2]


@pytest.mark.parametrize("again", ["start_over", "previous_step"])
def test_whats_to_do_is_told_again_when_its_step_begins_again(again):
    function, context = made(at(1, to_do=(GRAIN,)))
    function.run()
    assert ran(context) == [("begins", 1), ("to_do", 1)]
    getattr(function, again)()
    assert ran(context) == [("begins", 1), ("to_do", 1)]
    function.run()
    assert ran(context) == []


@pytest.mark.parametrize(
    ("off", "wanted", "lists"),
    [
        (1, "current", [("to_do", 1), ("ends", 1), ("begins", 2)]),
        (2, "current", [("begins", 3)]),
        (2, "every", [("to_do", 1), ("ends", 1), ("begins", 2), ("to_do", 2), ("ends", 2), ("begins", 3)]),
        (2, "none", []),
    ],
)
def test_what_came_as_its_step_ended_is_told(off, wanted, lists):
    function, context = made(at(1), after_time_off=wanted)
    function.run()
    ran(context)
    passed = [replace(one, undone=((f"t{one.number}", "Feed"),)) for one in left(*range(1, off + 1))]
    context.method_values[GROW], context.program_passed = at(off + 1), passed
    function.run()
    said = [values["message"] for values in context.actions_run if values["message"].startswith("To do")]
    assert ran(context) == lists
    assert said == [f"To do in step {step}, {STEPS[step - 1][1]}: Feed" for which, step in lists if which == "to_do"]


def test_what_was_told_isnt_told_again_as_its_step_ends():
    function, context = made(at(1, to_do=(GRAIN,)))
    function.run()
    ran(context)
    passed = [replace(left(1)[0], undone=(("g", "Add the grain"),))]
    context.program_missed = [Missed("g", "Add the grain", 1)]
    assert goes(function, context, at(2), passed) == [("ends", 1), ("begins", 2)]


# Told of before it comes, and again until it's done


@pytest.fixture
def now(monkeypatch):
    """The time it goes by, which a test sets."""
    time = SimpleNamespace(is_=1_800_000_000.0)
    monkeypatch.setattr("mycodo.builtin.functions.run_program.time.time", lambda: time.is_)
    return time


def said(context):
    found = [(which, values["message"]) for which, values in zip(context.lists_run, context.actions_run, strict=True)]
    context.lists_run.clear()
    context.actions_run.clear()
    return found


def test_whats_told_of_before_it_comes_is_told_once_each_round():
    function, context = made(at(1, soon_in=240.0))
    function.run()
    said(context)
    assert context.again == 240.0
    hops = Soon("h", "Add the hops", "b", 2, "Boil", 1, 299.6)
    context.method_values[GROW] = at(1, soon=(hops,), soon_in=60.0)
    function.run()
    assert said(context) == [("soon", "In 5 min, in step 2, Boil: Add the hops")]
    assert context.again == 60.0
    # Not a second time, also after it stood, and with more time
    for stands in (at(1, soon=(hops,)), at(1, frozen=True), at(1, soon=(replace(hops, left=250.0),))):
        context.method_values[GROW] = stands
        function.run()
        assert said(context) == []
    context.method_values[GROW] = at(1, soon=(replace(hops, round=2),))
    function.run()
    assert [which for which, _ in said(context)] == ["soon"]
    # From its beginning again it's all to come once more
    function.previous_step()
    assert [which for which, _ in said(context)] == ["begins", "soon"]


def test_its_told_again_until_its_done(now):
    lid = ToDo("l", "Lid off", due=True, again=120.0)
    function, context = made(at(1, to_do=(lid, GRAIN)))
    function.run()
    assert [which for which, _ in said(context)] == ["begins", "to_do", "to_do"]
    assert context.again == 120.0
    now.is_ += 60
    function.run()
    assert said(context) == [] and context.again == 60.0
    now.is_ += 60
    function.run()
    # The other one isn't told of again
    assert said(context) == [("to_do", "Still to do in step 1, Germinate: Lid off")]
    # Also once its step is over, and not while the program stands
    now.is_ += 120
    context.program_missed = [Missed("l", "Lid off", 1, "Germinate", again=120.0)]
    context.method_values[GROW] = at(1, cut=True, stopped=True)
    function.run()
    assert [which for which, _ in said(context)] == ["stands"]
    context.method_values[GROW] = at(1)
    function.run()
    assert [message for _, message in said(context)] == [
        "Step 1, Germinate, goes on",
        "Still to do in step 1, Germinate: Lid off",
    ]
    context.program_missed = []
    function.run()
    assert said(context) == [("all_done", "Nothing is left to do")]
    function.run()
    assert said(context) == []


def test_its_not_told_again_for_ever_nor_once_its_finished(now):
    lid = ToDo("l", "Lid off", due=True, again=60.0)
    function, context = made(at(1, to_do=(lid,)))
    for _ in range(100):
        function.run()
        now.is_ += 60
    assert sum(which == "to_do" for which, _ in said(context)) == 1 + 30
    context.program_missed = [Missed("l", "Lid off", 1, again=60.0)]
    context.method_values[GROW] = at(1, finished=True)
    function.run()
    assert [which for which, _ in said(context)][-1] == "all_done"
    now.is_ += 60
    function.run()
    assert said(context) == []


def test_a_clock_thats_set_back_holds_no_reminder_up(now):
    lid = ToDo("l", "Lid off", due=True, again=60.0)
    function, context = made(at(1, to_do=(lid,)))
    function.run()
    said(context)
    now.is_ -= 86400
    function.run()
    now.is_ += 61
    function.run()
    assert [which for which, _ in said(context)] == ["to_do"]


# A program with other values beside its own

FULL = {"measurement": "7c0f4f0e-52a1-4a53-9a87-1a4c2f1f0a21"}
MEASURED = {"measurement": PROBE, "others": [{"value": "full", "measurement": FULL}]}


def fills(**more):
    return waits(by="full", by_name="Kettle full", to=True, **more)


def test_it_gives_the_program_all_its_measurements_and_says_what_it_waits_for():
    function, context = made(fills(), **MEASURED)
    function.run()
    assert context.program_given == {"": PROBE["measurement"], "full": FULL["measurement"]}
    assert context.shown.endswith('Germinate, until "Kettle full" is on') and context.problems[-1] == ""
    ran(context)
    assert goes(function, context, fills(reached=True, counting=True)) == [("reached", 1)]
    # Beyond a value, with its unit
    context.program_goal = 72.0
    hot = waits(2, by="full", by_name="Hot water", to=72.0, side=Side.ABOVE, reached=True, late=True)
    context.method_values[GROW], context.program_passed = hot, []
    context.run_state["at"] = ["b", 1]
    function.run()
    assert [one["message"] for one in context.actions_run] == [
        'Step 2, Vegetative: "Hot water" is at 72 or more',
        'Step 2, Vegetative: "Hot water" isn\'t at 72 or more yet',
    ]


def test_a_value_that_nothing_measures():
    function, context = made(fills(), measurement=PROBE)
    function.run()
    assert context.problems[-1] == 'The step waits for "Kettle full", and no measurement is chosen for that'
    # Somebody says when it's full
    goes(function, context, fills(to_do=(ToDo("t", "It's full", due=True, ends=True),)))
    assert context.problems[-1] == ""


def test_stopped_by_a_user(grow):
    function, context = grow
    function.run()
    ran(context)
    stopped = MethodAnswer(Is.NOTHING, stands=replace(at(1).stands, cut=True, stopped=True))
    context.method_values[GROW] = stopped
    assert function.stop() == 'Day 1 of 91, Germinate, day 1 of 3, stands since it was stopped, waits for "Resume"'
    assert context.program_asked[-1][0] == "stop" and context.actions_ended
    assert context.actions_run[-1]["message"] == 'It was stopped. "Resume" goes on with step 1, Germinate'
    assert ran(context) == [("stands", 1)]
    # It goes on with the next one: that begins, and nothing went on
    assert goes(function, context, at(2), left(1)) == [("ends", 1), ("begins", 2)]


def test_a_value_is_set(grow):
    function, context = grow
    function.set_value("Pump", "on", seconds=5.0)
    assert context.program_asked[-1] == ("set_value", {"value": "Pump", "to": True, "seconds": 5.0})
    function.set_value(number=22.5)
    assert context.program_asked[-1] == ("set_value", {"value": "", "to": 22.5})
    function.set_value("Pump", "nothing")
    assert context.program_asked[-1] == ("set_value", {"value": "Pump"})
    function.set_value("Pump", "program")
    assert context.program_asked[-1] == ("set_value", {"value": "Pump", "back": True})
    with pytest.raises(ModuleError, match="Say which number"):
        function.set_value("Power")


def test_a_step_that_lasts_too_long():
    function, context = made(at(1))
    function.run()
    ran(context)
    # On to the next: what's told of it is that it was late, and then as for each that ends
    late = [replace(one, overdue=True) for one in left(1)]
    context.method_values[GROW], context.program_passed = at(2), late
    function.run()
    messages = [one["message"] for one in context.actions_run]
    assert messages[0] == "Step 1, Germinate, took too long, and the next one begins"
    assert ran(context) == [("late", 1), ("ends", 1), ("begins", 2)]
    # It stops, and that's told at once: it isn't the right time that it waits for
    stands = replace(at(2).stands, cut=True, too_long=True)
    context.method_values[GROW] = MethodAnswer(Is.NOTHING, stands=stands)
    function.run()
    [told] = context.actions_run
    assert told["message"] == 'Step 2, Vegetative, took longer than it can. "Resume" gives it that time once more'
    assert ran(context) == [("stands", 2)]
    assert context.actions_ended == 1
    assert goes(function, context, at(2)) == [("goes_on", 2)]
    assert goes(function, context, MethodAnswer(Is.NOTHING, stands=stands)) == [("stands", 2)]
