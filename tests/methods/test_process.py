"""A program's steps that count by what's measured: ``told()``, a power cut, and more time."""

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
    End,
    Ends,
    Is,
    Laid,
    Measured,
    MethodError,
    Program,
    Record,
    Repeat,
    Soak,
    Step,
)

UTC = datetime.UTC
BEGAN = datetime.datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
MINUTE, HOUR = 60.0, 3600.0


def near(id, value, minutes=60.0, **more):
    return Step(id, id.title(), minutes * MINUTE, value=value, counts=Counts.NEAR, **more)


def program(*steps, **more):
    given = {"id": "p", "kind": "temperature", "near": 1.0, "end": End.FINISHED} | more
    return Program(steps=steps, **given)


MASH = program(near("mash", 66.0), near("out", 76.0, 10), Step("boil", "Boil", 60 * MINUTE, value=100.0))


class Run:
    """Tells a program what's measured, as whoever runs it does, and keeps its place as plain data in between."""

    def __init__(self, program, record=None, every=10.0):
        self.program, self.every = program, every
        self.record = record or calc.begin(BEGAN)
        self.at, self.passed, self.last = BEGAN, [], None

    def told(self, value, seconds=None, **more):
        """Once more, so many seconds later."""
        self.at += datetime.timedelta(seconds=self.every if seconds is None else seconds)
        passed = None if self.last is None else (self.at - self.last).total_seconds()
        self.last = self.at
        measured = None if value is None else Measured(value, self.at.timestamp())
        place = calc.told(self.program, self.record, self.at, measured, more.get("passed", passed))
        return self.now(place)

    def now(self, place):
        self.record = Record.from_plain(json.loads(json.dumps(place.record.plain())))
        self.passed += place.passed
        return place

    def for_(self, seconds, value):
        """At one value for so long. Returns where it is then."""
        place = None
        for _ in range(round(seconds / self.every)):
            place = self.told(value)
        return place

    def do(self, change, *given):
        return self.now(change(self.program, self.record, *given, self.at))

    def value(self):
        place = calc.place(self.program, self.record, self.at)
        return calc.value(self.program, self.at, place=place)


def test_the_time_begins_when_its_value_is_reached():
    run = Run(MASH)
    for minute in range(25):
        place = run.for_(60, 20 + minute * 1.7)
        assert (place.index, place.step_time, place.reached, place.counting) == (0, 0.0, False, False)
        assert place.left == 60 * MINUTE and place.ends is None
    place = run.told(65.0)
    assert place.reached and place.counting and place.step_time == 0
    # From when it was told on: 60 minutes of mash, not 35
    assert run.for_(59 * 60, 66.2).step_time == 59 * MINUTE
    assert run.for_(50, 66.0).index == 0
    place = run.told(66.0)
    assert (place.index, place.reached, place.step_time) == (1, False, 0.0)
    assert [(one.step, one.reached) for one in run.passed] == [("mash", True)]
    # The next is to be reached too. The one after it goes by the clock.
    assert run.for_(600, 70.0).index == 1
    run.told(75.5)
    place = run.for_(600, 76.0)
    # That begins now, and not when the step before it did
    assert (place.index, place.step_time, place.what) == (2, 0.0, Is.VALUE)
    assert run.passed[-1].left == run.at == run.record.entered
    assert calc.place(MASH, run.record, run.at + datetime.timedelta(minutes=59)).what is Is.VALUE
    assert calc.place(MASH, run.record, run.at + datetime.timedelta(minutes=60)).what is Is.FINISHED


def test_asking_where_it_stands_moves_nothing():
    run = Run(MASH)
    run.told(66.0)
    run.for_(600, 66.0)
    for hours in (0, 1, 100):
        place = calc.place(MASH, run.record, run.at + datetime.timedelta(hours=hours))
        assert (place.index, place.step_time, place.record) == (0, 600.0, run.record)


@pytest.mark.parametrize(("away", "had"), [(Away.WAIT, 10), (Away.GO_ON, 40), (Away.OVER, 0)])
def test_when_it_leaves_its_value_again(away, had):
    run = Run(dataclasses.replace(MASH, away=away))
    run.told(66.0)
    run.for_(600, 66.0)
    place = run.for_(1800, 60.0)
    assert abs(place.step_time - had * MINUTE) <= 10
    assert place.counting is (away is Away.GO_ON) and place.away is (away is not Away.OVER)
    # Back: from there on it counts again
    run.told(66.0)
    assert run.for_(300, 66.0).step_time == pytest.approx(place.step_time + 300, abs=10)


