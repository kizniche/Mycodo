"""The Function that runs a program: which Actions it runs as steps pass, what it shows and what it records."""

from datetime import UTC, date, datetime, timedelta

import pytest

from mycodo.builtin.functions import run_program
from mycodo.methods import Answer as MethodAnswer
from mycodo.methods import Is, Passed, Stands
from mycodo.module import ModuleError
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
