"""The PID's calculation: beside Mycodo 8's own results, and each rule by itself."""

import json
import math
from dataclasses import replace
from pathlib import Path

import pytest

from mycodo.control.pid import Gains, Reach, Result, Settings, State, Value, from_mycodo_8, held, step

# What Mycodo 8's PID worked out, from its own golden file: per run the measurement, P, I, D and their sum,
# in seconds of output. Its gains were for each run. With a period of 100 s a second is a percent.
MYCODO_8 = json.loads((Path(__file__).parent / "mycodo8_pid.json").read_text(encoding="utf-8"))
SCENARIOS = {
    "p_only": Gains(1),
    "pid": Gains(2, 0.5, 1),
    "integrator_limits": Gains(1, 1),
    "band_raise": Gains(1, 0.1),
    "band_lower": Gains(1, 0.1),
    "band_both": Gains(1, 0.1, 0.5),
}
PERIOD = 100.0
WIDE = Reach(most=500)
# Where it's another number here, and why: by run, (P, I, D, what comes of it)
FROM_THE_EDGE = "Outside the band the error counts from the near edge, not the far one"
CHANGED: dict[str, tuple[str, dict[int, tuple[float, float, float, float]]]] = {
    "integrator_limits": (
        "The integral waits at what the output can give (20 here), not at a limit of its own",
        {
            0: (15, 5, 0, 20),
            1: (15, 5, 0, 20),
            2: (15, 5, 0, 20),
            3: (-15, -5, 0, -20),
            4: (-15, -5, 0, -20),
            5: (-15, -5, 0, -20),
            6: (-15, -5, 0, -20),
        },
    ),
    "band_raise": (
        FROM_THE_EDGE,
        {0: (2, 0.2, 0, 2.2), 1: (0, 0.2, 0, 0.2), 2: (0, 0.2, 0, 0.2), 3: (-1, 0.2, 0, 0), 4: (2, 0.4, 0, 2.4)},
    ),
    "band_lower": (
        FROM_THE_EDGE,
        {
            0: (-2, -0.2, 0, -2.2),
            1: (0, -0.2, 0, -0.2),
            2: (0, -0.2, 0, -0.2),
            3: (2, -0.2, 0, 0),
            4: (-2, -0.4, 0, -2.4),
        },
    ),
}


def settings(gains: Gains, direction: str = "both", most: Reach = WIDE, **more: float) -> Settings:
    return Settings(
        gains,
        **{"period": PERIOD, **more},
        raising=most if direction != "lower" else None,
        lowering=most if direction != "raise" else None,
    )


def ran(control: Settings, values: list[float], setpoint: float = 25.0, state: State | None = None) -> list[Result]:
    """Runs a period apart, the first a period after the state."""
    state, results = state or State(ran_at=-control.period), []
    for number, value in enumerate(values):
        now = number * control.period
        results.append(step(control, state, now, setpoint, Value(value, now, number)))
        state = results[-1].state
    return results


def out(result: Result) -> float:
    return result.raising - result.lowering


@pytest.mark.parametrize("name", ["p_only", "pid"])
def test_it_gives_mycodo_8s_numbers_where_nothing_was_changed(name: str) -> None:
    before = MYCODO_8[name]
    gains = from_mycodo_8(SCENARIOS[name], PERIOD)

    for now, then in zip(ran(settings(gains), [run["value"] for run in before]), before, strict=True):
        assert (now.p, now.i, now.d) == pytest.approx((then["p"], then["i"], then["d"]))
        assert out(now) == pytest.approx(then["out"])


@pytest.mark.parametrize("name", CHANGED)
def test_what_is_another_number_than_mycodo_8s(name: str) -> None:
    before, (_, expected) = MYCODO_8[name], CHANGED[name]
    direction = name.removeprefix("band_") if name.startswith("band_") else "both"
    most = Reach(most=20) if name == "integrator_limits" else WIDE
    band = 1.0 if name.startswith("band_") else 0.0
    results = ran(
        settings(from_mycodo_8(SCENARIOS[name], PERIOD), direction, most, band=band), [run["value"] for run in before]
    )

    for number, now in enumerate(results):
        assert (now.p, now.i, now.d, out(now)) == pytest.approx(expected[number]), f"run {number}"