def test_one_that_starts_over_doesnt_for_one_wrong_reading():
    run = Run(dataclasses.replace(MASH, away=Away.OVER))
    run.told(66.0)
    run.for_(3300, 66.0)
    run.told(85.0)
    run.for_(50, 60.0)
    assert run.told(66.0).step_time == 3300
    # After a minute of it
    run.for_(80, 60.0)
    place = calc.place(run.program, run.record, run.at)
    assert (place.step_time, place.reached) == (0.0, False)


@pytest.mark.parametrize("away", list(Away))
def test_without_a_measurement_it_waits_whatever_is_set(away):
    run = Run(dataclasses.replace(MASH, away=away))
    run.told(66.0)
    run.for_(600, 66.0)
    place = run.for_(1800, None)
    assert (place.step_time, place.counting, place.reached, place.away) == (600.0, False, True, False)
    # Nothing of the time in between is counted as it comes back
    assert run.told(66.0).step_time == 600
    assert run.told(66.0).step_time == 610


def test_reached_when_it_went_through_the_value_between_two_readings():
    run = Run(program(near("dry", 20.0, 0), near("hold", 50.0)))
    assert run.told(30.0).index == 0
    assert run.told(12.0).index == 1
    # What was seen in the step before says nothing of this one
    assert run.told(60.0).reached is False
    assert run.told(40.0).reached is True


def test_until_its_reached_and_then_for_you():
    run = Run(program(near("heat", 72.0, 0, ends=Ends.USER), near("mash", 66.0)))
    assert run.for_(600, 40.0).waiting is False
    place = run.told(71.4)
    assert place.waiting and place.reached and place.at_end
    assert run.for_(600, 30.0).waiting
    assert run.do(calc.next_step).index == 1


def test_only_one_step_is_entered_at_a_telling():
    run = Run(program(*(near(f"s{number}", 66.0, 0) for number in range(3)), repeat=Repeat.FOREVER))
    assert [run.told(66.0).index for _ in range(5)] == [1, 2, 0, 1, 2]
    assert run.record.round == 1


def test_late():
    run = Run(program(near("mash", 66.0, within=20 * MINUTE)))
    run.told(20.0)
    assert run.for_(1190, 40.0).late is False
    # Not while there's no measurement, nor while it's frozen
    run.for_(600, None)
    run.do(calc.freeze)
    assert run.for_(600, 40.0).late is False
    run.do(calc.resume)
    assert run.for_(20, 40.0).late is True
    # It goes on waiting, and is late still once it's there: the step is entered once
    assert run.told(66.0).reached is True


# Lines


FIRING = program(near("rise", 20.0, 348, does=Does.LINE), near("hold", 600.0, 120), near=10.0)


def test_a_line_waits_for_a_slow_kiln():
    run = Run(FIRING, every=60)
    run.told(20.0)
    # As fast as the line, 100 degrees an hour: it keeps up
    for minute in range(60):
        run.told(20 + (minute + 1) * 100 / 60)
    assert run.value().value == pytest.approx(120, abs=2)
    # It can't do more than half of that: the line is never further ahead than what's close enough
    now = 20 + 100.0
    for _ in range(240):
        now += 50 / 60
        run.told(now)
        assert run.value().value <= now + 10 + 1e-6
    assert run.value().value == pytest.approx(now + 10, abs=1e-6)
    place = run.told(now)
    # It stands, and says so: nobody has to ask for it along the way
    assert not place.counting and not run.value().moving
    held = run.value().value
    assert run.for_(3600, now - 200).step_time == place.step_time and run.value().value == held


def test_a_line_doesnt_wait_for_what_is_ahead():
    run = Run(FIRING, every=60)
    run.told(20.0)
    assert run.for_(3600, 25.0 + 100).step_time == pytest.approx(3600, abs=70)
    falling = Run(program(near("cool", 600.0, 60, does=Does.LINE), near("cold", 20.0, 0), near=10.0), every=60)
    falling.told(600.0)
    # Below a falling line is ahead of it, and above is behind
    assert falling.for_(1200, 100.0).step_time == pytest.approx(1200, abs=70)
    before = calc.place(falling.program, falling.record, falling.at).step_time
    falling.told(500.0)
    assert falling.for_(1200, 500.0).step_time == before


