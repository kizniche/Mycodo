"""The PID on a simulated room: what it's for, all of it together."""

import random
import statistics
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest

from mycodo.control.pid import Gains, Reach, Settings, State, Value, step
from mycodo.control.portions import Ledger, on_for

PERIOD = 30
GAINS = Gains(20, 2, 20)


@dataclass
class Second:
    at: int
    room: float
    raising: bool | float
    lowering: bool | float


def room(
    gains: Gains = GAINS,
    *,
    hours: float = 6,
    setpoint: float = 22,
    begins: float = 21,
    outside: Callable[[int], float] = lambda second: 10,
    band: float = 0,
    both: bool = False,
    noise: float = 0,
    every: int = 5,
    limits: tuple[float, float] | None = None,
    blocked: tuple[int, int] = (0, 0),
) -> Iterator[Second]:
    """20 °C above outside with all of the heating, 40 minutes until it's two thirds there. The heater follows
    in 2 minutes and the sensor in 30 seconds. With limits it's an on/off output, else a duty cycle."""
    dice = random.Random(1)
    control = Settings(gains, PERIOD, band, Reach(), Reach() if both else None)
    state, ledgers, until = State(), [Ledger(), Ledger()], [0.0, 0.0]
    temperature = sensor = begins
    heating, given, value, key, was_blocked = 0.0, [0.0, 0.0], begins, 0, False
    for second in range(int(hours * 3600)):
        off = blocked[0] <= second < blocked[1]
        if second % every == 0:
            value, key = sensor + dice.gauss(0, noise), second
        if second % PERIOD == 0:
            result = step(control, state, second, setpoint, Value(value, key, key), raising_follows=not was_blocked)
            state, was_blocked = result.state, off
            for side, percent in enumerate((result.raising, result.lowering)):
                given[side] = percent / 100
                if limits is not None:
                    ledgers[side], seconds = on_for(ledgers[side], percent, second, PERIOD, *limits)
                    until[side] = second + seconds
        now = [0.0 if off else float(until[side] > second) if limits else given[side] for side in (0, 1)]
        heating += (now[0] - now[1] - heating) / 120
        temperature += (outside(second) - temperature + 20 * heating) / 2400
        sensor += (temperature - sensor) / 30
        yield Second(second, temperature, now[0], now[1])


def late(seconds: Iterator[Second], hour: float = 3) -> list[Second]:
    return [one for one in seconds if one.at >= hour * 3600]


def spread(seconds: list[Second], setpoint: float = 22) -> float:
    return statistics.fmean((one.room - setpoint) ** 2 for one in seconds) ** 0.5


def test_it_settles_at_the_setpoint_and_hardly_overshoots() -> None:
    ran = list(room(begins=10, setpoint=24))
    assert max(one.room for one in ran) < 24.6
    assert spread(late(iter(ran)), 24) < 0.05


@pytest.mark.parametrize(("noise", "every"), [(0.1, 2), (0.05, 120)])
def test_a_noisy_sensor_and_a_slow_one(noise: float, every: int) -> None:
    assert spread(late(room(noise=noise, every=every))) < 0.15


@pytest.mark.parametrize(
    ("limits", "most"), [((0, 0), 0.1), ((60, 0), 0.3), ((60, 60), 0.3), ((0, 300), 0.6), ((300, 300), 1)]
)
def test_an_on_off_output_with_its_shortest_times(limits: tuple[float, float], most: float) -> None:
    ran = late(room(limits=limits, noise=0.03))
    assert abs(statistics.fmean(one.room for one in ran) - 22) < 0.15
    assert spread(ran) < most


def test_with_a_band_it_holds_near_an_edge_without_switching_all_the_time() -> None:
    ran = late(room(band=0.5, noise=0.03))
    assert min(one.room for one in ran) > 21.3
    assert max(one.room for one in ran) < 22.6
    assert sum((a.raising > 0) != (b.raising > 0) for a, b in zip(ran, ran[1:], strict=False)) < 10


@pytest.mark.parametrize("limits", [None, (0, 0), (60, 60)])
@pytest.mark.parametrize("gains", [GAINS, Gains(10, 0.5, 10), Gains(20, 8, 0)])
def test_heating_and_cooling_with_a_band_dont_work_against_each_other(
    gains: Gains, limits: tuple[float, float] | None
) -> None:
    cold = late(room(gains, band=0.5, both=True, noise=0.03, limits=limits))
    assert not any(one.lowering for one in cold)
    assert min(one.room for one in cold) > 20.8
    assert max(one.room for one in cold) < 22.6
    assert not any(one.raising and one.lowering for one in cold)


def test_a_warm_day_that_turns_into_a_cold_night() -> None:
    """Mycodo 8's integral had gone far below 0 by the evening, and it was up to 4 °C too cold."""
    ran = late(room(hours=14, outside=lambda second: 28 if second < 7 * 3600 else 10), 7)
    assert min(one.room for one in ran) > 20


def test_an_hour_in_which_the_output_is_blocked_isnt_made_up_for() -> None:
    ran = late(room(hours=8, blocked=(3 * 3600, 4 * 3600)), 4)
    assert max(one.room for one in ran) < 23
    assert spread([one for one in ran if one.at > 7 * 3600]) < 0.1
