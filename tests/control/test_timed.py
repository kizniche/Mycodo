"""A set time at a setpoint: when it counts, when it's over, and after Mycodo was off."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from mycodo.control import timed
from mycodo.control.timed import OVER, REACHED, STANDS, Now, Settings, Timed
from mycodo.methods import Away
from mycodo.module import ModuleError, Reading

HOUR = Settings(3600.0, 1.0)


class Clock:
    """The clock that never jumps, and the computer's uptime."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now, self.boot = 1000.0, "first"
        monkeypatch.setattr(timed.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(timed.uptime, "now", lambda: timed.uptime.Moment(self.boot, self.now))


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


def look(
    one: Timed, clock: Clock, value: float | None, after: float = 0.0, setpoint: float = 66.0, **given: Any
) -> Now:
    clock.now += after
    reading = None
    if value is not None:
        reading = Reading(value, datetime(2026, 12, 31, tzinfo=UTC) + timedelta(seconds=clock.now), 0.0)
    return one.look(given.get("settings", HOUR), setpoint, reading, given.get("clock_right", True))


def test_it_counts_from_when_its_there_and_is_over_then(clock: Clock) -> None:
    one = Timed({})
    assert look(one, clock, 20.0) == Now(3600.0)
    assert look(one, clock, 60.0, 1500) == Now(3600.0)
    assert look(one, clock, 65.5, 30) == Now(3600.0, counts=True, reached=True, news=(REACHED,))
    assert look(one, clock, 66.2, 600) == Now(3000.0, counts=True, reached=True)
    found = look(one, clock, 66.0, 3000)
    assert (found.over, found.left, found.news) == (True, 0.0, (OVER,))
    assert look(one, clock, 40.0, 3000).news == () and one.over


@pytest.mark.parametrize(("away", "left"), [(Away.WAIT, 3000.0), (Away.GO_ON, 2700.0), (Away.OVER, 3600.0)])
def test_what_it_does_when_the_measurement_leaves(clock: Clock, away: Away, left: float) -> None:
    one, settings = Timed({}), Settings(3600.0, 1.0, away)
    look(one, clock, 66.0, settings=settings)
    look(one, clock, 66.0, 600, settings=settings)
    # What was there until it was seen to be away isn't known, so that isn't counted while it waits
    for _ in range(3):
        found = look(one, clock, 60.0, 100, settings=settings)
    assert found.left == pytest.approx(left)
    assert found.away is (away is not Away.OVER)


def test_without_a_measurement_it_waits(clock: Clock) -> None:
    one = Timed({})
    look(one, clock, 66.0)
    look(one, clock, 66.0, 600)
    found = look(one, clock, None, 600)
    assert (found.left, found.counts, found.away) == (3000.0, False, False)
    assert look(one, clock, 66.0, 600).left == 3000.0
    assert look(one, clock, 66.0, 600).left == 2400.0


def test_more_time_and_less_and_starting_over(clock: Clock) -> None:
    one = Timed({})
    look(one, clock, 66.0)
    look(one, clock, 66.0, 600)
    one.more_time(HOUR, 66.0, 300)
    assert look(one, clock, 66.0).left == 3300.0
    one.more_time(HOUR, 66.0, -300)
    assert look(one, clock, 66.0).left == 3000.0
    with pytest.raises(ModuleError, match="Say how much more time"):
        one.more_time(HOUR, 66.0, 0)
    assert look(one, clock, 66.0, 3000).over
    # One that's over goes on, and says again when it's over
    one.more_time(HOUR, 66.0, 300)
    found = look(one, clock, 66.0)
    assert (found.over, found.left, found.news) == (False, 300.0, ())
    assert look(one, clock, 66.0, 300).news == (OVER,)
    one.start_over()
    assert look(one, clock, 60.0) == Now(3600.0)
    assert look(one, clock, 66.0, 60).news == (REACHED,)


def test_another_setpoint(clock: Clock) -> None:
    one = Timed({})
    look(one, clock, 66.0)
    look(one, clock, 66.0, 600)
    # That's to be reached, and the time it had stays
    found = look(one, clock, 66.0, 10, setpoint=70.0)
    assert (found.reached, found.left) == (False, 3000.0)
    look(one, clock, 70.0, 100, setpoint=70.0)
    assert look(one, clock, 70.0, 3000, setpoint=70.0).over
    # Over: another one is a time of its own
    found = look(one, clock, 70.0, 10, setpoint=75.0)
    assert (found.over, found.left) == (False, 3600.0)
    assert look(one, clock, 75.0, 10, setpoint=75.0).news == (REACHED,)


def test_its_told_again_when_another_setpoint_is_reached(clock: Clock) -> None:
    one = Timed({})
    assert look(one, clock, 66.0).news == (REACHED,)
    assert look(one, clock, 66.0, 60, setpoint=70.0).news == ()
    assert look(one, clock, 70.0, 60, setpoint=70.0).news == (REACHED,)
    # And when it starts over, but not when it only was away
    for away, news in ((Away.OVER, (REACHED,)), (Away.WAIT, ())):
        one, settings = Timed({}), Settings(3600.0, 1.0, away)
        look(one, clock, 66.0, settings=settings)
        for _ in range(4):
            look(one, clock, 50.0, 60, settings=settings)
        assert look(one, clock, 66.0, 60, settings=settings).news == news


@pytest.mark.parametrize("looks", [0, 1])
@pytest.mark.parametrize("what", ["more_time", "start_over", "resume", "setpoint"])
def test_a_power_cut_right_after_something_was_done(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, what: str, looks: int
) -> None:
    kept = off_for(clock, monkeypatch, 7200)
    one, setpoint = Timed(kept), 66.0
    assert look(one, clock, 66.0).stands
    if what == "start_over":
        one.start_over()
    else:
        assert one.resume(HOUR, 66.0)
    if what == "more_time":
        look(one, clock, 66.0, 61)
        one.more_time(HOUR, 66.0, 300)
    if what == "setpoint":
        look(one, clock, 66.0), look(one, clock, 66.0, 3600)
        assert one.over
        setpoint = 70.0
    for _ in range(looks):
        look(one, clock, 50.0, 20, setpoint=setpoint)
    # Nothing saves it as the power goes. How long that was is known by the computer's uptime, or it isn't
    before = dict(kept)
    for boot, off in (("first", 18000.0), ("another", None)):
        clock.boot = boot
        monkeypatch.setattr(timed, "RUN", f"after that, {boot}")
        found = look(Timed(dict(before)), clock, 20.0, 18000 if off else 0, setpoint=setpoint, clock_right=False)
        assert found.stands and (off is None or found.off >= off)


def test_more_time_while_its_not_known_how_long_mycodo_was_off(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    one = Timed(off_for(clock, monkeypatch, 60, boot="second"))
    assert look(one, clock, 66.0, clock_right=False).stands
    one.more_time(HOUR, 66.0, 300)
    assert look(one, clock, 66.0, 5, clock_right=False).stands
    # It was a minute
    found = look(one, clock, 66.0, 5)
    assert (found.stands, found.left) == (False, 3300.0)


def test_starting_the_device_again_isnt_being_off(clock: Clock) -> None:
    kept: dict[str, Any] = {}
    one, never = Timed(kept), Settings(3600.0, 1.0, goes_on_within=0.0)
    look(one, clock, 66.0, settings=never)
    look(one, clock, 66.0, 600, settings=never)
    one.save(True)
    found = look(Timed(kept), clock, 66.0, 5, settings=never)
    assert (found.stands, found.left) == (False, 3000.0)


def off_for(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, seconds: float, boot: str = "first", save: bool = True
) -> Any:
    """What's kept, with 50 minutes left, after Mycodo was off."""
    kept: dict[str, Any] = {}
    one = Timed(kept)
    look(one, clock, 66.0)
    look(one, clock, 66.0, 600)
    if save:
        one.save(True)
    clock.now += seconds
    clock.boot = boot
    monkeypatch.setattr(timed, "RUN", "another start")
    return kept


def test_after_a_short_time_off_it_goes_on(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    one = Timed(off_for(clock, monkeypatch, 600))
    assert look(one, clock, 65.9).left == 3000.0
    assert look(one, clock, 65.9, 60) == Now(2940.0, counts=True, reached=True)


def test_after_a_longer_one_it_stands_until_resume(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = off_for(clock, monkeypatch, 7200)
    one = Timed(kept)
    found = look(one, clock, 66.0)
    assert (found.stands, found.off, found.left, found.news) == (True, 7200.0, 3000.0, (STANDS,))
    assert look(one, clock, 66.0, 600).news == ()
    # Also after another start of Mycodo soon after
    monkeypatch.setattr(timed, "RUN", "a third")
    one = Timed(kept)
    found = look(one, clock, 66.0, 5)
    assert found.stands and found.news == ()
    assert one.resume(HOUR, 66.0) and not one.resume(HOUR, 66.0)
    assert look(one, clock, 66.0).left == 3000.0
    assert look(one, clock, 66.0, 60).left == 2940.0


def test_a_computer_that_was_off_goes_by_its_clock_once_thats_right(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = Timed(off_for(clock, monkeypatch, 60, boot="second"))
    found = look(one, clock, 66.0, clock_right=False)
    # Nothing is told of it yet: it may go on by itself in a moment
    assert found.stands and found.news == ()
    assert look(one, clock, 66.0, 5, clock_right=False).stands
    found = look(one, clock, 66.0, 5)
    assert (found.stands, found.left) == (False, 3000.0)


def test_a_clock_that_never_is_right_is_told_of_after_five_minutes(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = Timed(off_for(clock, monkeypatch, 60, boot="second"))
    news = [look(one, clock, 66.0, 30, clock_right=False).news for _ in range(15)]
    assert news.count((STANDS,)) == 1 and news[10] == (STANDS,)
    assert one.resume(HOUR, 66.0)
    look(one, clock, 66.0, clock_right=False)
    assert look(one, clock, 66.0, 60, clock_right=False).left == 2940.0


def test_one_thats_over_stays_so_after_mycodo_was_off(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    kept: dict[str, Any] = {}
    one = Timed(kept)
    look(one, clock, 66.0)
    assert look(one, clock, 66.0, 3600).over
    clock.now += 9000
    monkeypatch.setattr(timed, "RUN", "another start")
    found = look(Timed(kept), clock, 30.0)
    assert (found.over, found.stands, found.news) == (True, False, ())


def test_its_written_once_a_minute_and_when_something_happens(clock: Clock) -> None:
    class Counted(dict[str, Any]):
        writes = 0

        def __setitem__(self, key: str, value: Any) -> None:
            self.writes += 1
            super().__setitem__(key, value)

    kept = Counted()
    one = Timed(kept)
    for _ in range(300):
        look(one, clock, 20.0, 1)
    assert kept.writes <= 6
    look(one, clock, 66.0, 1)
    assert kept["time"][timed.TOLD] == [REACHED]


@pytest.mark.parametrize("kept", [{"time": 5}, {"time": {}}, {"time": {"record": 3, "ran": "x", "told": None}}])
def test_whats_kept_and_cant_be_read_begins_anew(clock: Clock, kept: dict[str, Any]) -> None:
    assert look(Timed(kept), clock, 20.0) == Now(3600.0)