def test_a_line_begins_where_the_measurement_is():
    run = Run(FIRING, every=60)
    assert run.told(80.0).step_time == 0
    # Not on the word of one reading: two that agree
    place = run.told(81.0)
    assert place.step_time == pytest.approx(61 / 580 * 348 * MINUTE)
    assert run.value().value == pytest.approx(81.0)
    # One that jumps about is waited for
    jumps = Run(program(near("rise", 20.0, 60, does=Does.LINE), near("hold", 80.0)))
    for value in (85.0, 30.0, 85.0, 40.0):
        assert jumps.told(value).step_time == 0 and jumps.record.step == "rise"
    # The same reading twice is one reading
    again = Run(FIRING)
    seen = Measured(300.0, 1.0)
    for _ in range(3):
        again.at += datetime.timedelta(seconds=10)
        place = again.now(calc.told(FIRING, again.record, again.at, seen, 10.0))
        assert place.step_time == 0


def test_a_line_that_the_measurement_is_past_is_over():
    run = Run(FIRING)
    run.told(620.0)
    place = run.told(621.0)
    assert place.index == 1 and [one.step for one in run.passed] == ["rise"]
    # A line has no value to be reached
    assert not run.passed[0].reached


def test_a_line_below_its_beginning_waits_there():
    run = Run(program(near("rise", 66.0, 10, does=Does.LINE), near("top", 76.0)))
    assert run.for_(600, 40.0).step_time == 0
    assert run.value().value == 66.0 and not run.value().moving
    run.told(65.5)
    assert run.told(66.0).step_time == 10.0


def test_a_line_is_late_when_its_behind_for_too_long_in_all():
    steps = (dataclasses.replace(FIRING.steps[0], within=30 * MINUTE), FIRING.steps[1])
    run = Run(dataclasses.replace(FIRING, steps=steps), every=60)
    run.told(20.0)
    for minute in range(120):
        assert not run.told(20 + (minute + 1) * 100 / 60).late
    assert run.for_(20 * 60, 220).late is False
    assert run.for_(20 * 60, 220).late is True


def test_a_line_is_late_too_before_its_known_where_it_begins():
    """A kiln that cools by more than close enough between two readings: no two of them agree on where that is."""
    steps = (near("rise", 20.0, 60, does=Does.LINE, within=10 * MINUTE), near("top", 620.0))
    run = Run(program(*steps))
    for reading in range(60):
        assert not run.told(600.0 - 5 * reading).late
    assert run.told(300.0).late and run.record.counted == 0


def test_a_line_between_two_equal_values_stays():
    run = Run(program(near("a", 66.0, 10, does=Does.LINE), near("b", 66.0, 0)))
    assert run.told(66.0).reached is True


# Changed while it runs


def test_another_value_has_to_be_reached_first():
    run = Run(dataclasses.replace(MASH, away=Away.GO_ON))
    run.told(66.0)
    run.for_(600, 66.0)
    run.program = dataclasses.replace(run.program, steps=(near("mash", 72.0), *MASH.steps[1:]))
    place = run.for_(600, 66.0)
    # The time it has had stays, and none counts on the way there
    assert (place.reached, place.step_time) == (False, 600.0)
    run.told(72.0)
    assert run.told(72.0).step_time == 610


def test_another_program_begins_unreached_at_the_same_time_of_its_step():
    run = Run(MASH)
    run.told(66.0)
    run.for_(600, 66.0)
    run.do(lambda program, record, at: calc.more_time(program, record, 300.0, at))
    other = program(near("rest", 66.0, 90), id="q")
    record = calc.carried(MASH, run.record, other, run.at)
    place = calc.place(other, record, run.at)
    assert (place.step_time, place.reached, place.left) == (600.0, False, 80 * MINUTE)


def test_a_line_whose_values_changed_is_placed_anew():
    run = Run(FIRING, every=60)
    run.told(20.0)
    for minute in range(174):
        run.told(20 + (minute + 1) * 100 / 60)
    assert run.value().value == pytest.approx(310, abs=2)
    run.program = dataclasses.replace(FIRING, steps=(FIRING.steps[0], near("hold", 800.0, 120)))
    run.told(310.0)
    run.told(310.0)
    # Not at 410 at once
    assert run.value().value == pytest.approx(310, abs=5)


# Standing, moving and more time


