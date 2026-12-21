"""The Inputs that read a pin's changes of level, against played pins and a played clock."""

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from mycodo.builtin.inputs import gpio_switch, pulse_counter
from mycodo.hardware.gpio import Edge
from mycodo.module.testing import FakeContext, FakeInputPin, create
from mycodo.registry import InvalidOptions


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class ScriptedPin(FakeInputPin):
    """Each edges() is the next step: the clock moves on, and these edges are given. After the last
    step the device is asked to stop."""

    def __init__(self, context, clock, steps):
        super().__init__("GPIO5")
        self.context, self.clock, self.steps = context, clock, list(steps)
        self.timeouts = []

    def edges(self, timeout=None):
        self.timeouts.append(timeout)
        if not self.steps:
            self.context.stopping = True
            return []
        seconds, edges = self.steps.pop(0)
        self.clock.now += seconds
        return edges


def edge(rising, at, count):
    return Edge(rising, at, count)


def pulses(start_count, at, number):
    """``number`` pulses (a rise and a fall each) from ``at``, a tenth of a second apart."""
    found = []
    for n in range(number):
        found += [
            edge(True, at + n / 10, start_count + 2 * n),
            edge(False, at + n / 10 + 0.05, start_count + 2 * n + 1),
        ]
    return found


def run(module, context, clock, steps, monkeypatch, where):
    monkeypatch.setattr(where, "time", SimpleNamespace(monotonic=clock.monotonic))
    module.setup()
    module.pin = ScriptedPin(context, clock, steps)
    module.listen()
    return module.pin


def test_pulses_are_counted_over_a_time_and_come_to_a_frequency_and_a_total(monkeypatch, caplog):
    # Every measurement recorded, the total too
    context, clock = FakeContext(measurements={number: object() for number in range(4)}), Clock()
    counter = create(pulse_counter.PulseCounter, {"pin": "GPIO5", "every": 10, "pulses_per": 2}, context)
    steps = [
        (4.0, pulses(1, 1001.0, 5)),
        # The time is up: 5 pulses in 10 seconds
        (6.0, []),
        # Edges the kernel couldn't keep: a gap in its count is said
        (5.0, [edge(True, 1011.0, 11), edge(True, 1012.0, 15), edge(False, 1012.1, 16)]),
        (5.0, []),
    ]
    caplog.set_level(logging.WARNING)
    pin = run(counter, context, clock, steps, monkeypatch, pulse_counter)
    # Waited for edges until the end of the time, not longer
    assert pin.timeouts[:2] == [10.0, 6.0]
    first, second = (values for values, _ in context.stored)
    assert first == {0: 0.5, 1: 15.0, 2: 15.0, 3: 2.5}
    assert second == {0: 0.2, 1: 6.0, 2: 6.0, 3: 3.5}
    assert "3 changes of the pin's level were lost" in caplog.text
    # The total is kept between restarts: saved at most once a minute, and when the device stops
    assert "total" not in context.state
    counter.teardown()
    assert context.state["total"] == 3.5
    again = create(pulse_counter.PulseCounter, {"pin": "GPIO6", "every": 10, "pulses_per": 2}, context)
    again.setup()
    assert again.total == 3.5
    clock.now += 61
    again.record(10, 10.0)
    assert context.state["total"] == 8.5
    # The pin is asked for with its resistor, and with its changes kept by the kernel
    taken = context.bus.inputs["GPIO6"]
    assert (taken.pull, taken.debounce, taken.watched) == ("up", None, True)


def test_falling_or_both_changes_can_be_the_pulses(monkeypatch):
    for counted, expected in (("falling", 0.3), ("both", 0.6)):
        context, clock = FakeContext(), Clock()
        counter = create(pulse_counter.PulseCounter, {"pin": "GPIO5", "every": 10, "count": counted}, context)
        run(counter, context, clock, [(10.0, pulses(1, 1001.0, 3))], monkeypatch, pulse_counter)
        assert context.stored[0][0][0] == pytest.approx(expected), counted
    with pytest.raises(InvalidOptions):
        create(pulse_counter.PulseCounter, {"pin": "GPIO5", "pulses_per": 0})
    with pytest.raises(InvalidOptions):
        create(pulse_counter.PulseCounter, {"pin": "GPIO5", "every": 0.5})


def test_a_switch_is_recorded_when_it_changes_at_the_time_it_changed(monkeypatch):
    context, clock = FakeContext(), Clock()
    switch = create(gpio_switch.GpioSwitch, {"pin": "GPIO5"}, context)
    steps = [
        # Closed 2 s ago by the kernel's clock, opened 1 s ago, and a change back the debounce left out
        (0.0, [edge(True, 998.0, 1), edge(False, 999.0, 2), edge(False, 999.5, 4)]),
        (30.0, [edge(True, 1029.0, 5)]),
    ]
    before = datetime.now(UTC)
    run(switch, context, clock, steps, monkeypatch, gpio_switch)
    taken = context.bus.inputs["GPIO5"]
    # A switch to ground: the resistor up, on while it's low, debounced
    assert (taken.pull, taken.active_low, taken.debounce, taken.watched) == ("up", True, 0.02, True)
    states = [values[0] for values, _ in context.stored]
    times = [when for _, when in context.stored]
    # What it is at the start, then each change
    assert states == [0.0, 1.0, 0.0, 1.0]
    assert times[0] is None
    assert (times[2] - times[1]).total_seconds() == pytest.approx(1.0, abs=0.01)
    assert times[1] < before
    # Each is the wall clock at the read, less how long before it the kernel saw the change: the
    # played clock moved 30 s and the wall clock didn't, and both were 1 s before their read
    assert (times[3] - times[2]).total_seconds() == pytest.approx(0.0, abs=0.05)
    # A switch with its own resistor, on at high
    context = FakeContext()
    plain = create(gpio_switch.GpioSwitch, {"pin": "GPIO6", "pull": "none", "on_level": "high", "debounce": 0}, context)
    plain.setup()
    taken = context.bus.inputs["GPIO6"]
    assert (taken.pull, taken.active_low, taken.debounce) == ("none", False, None)


def test_a_total_that_isnt_recorded_isnt_saved(monkeypatch):
    # The total is off, as it is unless it's turned on: nothing is written to the database for it
    context, clock = FakeContext(measurements={0: object()}, state={"total": 7.0}), Clock()
    counter = create(pulse_counter.PulseCounter, {"pin": "GPIO5", "every": 10}, context)
    run(counter, context, clock, [(10.0, pulses(1, 1001.0, 3)), (61.0, [])], monkeypatch, pulse_counter)
    counter.teardown()
    assert context.state == {"total": 7.0} and counter.total == 3.0
