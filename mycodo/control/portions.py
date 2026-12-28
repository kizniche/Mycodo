"""From a percentage to what an output is asked for: so long on in each period, or an amount."""

import math
from dataclasses import dataclass

# How much longer than its period an output that stays on is asked for, so it doesn't drop out before the
# next run asks again: a part of the period, and so many seconds at least and at most
OVER, OVER_LEAST, OVER_MOST = 0.1, 5.0, 60.0


def margin(period: float) -> float:
    """How much longer than its period to ask for something that the next run asks for again."""
    return min(max(period * OVER, OVER_LEAST), OVER_MOST)


@dataclass(frozen=True)
class Ledger:
    """The time on that one output is owed, which can be below 0: it was on for longer than was wanted."""

    # In seconds
    owed: float = 0.0
    # Until when it's on, by the clock its runs are counted on, and how much longer it was asked for, so it
    # doesn't drop out before the next run
    until: float | None = None
    over: float = 0.0
    # What the last period added to what's owed
    last: float = 0.0

    def on_at(self, now: float) -> bool:
        return self.until is not None and self.until + self.over > now


def on_for(
    ledger: Ledger, percent: float, now: float, period: float, min_on: float = 0.0, min_off: float = 0.0
) -> tuple[Ledger, float]:
    """How many seconds to ask for on, from now, as a period begins. 0: off.

    Time on that's shorter than the output's shortest is saved up until it's enough. So is time off at the
    other end: rather than off for too short a time it stays on, and what's too much is taken off later.
    What's owed is dropped once nothing is wanted.
    """
    if percent <= 0:
        return Ledger(), 0.0
    part = min(percent, 100.0) / 100 * period
    owed = ledger.owed + part
    still = ledger.on_at(now)
    if not still and owed < min_on:
        return Ledger(owed, last=part), 0.0
    begins = ledger.until if still and ledger.until is not None else now
    until = begins + max(owed, 0.0)
    if until < now + period:
        # The off that comes now lasts until the run at which enough is owed again
        runs = max(1, math.ceil((min_on - min(owed, 0.0)) / part - 1e-9))
        if now + runs * period - until < min_off:
            until = now + period
    # Enough for the shortest time off, which is counted in whole periods
    owed = max(owed - (until - begins), -(min_off + 2 * period))
    if until <= now:
        return Ledger(owed, last=part), 0.0
    over = margin(period) if until >= now + period - 1e-6 else 0.0
    return Ledger(owed, until, over, part), until + over - now


def rest_of(ledger: Ledger, percent: float, now: float) -> tuple[Ledger, float]:
    """The same for a run between two periods: nothing new begins, and once nothing is wanted it's off."""
    if percent <= 0:
        return Ledger(), 0.0
    return ledger, ledger.until + ledger.over - now if ledger.until is not None and ledger.on_at(now) else 0.0


def not_given(ledger: Ledger, now: float, min_on: float = 0.0) -> Ledger:
    """The output couldn't be switched on: what's still owed is one start's worth, not all that was missed.
    Making up for the rest is the integral's part."""
    left = max((ledger.until or now) - now, 0.0)
    return Ledger(min(ledger.owed + left, max(min_on, ledger.last)), last=ledger.last)


@dataclass(frozen=True)
class Doses:
    """What an output of amounts is owed."""

    owed: float = 0.0


def dose(doses: Doses, percent: float, most: float, least: float = 0.0) -> tuple[Doses, float]:
    """The amount to give in this run. What's less than the smallest that can be given is saved up."""
    if percent <= 0:
        return Doses(), 0.0
    owed = min(doses.owed + min(percent, 100.0) / 100 * most, most)
    if owed <= 0 or owed < least:
        return Doses(owed), 0.0
    return Doses(), owed