def test_a_freeze_and_a_resume():
    run = Run(MASH)
    run.told(66.0)
    run.for_(600, 66.0)
    place = run.do(calc.freeze)
    assert (place.frozen, place.counting) == (True, False)
    assert run.for_(3600, 66.0).step_time == 600
    place = run.do(calc.resume)
    assert (place.frozen, place.reached, place.step_time) == (False, True, 600.0)
    # What was before the freeze doesn't count as it's told first
    assert run.told(66.0).step_time == 600
    assert run.told(66.0).step_time == 610


def test_a_line_goes_on_from_the_measurement_after_a_freeze():
    run = Run(FIRING, every=60)
    run.told(20.0)
    for minute in range(174):
        run.told(20 + (minute + 1) * 100 / 60)
    run.do(calc.freeze)
    run.for_(3600, 200.0)
    run.do(calc.resume)
    run.told(180.0)
    run.told(179.0)
    assert run.value().value == pytest.approx(179.0)
    # Not forward: what's ahead is waited out by the line itself
    run.do(calc.freeze)
    run.do(calc.resume)
    run.told(400.0)
    run.told(400.0)
    assert run.value().value == pytest.approx(179.0, abs=3)


def test_moved_into_a_line_by_a_user_it_stays_there():
    run = Run(FIRING, every=60)
    run.told(20.0)
    place, said = calc.shifted(FIRING, run.record, run.at, seconds=2 * HOUR)
    run.now(place)
    assert not said and run.value().value == pytest.approx(220.0)
    assert run.for_(600, 30.0).step_time == 2 * HOUR
    assert run.value().value == pytest.approx(220.0)


def test_moved_within_a_soak_its_reached_still():
    run = Run(MASH)
    run.told(66.0)
    run.for_(600, 66.0)
    place = run.now(calc.shifted(MASH, run.record, run.at, seconds=600.0)[0])
    assert (place.step_time, place.reached) == (1200.0, True)
    # Into the next: that's to be reached
    place = run.now(calc.shifted(MASH, run.record, run.at, seconds=2700.0)[0])
    assert (place.index, place.step_time, place.reached) == (1, 300.0, False)


def test_more_time():
    run = Run(MASH)
    run.told(66.0)
    run.for_(3000, 66.0)
    more = lambda program, record, at: calc.more_time(program, record, 600.0, at)  # noqa: E731
    assert run.do(more).left == 20 * MINUTE
    # In the time that was added it's at the step's end as the program has it, and still in the step
    place = run.for_(900, 66.0)
    assert (place.index, place.step_time, place.time, place.at_end) == (0, 3900.0, HOUR, True)
    other = program(Step("a", "A", HOUR, value=1.0), Step("b", "B", HOUR, value=2.0), id="other")
    assert calc.value(other, run.at, by=place).value == 1.0
    assert run.for_(300, 66.0).index == 1
    # The program is as it was: the next time around there's nothing added
    assert calc.place(MASH, run.do(calc.previous_step).record, run.at).left == HOUR


def test_less_time_down_to_what_it_has_had():
    run = Run(MASH)
    run.told(66.0)
    run.for_(3000, 66.0)
    less = lambda program, record, at: calc.more_time(program, record, -HOUR, at)  # noqa: E731
    # It has had its time then: over at once
    assert run.do(less).index == 1
    # One that isn't reached yet doesn't end by that
    run = Run(MASH)
    run.told(20.0)
    assert (run.do(less).index, run.told(30.0).index, run.told(66.0).index) == (0, 0, 1)


def test_more_time_for_one_that_waits_at_its_end():
    run = Run(program(Step("boil", "Boil", HOUR, value=100.0, ends=Ends.USER), near("cool", 20.0)))
    run.at += datetime.timedelta(hours=2)
    assert run.now(calc.place(run.program, run.record, run.at)).waiting
    more = lambda program, record, at: calc.more_time(program, record, 300.0, at)  # noqa: E731
    place = run.do(more)
    assert (place.waiting, place.left) == (False, 300.0)
    assert place.ends == run.at + datetime.timedelta(seconds=300)
    run.at += datetime.timedelta(seconds=300)
    assert run.now(calc.place(run.program, run.record, run.at)).waiting
    with pytest.raises(MethodError, match="none to take away"):
        calc.more_time(run.program, run.record, -60.0, run.at)