def test_both_with_a_band_is_off_inside_and_begins_anew_on_the_other_side() -> None:
    """Mycodo 8 went on inside the band with the last output it had, and D came with the band's edges."""
    before = MYCODO_8["band_both"]
    results = ran(settings(from_mycodo_8(SCENARIOS["band_both"], PERIOD), band=1), [run["value"] for run in before])

    # 22, 23, 25, 25.5, 27, 25, 23
    assert [then["out"] for then in before] == [2.2, 0.8, 0.8, 0.8, -1.6, -1.6, 1.6]
    # At 23 the integral of the first two runs is 0.3 and D is -0.5, as before
    assert (results[1].p, results[1].i, results[1].d, out(results[1])) == pytest.approx((1, 0.3, -0.5, 0.8))
    assert out(results[0]) == pytest.approx(2.2)
    assert [out(results[number]) for number in (2, 3, 5)] == [0, 0, 0]
    assert results[2].i == pytest.approx(0.3 * math.exp(-PERIOD / 60 / 10))
    # Lowering begins with an integral of its own, not the one that raised
    assert (results[4].p, results[4].i, results[4].d) == pytest.approx((-1, -0.1, -0.75))
    assert (results[6].p, results[6].i, results[6].d) == pytest.approx((1, 0.1, 1))


def test_gains_of_mycodo_8() -> None:
    # On for 10 s of 30 for each °C is a third; its Ki was added every 30 s
    duty = from_mycodo_8(Gains(10, 1, 5), 30)
    assert (duty.p, duty.i, duty.d) == pytest.approx((100 / 3, 20 / 3, 25 / 3))
    # Of 5 ml at most, 1 ml for each unit is 20 %
    amount = from_mycodo_8(Gains(1, 0.1, 2), 600, most=5)
    assert (amount.p, amount.i, amount.d) == pytest.approx((20, 0.2, 400))
    # A °C is 1.8 °F
    assert from_mycodo_8(Gains(10), 100, unit=1.8).p == pytest.approx(18)
    with pytest.raises(ValueError, match="above 0"):
        from_mycodo_8(Gains(1), 0)


def test_the_integral_goes_by_time_not_by_runs() -> None:
    control = settings(Gains(0, 6), "raise", period=60)
    each_minute = ran(control, [24] * 10)[-1]
    twice_a_minute = ran(replace(control, period=30), [24] * 20)[-1]
    assert each_minute.i == pytest.approx(60)
    assert twice_a_minute.i == pytest.approx(60)


def test_a_late_run_counts_as_two_periods_at_most() -> None:
    control = settings(Gains(0, 6), "raise", period=60)
    late = step(control, State(ran_at=0), 500, 25, Value(24, 500, 1))
    assert late.i == pytest.approx(12)


def test_the_first_run_of_all_adds_nothing_to_the_integral() -> None:
    assert step(settings(Gains(1, 100)), State(), 5, 25, Value(20, 5, 1)).i == 0


def test_a_changed_setpoint_gives_no_jump_of_d() -> None:
    control = settings(Gains(1, 0, 50))
    before = step(control, State(), 0, 25, Value(20, 0, 1))
    after = step(control, before.state, PERIOD, 40, Value(20, PERIOD, 2))
    assert (before.d, after.d) == (0, 0)


def test_d_stays_while_theres_no_new_measurement() -> None:
    control = settings(Gains(0, 0, 10), period=60)
    first = step(control, State(), 0, 25, Value(20, 0, "a"))
    second = step(control, first.state, 60, 25, Value(18, 60, "b"))
    third = step(control, second.state, 120, 25, Value(18, 60, "b"))
    fourth = step(control, third.state, 180, 25, Value(18, 180, "c"))
    assert [one.d for one in (first, second, third, fourth)] == [0, 20, 20, 0]


def test_d_isnt_worked_out_in_a_run_between_two_periods() -> None:
    """A second apart, two values differ by their noise."""
    control = settings(Gains(0, 0, 10), period=60)
    first = step(control, State(), 0, 25, Value(20, 0, "a"))
    between = step(control, first.state, 1, 25, Value(20.1, 1, "b"), on_time=False)
    after = step(control, between.state, 60, 25, Value(19, 60, "c"))
    assert between.d == 0
    # From the value of the last period's run
    assert after.d == pytest.approx(10)


def test_theres_no_d_after_a_gap_nor_from_a_time_that_went_back() -> None:
    control = settings(Gains(0, 0, 10), period=60)
    first = step(control, State(), 0, 25, Value(20, 0, "a"))
    assert step(control, first.state, 130, 25, Value(10, 130, "b")).d == 0
    assert step(control, first.state, 60, 25, Value(10, -5, "b")).d == 0


