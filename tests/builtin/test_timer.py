"""The timer: when it runs its Actions, also over a restart and with a clock that's wrong or set."""

from datetime import UTC, datetime, timedelta
from datetime import time as time_of_day
from types import SimpleNamespace

import pytest

from mycodo.builtin.functions import timer
from mycodo.module import ModuleError
from mycodo.module.testing import FakeContext, create
from mycodo.registry import InvalidOptions
from mycodo.registry.options import missing_required

NOON = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


class Played:
    """The two clocks the timer reads: the one that only counts, and the system's, which can be set."""

    def __init__(self, monkeypatch):
        self.counted, self.clock = 1000.0, NOON
        played = self

        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                # Local time is played as UTC, so a test means the same anywhere
                return played.clock if tz is not None else played.clock.replace(tzinfo=None)

        monkeypatch.setattr(timer, "datetime", Now)
        monkeypatch.setattr(timer, "time", SimpleNamespace(monotonic=lambda: played.counted))

    def later(self, seconds):
        self.counted += seconds
        self.clock += timedelta(seconds=seconds)

    def set(self, seconds):
        self.clock += timedelta(seconds=seconds)


@pytest.fixture
def played(monkeypatch):
    return Played(monkeypatch)


def made(context=None, **options):
    """A timer and its context, set up."""
    context = context or FakeContext()
    function = create(timer.Timer, {"every": 600} | options, context)
    function.setup()
    return function, context


def again(context):
    """A timer started again: what it kept of its run is there."""
    after = FakeContext()
    after.run_state = dict(context.run_state)
    return after


def test_it_runs_its_actions_every_so_often_first_after_one_interval(played):
    function, context = made()
    function.run()
    assert context.lists_run == [] and context.again == 600
    assert context.shown == "Next at 12:10:00"
    played.later(600)
    function.run()
    assert context.lists_run == [""] and context.again == 600
    assert context.shown == "Ran its Actions at 12:10:00. Next at 12:20:00"
    # Run for something else before its time: nothing, and it's asked for what's left
    played.later(200)
    function.run()
    assert context.lists_run == [""] and context.again == 400
    played.later(400)
    function.run()
    assert context.lists_run == ["", ""]


def test_it_can_run_as_soon_as_its_activated(played):
    function, context = made(first="now")
    function.run()
    assert context.lists_run == [""] and context.again == 600


def test_its_first_run_can_be_after_another_time(played):
    # Half an interval behind another one, and longer than one
    for first_after in (300, 5000):
        function, context = made(first="other", first_after=first_after)
        function.run()
        assert context.lists_run == [] and context.again == first_after
        # Also over a restart before it
        played.later(100)
        function, context = made(again(context), first="other", first_after=first_after)
        function.run()
        assert context.lists_run == [] and context.again == first_after - 100
        played.later(first_after - 100)
        function.run()
        assert context.lists_run == [""] and context.again == 600
        # And after it, it's the interval that counts
        played.later(200)
        function, context = made(again(context), first="other", first_after=first_after)
        function.run()
        assert context.lists_run == [] and context.again == 400
        context.run_state["next_at"] = "nothing"
        function, context = made(again(context), first="other", first_after=first_after)
        function.run()
        assert context.again == 600


def test_a_run_thats_late_doesnt_move_the_ones_after_it_and_missed_ones_are_left_out(played):
    function, context = made()
    function.run()
    played.later(610)
    function.run()
    assert context.lists_run == [""] and context.again == 590
    # The computer slept over three of them: one run, and the next where it would have been
    played.later(590 + 1900)
    function.run()
    assert context.lists_run == ["", ""] and context.again == pytest.approx(500)


def test_setting_the_clock_neither_holds_it_up_nor_hurries_it(played):
    function, context = made()
    function.run()
    played.later(100)
    played.set(-86400)
    function.run()
    assert context.lists_run == [] and context.again == 500
    played.set(7 * 86400)
    function.run()
    assert context.lists_run == [] and context.again == 500
    # What's kept for a restart is by the clock as it is now
    assert context.run_state["next_at"] == (played.clock + timedelta(seconds=500)).isoformat(timespec="seconds")
    assert context.shown == "Next at 12:10:00"


def test_a_timer_of_days_goes_on_counting_over_a_restart(played):
    function, context = made(every=3 * 86400)
    function.run()
    assert context.run_state == {"next_at": "2026-12-30T12:00:00+00:00", "clock_right": True}
    assert context.shown == "Next on 2026-12-30 12:00"
    played.later(86400)
    function, context = made(again(context), every=3 * 86400)
    function.run()
    assert context.lists_run == [] and context.again == 2 * 86400