def test_more_time_for_a_step_by_the_clock_and_in_a_program_that_runs_for_so_long():
    boil = Step("boil", "Boil", HOUR, value=100.0)
    for whole in (program(boil), program(boil, repeat=Repeat.FOR, lasts=HOUR)):
        run = Run(whole)
        run.at += datetime.timedelta(minutes=50)
        place = run.do(lambda program, record, at: calc.more_time(program, record, 600.0, at))
        assert place.ends == BEGAN + datetime.timedelta(minutes=70)
        assert calc.place(whole, run.record, BEGAN + datetime.timedelta(minutes=69)).what is Is.VALUE
        assert calc.place(whole, run.record, BEGAN + datetime.timedelta(minutes=70)).what is Is.FINISHED


@pytest.mark.parametrize("by", ["less time", "next step"])
def test_a_program_that_runs_for_so_long_begins_no_step_it_has_no_time_for(by):
    a, b = (Step(name, name, HOUR, value=20.0) for name in "ab")
    run = Run(program(a, b, repeat=Repeat.FOR, lasts=90 * MINUTE))
    run.at += datetime.timedelta(minutes=74)
    if by == "next step":
        place = run.do(calc.next_step)
    else:
        run.do(lambda program, record, at: calc.more_time(program, record, -40 * MINUTE, at))
        run.at += datetime.timedelta(minutes=6)
        place = run.now(calc.place(run.program, run.record, run.at))
    assert (place.what, place.index, place.record.round) == (Is.FINISHED, 1, 0)
    assert (place.record.finished, place.time) == (run.at, 90 * MINUTE)
    assert [one.step for one in run.passed] == ["a", "b"]
    assert calc.over_in(run.program, run.record).step == "b"


@pytest.mark.parametrize(
    ("step", "why"),
    [
        (Step("a", "A", 3, Counted.DAYS, value=20.0), "counted in days"),
        (Step("a", "A", HOUR, does=Does.LINE, value=20.0), "in a line"),
    ],
)
def test_no_more_time_for(step, why):
    with pytest.raises(MethodError, match=why):
        calc.more_time(program(step, Step("b", "B", HOUR, value=30.0)), calc.begin(BEGAN), 60.0, BEGAN)


# After Mycodo was off


def test_after_a_cut_it_stands_and_gives_nothing():
    run = Run(MASH)
    run.told(66.0)
    run.for_(600, 66.0)
    since, run.at = run.at, run.at + datetime.timedelta(hours=3)
    place = run.now(calc.cut(MASH, run.record, since, 3 * HOUR))
    assert (place.cut, place.off, place.step_time, place.counting) == (True, 3 * HOUR, 600.0, False)
    answer = run.value()
    assert (answer.what, answer.value, answer.stands.cut, answer.stands.off) == (Is.NOTHING, None, True, 3 * HOUR)
    assert calc.value(MASH, run.at, by=place).what is Is.NOTHING
    assert run.for_(600, 66.0).step_time == 600
    place = run.do(calc.resume)
    assert (place.cut, place.step_time, place.reached) == (False, 600.0, True)
    assert run.value().value == 66.0


def test_a_step_by_the_clock_stands_too_and_goes_on_from_there():
    run = Run(MASH, Record(began=BEGAN, step="boil", number=2, entered=BEGAN, counting_since=BEGAN))
    since, run.at = BEGAN + datetime.timedelta(minutes=20), BEGAN + datetime.timedelta(hours=5)
    place = run.now(calc.cut(MASH, run.record, since, 4 * HOUR))
    assert calc.place(MASH, run.record, run.at).step_time == 20 * MINUTE
    assert place.left == 40 * MINUTE
    # A clock that's behind since the start of the computer: it stands, and isn't one that hasn't begun
    assert calc.place(MASH, run.record, BEGAN - datetime.timedelta(days=300)).cut
    place = run.do(calc.resume)
    assert place.ends == run.at + datetime.timedelta(minutes=40)


@pytest.mark.parametrize("change", [calc.freeze, None])
def test_a_cut_of_one_that_stood_already(change):
    whole = program(Step("boil", "Boil", HOUR, value=100.0, ends=Ends.USER), near("cool", 20.0))
    run = Run(whole)
    run.at += datetime.timedelta(minutes=30 if change else 90)
    place = run.do(change) if change else run.now(calc.place(whole, run.record, run.at))
    had = place.step_time
    since, run.at = run.at, run.at + datetime.timedelta(days=1)
    run.now(calc.cut(whole, run.record, since, 24 * HOUR))
    assert run.value().what is Is.NOTHING
    assert run.do(calc.freeze).cut
    place = run.do(calc.resume)
    assert (place.cut, place.frozen, place.waiting, place.step_time) == (False, False, change is None, had)
    assert run.value().value == 100.0


