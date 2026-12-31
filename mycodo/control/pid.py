"""The PID: from a setpoint and a measurement to how much to raise or lower, in percent.

The gains are in percent per unit of the measurement, and per minute, so they stay right when the period
is changed. The integral is kept as the percentage it gives, not as a sum of errors: changing Ki doesn't
make it jump.
"""

import math
from collections.abc import Hashable
from dataclasses import dataclass, field, replace

# Raising and lowering with a band, off inside it: the integral comes down to about a third in so many
# minutes. At once, the room falls well below on a cold day; not at all, the output switches a lot more.
FALLS_IN = 10.0
# After so many seconds without working anything out (a pause, no measurement), the integral is of
# something that isn't so any more
KEPT_FOR = 600.0


@dataclass(frozen=True)
class Gains:
    """In percent per unit, per unit and minute, and per unit a minute."""

    p: float = 0.0
    i: float = 0.0
    d: float = 0.0


@dataclass(frozen=True)
class Reach:
    """What an output can give, in percent."""

    least: float = 0.0
    most: float = 100.0
    # At least the least also when nothing is wanted of it
    always: bool = False

    def give(self, wanted: float) -> float:
        if wanted <= 0 and not self.always:
            return 0.0
        return min(max(wanted, self.least), self.most)


@dataclass(frozen=True)
class Settings:
    gains: Gains
    # In seconds
    period: float
    # The distance from the setpoint, on each side, within which there's nothing to do
    band: float = 0.0
    # What it raises and lowers with. None: it doesn't.
    raising: Reach | None = None
    lowering: Reach | None = None


@dataclass(frozen=True)
class Value:
    """A measurement's value, when it was measured by the clock its runs are counted on, and what tells it
    from the next: the same one can be there at several runs."""

    value: float
    at: float
    key: Hashable


@dataclass(frozen=True)
class State:
    """What goes from one run to the next."""

    # In percent: above 0 it raises
    integral: float = 0.0
    # Units a minute, between the last two values that were used
    slope: float = 0.0
    used: Value | None = None
    # Raising and lowering with a band: the side of it that it was on last. 1 below, -1 above.
    side: int = 0
    ran_at: float | None = None


@dataclass(frozen=True)
class Result:
    # In percent, 0 to 100. Both can be above 0 when an output always gives at least its least.
    raising: float
    lowering: float
    # Its parts, in percent, below 0 for lowering
    p: float
    i: float
    d: float
    state: State = field(repr=False)


def step(
    settings: Settings,
    state: State,
    now: float,
    setpoint: float,
    value: Value,
    *,
    on_time: bool = True,
    raising_follows: bool = True,
    lowering_follows: bool = True,
) -> Result:
    """One run.

    :param now: seconds, by a clock that's never set
    :param on_time: False for a run between two periods: the slope isn't worked out there, since two values
        a second apart differ by their noise
    :param raising_follows: False when the output didn't do what was asked last: the integral doesn't grow to
        that side then
    """
    since = None if state.ran_at is None else max(now - state.ran_at, 0.0)
    if since is not None and since > max(KEPT_FOR, 2 * settings.period):
        state = replace(state, integral=0.0, side=0)
    if since is None or since > 2 * settings.period:
        state = replace(state, slope=0.0, used=None)
    minutes = 0.0 if since is None else min(since, 2 * settings.period) / 60
    if on_time:
        state = _moved_on(state, value)

    gains = settings.gains
    high = settings.raising.most if settings.raising is not None else 0.0
    low = -settings.lowering.most if settings.lowering is not None else 0.0
    error = setpoint - value.value
    inside = abs(error) <= settings.band
    # Counted from the near edge of the band
    error = 0.0 if inside and settings.band else error - math.copysign(settings.band, error)
    integral = min(max(state.integral, low), high)
    d = -gains.d * state.slope
    side = 0
    if settings.band and settings.raising is not None and settings.lowering is not None:
        if inside:
            integral *= math.exp(-minutes / FALLS_IN)
            state = replace(state, integral=integral, ran_at=now)
            return Result(settings.raising.give(0.0), settings.lowering.give(0.0), 0.0, integral, 0.0, state)
        side = 1 if error > 0 else -1
        if side != state.side and state.side:
            integral = 0.0
        # It never goes the other way than the side it's on, which a large D could ask for
        low, high = (0.0, high) if side > 0 else (low, 0.0)

    p, more = gains.p * error, gains.i * error * minutes
    out = p + integral + d
    # Up to what the output can give, and no further
    if more > 0:
        more = min(more, max(high - out, 0.0))
        if not raising_follows:
            # Back to 0 all the same: that's less for the other one
            more = min(more, max(-integral, 0.0))
    elif more < 0:
        more = max(more, min(low - out, 0.0))
        if not lowering_follows:
            more = max(more, min(-integral, 0.0))
    integral = min(max(integral + more, low), high)
    out = min(max(p + integral + d, low), high)
    return Result(
        settings.raising.give(out) if settings.raising is not None else 0.0,
        settings.lowering.give(-out) if settings.lowering is not None else 0.0,
        p,
        integral,
        d,
        replace(state, integral=integral, side=side, ran_at=now),
    )


def held(state: State, now: float, value: Value) -> State:
    """A run while its output is held: nothing is worked out, and there's no jump when it goes on."""
    return replace(state, slope=0.0, used=value, ran_at=now)


def by_hand(settings: Settings, state: State, now: float, setpoint: float, value: Value, given: float) -> State:
    """A run while a user sets the output. The integral becomes what goes on giving that beside P, so there's no jump
    when it's automatic again. No more than what was given, though: where it's too warm by then, that would heat on.

    :param given: in percent, below 0 for lowering
    """
    error = setpoint - value.value
    error = 0.0 if abs(error) <= settings.band else error - math.copysign(settings.band, error)
    integral = min(max(given - settings.gains.p * error, min(given, 0.0)), max(given, 0.0))
    return replace(held(state, now, value), integral=integral, side=(given > 0) - (given < 0))


def _moved_on(state: State, value: Value) -> State:
    """The slope to a new value. While there's no new one, it stays."""
    if state.used is None:
        return replace(state, used=value)
    if value.key == state.used.key:
        return state
    minutes = (value.at - state.used.at) / 60
    slope = (value.value - state.used.value) / minutes if minutes > 0 else 0.0
    return replace(state, slope=slope, used=value)


def from_mycodo_8(gains: Gains, period: float, most: float | None = None, unit: float = 1.0) -> Gains:
    """The gains that do the same as Mycodo 8's, which were for each period, in seconds of output.

    :param period: the period they were used with, in seconds
    :param most: for an output of amounts: the most it gives in one run
    :param unit: how many of the unit they were in make one of the unit it is now: 1.8 from °F to °C
    """
    if period <= 0 or (most is not None and most <= 0):
        raise ValueError("The period and the most per run have to be above 0")
    # What 1 of Mycodo 8's output is in percent
    percent = 100 / (period if most is None else most)
    minutes = period / 60
    return Gains(gains.p * percent * unit, gains.i * percent / minutes * unit, gains.d * percent * minutes * unit)