def test_one_that_came_due_while_mycodo_was_off_is_made_up_for_once(played):
    function, context = made()
    function.run()
    played.later(2000)
    function, context = made(again(context))
    function.run()
    assert context.lists_run == [""] and context.again == 600


def test_or_its_left_out_and_the_next_is_where_it_would_have_been(played):
    function, context = made(missed="skip")
    function.run()
    played.later(2000)
    function, context = made(again(context), missed="skip")
    function.run()
    # Due at 600, 1200, 1800 and 2400 since it began
    assert context.lists_run == [] and context.again == pytest.approx(400)


def test_it_never_waits_longer_than_one_interval(played):
    function, context = made()
    function.run()
    # The clock was a month ahead when the time was kept
    played.set(-30 * 86400)
    function, context = made(again(context))
    function.run()
    assert context.lists_run == [] and context.again == 600


def test_with_a_clock_that_isnt_right_after_a_restart_its_a_new_interval(played):
    function, context = made(first="now")
    function.run()
    played.later(100)
    after = again(context)
    after.clock_right = False
    played.set(-900_000_000)
    function, context = made(after, first="now")
    function.run()
    # Not "as soon as it's activated" either: it was running before
    assert context.lists_run == [] and context.again == 600
    # What was kept with the right clock stays
    assert context.run_state == {"next_at": "2026-12-27T12:10:00+00:00", "clock_right": True}
    # The clock is set right: what was kept counts again
    played.later(50)
    played.set(900_000_000)
    context.clock_right = True
    function.run()
    assert context.lists_run == [] and context.again == 450


def test_once_it_ran_with_a_wrong_clock_it_counts_from_that_run(played):
    function, context = made()
    function.run()
    played.later(100)
    after = again(context)
    after.clock_right = False
    function, context = made(after)
    function.run()
    played.later(600)
    function.run()
    assert context.lists_run == [""] and context.run_state["clock_right"] is False
    # The clock is right now: nothing to make up for
    played.later(100)
    context.clock_right = True
    function.run()
    assert context.lists_run == [""] and context.again == 500
    assert context.run_state["clock_right"] is True


def test_what_was_kept_with_a_wrong_clock_doesnt_count(played):
    context = FakeContext()
    context.run_state = {"next_at": "2026-12-27T11:00:00+00:00", "clock_right": False}
    function, context = made(context)
    function.run()
    assert context.lists_run == [] and context.again == 600
    context = FakeContext()
    context.run_state = {"next_at": "not a time", "clock_right": True}
    function, context = made(context)
    function.run()
    assert context.lists_run == [] and context.again == 600


def test_between_two_times_of_day_only(played):
    options = {"between": True, "from_time": "08:00", "to_time": "12:15", "every": 600}
    function, context = made(**options)
    function.run()
    played.later(600)
    function.run()
    assert context.lists_run == [""]
    played.later(600)
    function.run()
    assert context.lists_run == [""] and context.again == 600
    assert context.shown == "Not between 08:00 and 12:15 at 12:20. Next at 12:30:00"


def test_a_time_before_the_first_is_on_the_next_day():
    late, early = time_of_day(22, 0), time_of_day(6, 0)
    assert timer.within(time_of_day(23, 30), late, early) and timer.within(time_of_day(5, 59), late, early)
    assert not timer.within(time_of_day(6, 0), late, early) and not timer.within(time_of_day(12, 0), late, early)
    assert timer.within(time_of_day(8, 0), time_of_day(8, 0), time_of_day(9, 0))
    assert not timer.within(time_of_day(9, 0), time_of_day(8, 0), time_of_day(9, 0))


def test_actions_that_still_run_are_said(played):
    function, context = made(first="now")
    context.actions_start = False
    function.run()
    assert context.shown == "Its Actions still ran at 12:00:00: left out. Next at 12:10:00"


def test_its_options():
    with pytest.raises(InvalidOptions):
        made(every=0.5)
    assert missing_required(timer.MODULE["options"], {"every": 600, "between": True}) == ["from_time", "to_time"]
    assert missing_required(timer.MODULE["options"], {"every": 600}) == []
    # Waiting for the clock is for a timer that goes by the time of day
    assert timer.MODULE["clock"] == "wait_for_clock"
    assert timer.MODULE["options"][-1]["show_if"] == {"option": "between", "equals": True}
    # Between a time and the same time is never: refused when it's saved
    function, _ = made(between=True, from_time="08:00", to_time="08:00")
    with pytest.raises(ModuleError, match="From and To are the same time"):
        timer.Timer.validate(function.options)
    function, _ = made(between=False, from_time="08:00", to_time="08:00")
    timer.Timer.validate(function.options)
    timer.Timer.validate(made(between=True, from_time="22:00", to_time="06:00")[0].options)
    timer.Timer.validate(made()[0].options)