@pytest.mark.parametrize("change", [calc.next_step, calc.previous_step])
def test_a_command_that_puts_it_elsewhere_ends_that_it_stands(change):
    run = Run(MASH)
    run.told(66.0)
    run.now(calc.cut(MASH, run.record, run.at, None))
    assert not run.do(change).cut
    assert run.value().what is Is.VALUE


def test_a_short_one_goes_on_as_if_it_hadnt_been():
    run = Run(MASH, Record(began=BEGAN, step="boil", number=2, entered=BEGAN, counting_since=BEGAN))
    since = BEGAN + datetime.timedelta(minutes=20)
    # It wasn't known at first how long it was
    asks = calc.cut(MASH, run.record, since, None, asks=True).record
    assert Soak.of_more(asks.more).asks
    for record in (run.record, asks):
        place = calc.place(MASH, calc.go_on(record), BEGAN + datetime.timedelta(minutes=30))
        assert (place.cut, place.step_time) == (False, 30 * MINUTE)


def test_a_line_goes_back_to_the_measurement_after_a_cut():
    run = Run(FIRING, every=60)
    run.told(20.0)
    for minute in range(120):
        run.told(20 + (minute + 1) * 100 / 60)
    run.record, run.last = calc.go_on(run.record), None
    run.told(150.0)
    run.told(149.0)
    assert run.value().value == pytest.approx(149.0)


# Programs that end otherwise


def test_until_a_date_also_in_a_step_that_waits():
    until = BEGAN + datetime.timedelta(hours=2)
    run = Run(dataclasses.replace(MASH, repeat=Repeat.UNTIL, until=until))
    run.for_(600, 30.0)
    place = calc.place(run.program, run.record, run.at)
    assert place.ends == until and place.what is Is.VALUE
    assert calc.place(run.program, run.record, until).what is Is.FINISHED


def test_for_so_long_of_its_own_time():
    run = Run(program(near("a", 66.0, 60), near("b", 76.0, 60), repeat=Repeat.FOR, lasts=90 * MINUTE))
    run.told(66.0)
    run.for_(HOUR, 66.0)
    run.told(76.0)
    place = run.for_(29 * MINUTE, 76.0)
    assert (place.index, place.what, place.left) == (1, Is.VALUE, MINUTE)
    place = run.for_(MINUTE, 76.0)
    assert (place.what, place.step_time) == (Is.FINISHED, 30 * MINUTE)


def test_whoever_reads_by_it_is_at_its_very_step():
    """A step of no time that waits to be reached has no time of its own in the program's: by that nobody finds it."""
    whole = program(near("mash", 66.0), near("heat", 100.0, 0), Step("boil", "Boil", HOUR, value=101.0))
    run = Run(whole)
    run.told(66.0)
    place = run.for_(HOUR, 66.0)
    assert place.index == 1 and run.value().value == 100.0


WAITS = {"for you": {"ends": Ends.USER}, "to be reached": {"counts": Counts.NEAR}}


@pytest.mark.parametrize("waits", WAITS)
@pytest.mark.parametrize("repeat", [Repeat.ONCE, Repeat.FOREVER])
@pytest.mark.parametrize(("minutes", "which"), [((0, 60), 0), ((30, 0, 60), 1), ((30, 60, 0), 2), ((30, 60), 0)])
def test_another_program_with_the_same_steps_waits_with_it(minutes, which, repeat, waits):
    """A pump that's on from the second step on isn't on before the run is there."""
    steps = [Step(str(n), "", m * MINUTE, value=60.0 + n) for n, m in enumerate(minutes)]
    steps[which] = dataclasses.replace(steps[which], **WAITS[waits])
    run = Run(program(*steps, repeat=repeat), every=MINUTE)
    pump = Program(
        id="pump",
        on_off=True,
        steps=tuple(Step(str(n), "", m * MINUTE, value=n > which) for n, m in enumerate(minutes)),
    )
    # More time than any of the steps has, far from every value
    for _ in range(150):
        place = run.told(20.0)
        its = calc.value(pump, run.at, by=place)
        assert (its.stands.number, its.stands.finished) == (place.index + 1, False)
        assert its.value is False
    assert place.index == which
    if waits == "for you" and which + 1 < len(minutes):
        place = run.do(calc.next_step)
        assert calc.value(pump, run.at, by=place).value is True


