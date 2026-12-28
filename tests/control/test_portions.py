"""From a percentage to time on and amounts."""

import pytest

from mycodo.control.portions import Doses, Ledger, dose, margin, not_given, on_for, rest_of


def used(percent: float, period: float, min_on: float, min_off: float, hours: float = 24) -> tuple[float, float, float]:
    """The percentage it was on, and the shortest time it was on and off."""
    ledger, now, was_on, since = Ledger(), 0.0, False, 0.0
    total, ons, offs = 0.0, [], []
    until = 0.0

    def switch(on: bool, at: float) -> None:
        nonlocal was_on, since, total
        if on == was_on:
            return
        (ons if was_on else offs).append(at - since)
        total += at - since if was_on else 0.0
        was_on, since = on, at

    while now < hours * 3600:
        ledger, seconds = on_for(ledger, percent, now, period, min_on, min_off)
        if was_on and until <= now:
            switch(False, until)
        switch(seconds > 0, now)
        until = now + seconds
        # A run is never on time to the millisecond
        now += period
    switch(False, now)
    return 100 * total / now, min(ons[:-1], default=0.0), min(offs[1:], default=0.0)


@pytest.mark.parametrize("percent", [1, 10, 30, 50, 90, 99])
@pytest.mark.parametrize("period", [10, 30, 120, 600])
@pytest.mark.parametrize(("min_on", "min_off"), [(0, 0), (60, 60), (0, 300), (300, 0), (180, 300), (0, 10)])
def test_its_on_for_what_was_asked_and_never_too_short(
    percent: float, period: float, min_on: float, min_off: float
) -> None:
    given, shortest_on, shortest_off = used(percent, period, min_on, min_off)
    assert given == pytest.approx(percent, abs=2.5)
    assert shortest_on >= min_on - 1e-6
    # What an output is asked for past the period, so it doesn't drop out, is taken off the off after it
    assert shortest_off >= min_off - margin(period) - 1e-6


def test_all_and_nothing() -> None:
    assert used(100, 30, 60, 60)[0] == pytest.approx(100, abs=0.1)
    assert on_for(Ledger(20, 500), 0, 100, 30) == (Ledger(), 0.0)


def test_an_output_that_stays_on_is_asked_for_a_little_longer_than_the_period() -> None:
    ledger, seconds = on_for(Ledger(), 100, 0, 30)
    assert seconds == 35
    # The run after that comes late, and it's still on: made longer, not begun again
    ledger, seconds = on_for(ledger, 50, 30.4, 30)
    assert seconds == pytest.approx(14.6)
    assert on_for(Ledger(), 100, 0, 3600)[1] == 3660


def test_too_short_is_saved_up_and_dropped_when_nothing_is_wanted() -> None:
    ledger = Ledger()
    asked = []
    for run in range(6):
        ledger, seconds = on_for(ledger, 10, run * 30, 30, min_on=10)
        asked.append(seconds)
    assert asked == pytest.approx([0, 0, 0, 12, 0, 0])
    ledger, _ = on_for(ledger, 0, 180, 30, min_on=10)
    assert ledger == Ledger()


def test_a_run_between_two_periods_begins_nothing() -> None:
    assert rest_of(Ledger(owed=20), 50, 5) == (Ledger(owed=20), 0.0)
    ledger, _ = on_for(Ledger(), 50, 0, 30)
    assert rest_of(ledger, 80, 5) == (ledger, 10)
    assert rest_of(ledger, 80, 16) == (ledger, 0)
    full, _ = on_for(Ledger(), 100, 0, 30)
    assert rest_of(full, 100, 20)[1] == 15
    # Nothing wanted any more: off at once
    assert rest_of(ledger, 0, 5) == (Ledger(), 0.0)


def test_what_couldnt_be_given_isnt_all_made_up_for() -> None:
    ledger = Ledger()
    for run in range(120):
        ledger, _ = on_for(ledger, 50, run * 30, 30, min_off=300)
        ledger = not_given(ledger, run * 30)
    # An hour of it: one period's part is still owed
    assert ledger.owed == 15
    ledger, _ = on_for(Ledger(), 10, 0, 30, min_on=3)
    assert not_given(ledger, 0, min_on=60).owed == 3


def test_doses() -> None:
    assert dose(Doses(), 40, 5) == (Doses(), 2)
    assert dose(Doses(), 0, 5) == (Doses(), 0)
    given, doses = [], Doses()
    for _ in range(5):
        doses, amount = dose(doses, 10, 5, least=1)
        given.append(amount)
    assert given == pytest.approx([0, 1, 0, 1, 0])
    # Never more than the most
    assert dose(Doses(4), 100, 5)[1] == 5
    assert dose(Doses(4), 0, 5) == (Doses(), 0)