def test_the_integral_is_forgotten_after_ten_minutes_without_a_run() -> None:
    state = State(integral=40, side=1, ran_at=0)
    control = settings(Gains(1), period=30)
    assert step(control, state, 599, 25, Value(24, 599, 1)).i == 40
    assert step(control, state, 601, 25, Value(24, 601, 1)).i == 0
    # One that runs every hour isn't late after ten minutes
    assert step(settings(Gains(1), period=3600), state, 3600, 25, Value(24, 3600, 1)).i == 40


def test_the_integral_doesnt_grow_while_the_output_cant_follow_but_comes_down() -> None:
    control = settings(Gains(1, 6), period=60)
    state = State(integral=30, ran_at=0)

    def after(value: float, **follows: bool) -> float:
        return step(control, state, 60, 25, Value(value, 60, 1), **follows).i

    assert after(24) == 36
    assert after(24, raising_follows=False) == 30
    assert after(26, raising_follows=False) == 24
    assert after(24, lowering_follows=False) == 36


def test_what_an_output_that_cant_follow_leaves_to_the_other_one() -> None:
    control = settings(Gains(1, 20), "both", period=60)

    def after(integral: float, value: float, **follows: bool) -> float:
        return step(control, State(integral=integral, ran_at=0), 60, 25, Value(value, 60, 1), **follows).i

    # Too cold while the cooler still has 40 %: that comes down, whatever the heater does
    assert after(-40, 24, raising_follows=False) == -20
    # And no further than to 0
    assert after(-10, 24, raising_follows=False) == 0 and after(-10, 24) == 10
    assert after(40, 26, lowering_follows=False) == 20
    assert after(10, 26, lowering_follows=False) == 0 and after(10, 26) == -10


def test_the_integral_stays_within_what_the_output_gives() -> None:
    control = settings(Gains(0, 100), "raise", Reach(most=60), period=60)
    results = ran(control, [20] * 5 + [26])
    assert max(result.i for result in results) == 60
    # And comes down at once
    assert results[-1].raising == 0
    # A lower limit set while it runs counts for what it holds
    lower = replace(control, raising=Reach(most=20))
    assert step(lower, results[3].state, 400, 25, Value(25, 400, 9)).raising == 20


def test_without_a_band_both_directions_share_one_integral() -> None:
    """A heater that needs 60 % to hold goes on above the setpoint: nothing is put to 0 as it's crossed."""
    control = settings(Gains(10, 1), period=60)
    state = State(integral=60, ran_at=0)
    above = step(control, state, 60, 25, Value(25.1, 60, 1))
    assert above.raising == pytest.approx(60 - 1 - 0.1)
    assert step(control, above.state, 120, 25, Value(24.9, 120, 2)).i == pytest.approx(60)


def test_with_a_band_d_never_turns_heating_into_cooling() -> None:
    control = settings(Gains(1, 0, 100), band=1, period=60)
    first = step(control, State(), 0, 25, Value(20, 0, 1))
    rising = step(control, first.state, 60, 25, Value(23, 60, 2))
    assert rising.d == -300
    assert (rising.raising, rising.lowering) == (0, 0)


def test_the_least_and_at_least_the_least() -> None:
    fan = Reach(least=30, most=80)
    assert [fan.give(wanted) for wanted in (0, 5, 50, 100)] == [0, 30, 50, 80]
    always = Reach(least=30, always=True)
    # A fan that always turns, while the heater is on
    control = Settings(Gains(10), 60, raising=Reach(), lowering=always)
    result = step(control, State(), 0, 25, Value(22, 0, 1))
    assert (result.raising, result.lowering) == (30, 30)
    # Inside the band too
    inside = step(replace(control, band=1), State(), 0, 25, Value(25, 0, 1))
    assert (inside.raising, inside.lowering) == (0, 30)


def test_goes_on_after_a_hold_without_a_jump() -> None:
    control = settings(Gains(1, 0, 10), period=60)
    before = step(control, State(integral=30, ran_at=-60), 0, 25, Value(20, 0, 1)).state
    for run in range(1, 30):
        before = held(before, run * 60, Value(20 + run, run * 60, run + 1))
    after = step(control, before, 1800, 25, Value(50, 1800, 31))
    assert (after.i, after.d) == (30, -10)