def test_another_program_with_the_same_steps_in_other_rounds():
    """It's as often over as it goes around itself, whatever the run does."""
    steps = (near("a", 60.0, 0), Step("b", "", 30 * MINUTE, value=70.0))
    run = Run(program(*steps, repeat=Repeat.TIMES, times=3))
    held = {
        "once": program(*steps, id="once", end=End.FINISHED),
        "twice": program(*steps, id="twice", repeat=Repeat.TIMES, times=2),
        "for": program(*steps, id="for", repeat=Repeat.FOR, lasts=45 * MINUTE),
    }

    def stands():
        place = calc.place(run.program, run.record, run.at)
        found = {name: calc.value(one, run.at, by=place) for name, one in held.items()}
        return {name: "over" if one.what is Is.FINISHED else one.stands.number for name, one in found.items()}

    run.told(20.0)
    assert stands() == {"once": 1, "twice": 1, "for": 1}
    run.told(60.0)
    assert stands() == {"once": 2, "twice": 2, "for": 2}
    run.at += datetime.timedelta(minutes=31)
    run.told(20.0)
    assert run.record.round == 1 and stands() == {"once": "over", "twice": 1, "for": 1}
    run.told(60.0)
    run.at += datetime.timedelta(minutes=16)
    assert stands() == {"once": "over", "twice": 2, "for": "over"}
    run.at += datetime.timedelta(minutes=20)
    run.told(20.0)
    assert run.record.round == 2 and stands() == {"once": "over", "twice": "over", "for": "over"}


def test_a_program_with_other_steps_goes_by_the_time():
    run = Run(program(near("a", 60.0, 0), Step("b", "", HOUR, value=70.0)))
    other = Program(id="other", steps=tuple(Step(str(n), "", 20 * MINUTE, value=float(n)) for n in range(3)))
    assert calc.value(other, run.at, by=run.told(20.0)).value == 0.0
    run.told(60.0)
    run.at += datetime.timedelta(minutes=25)
    assert calc.value(other, run.at, by=calc.place(run.program, run.record, run.at)).value == 1.0


def test_its_asked_again_when_its_step_would_be_over():
    run = Run(MASH)
    assert run.value().next_change is None
    run.told(66.0)
    run.for_(1800, 66.0)
    assert run.value().next_change == run.at + datetime.timedelta(minutes=30)
    run.for_(1800 - 10, 66.0)
    # Not at once again and again when the telling comes a little later than that
    assert run.value().next_change == run.at + datetime.timedelta(seconds=10)
    late = calc.place(MASH, dataclasses.replace(run.record, counted=HOUR - 0.001), run.at)
    assert calc.value(MASH, run.at, place=late).next_change == run.at + datetime.timedelta(seconds=1)


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({"near": None}, "how far from its value"),
        ({"near": 0.0}, "more than 0"),
        ({"on_off": True, "kind": "", "steps": (near("a", True),)}, "on and off can't be measured"),
        ({"kind": ""}, "a kind of measurement"),
        ({"difference": True}, "a kind of measurement"),
        ({"steps": (Step("a", "A", 2, Counted.DAYS, value=20.0, counts=Counts.NEAR),)}, "minutes and hours"),
        ({"steps": (near("a", None),)}, "nothing from here"),
        ({"steps": (near("a", None, does=Does.FOLLOW, schedule="s"),)}, "follows a schedule"),
        ({"steps": (near("a", 20.0, near=-1.0),)}, "more than 0"),
        ({"laid": (Laid(calc.How.PLUS, "other"),)}, "laid over it"),
    ],
)
def test_what_cant_wait_for_a_measurement(changed, why):
    with pytest.raises(MethodError, match=why):
        calc.check(dataclasses.replace(MASH, **changed))


def test_its_own_close_enough():
    whole = program(near("a", 66.0, near=5.0), near=None)
    calc.check(whole)
    assert Run(whole).told(61.5).reached


@pytest.mark.parametrize(
    "more",
    [{"of": "x", "away": True, "seen": float("nan")}, {"of": [1, "x"], "added": "5", "line": 3}, {"cut": 1}, {}],
)
def test_what_isnt_as_it_should_be_in_whats_kept_has_its_default(more):
    soak = Soak.of_more(more)
    assert not soak.cut and soak.added == 0 and soak.seen is None and soak.line == ""
