"""What a module file uses: the base classes, the test helpers and the shared calculations."""

import os
from datetime import UTC, datetime

import pytest

from mycodo.builtin.inputs import system_cpu_load
from mycodo.module import Answer, Change, ModuleError, calc
from mycodo.module.testing import FakeContext, create
from mycodo.registry import InvalidOptions, load_file
from mycodo.units import Units

from ..conftest import NOTIFY, REGULATOR, SENSOR

MEASUREMENT = "0b0e7a52-5f3b-4d5a-9d0e-3f5f3d1c2a10"
CHANNEL = "7c9f2f64-1f0a-4a0b-8c0d-2e4f6a8b0c1d"


def test_the_built_in_cpu_load_input(monkeypatch):
    monkeypatch.setattr(os, "getloadavg", lambda: (0.5, 0.25, 0.1), raising=False)
    module = create(system_cpu_load.SystemCpuLoad)
    assert module.measure() == {0: 0.5, 1: 0.25, 2: 0.1}


def loaded(write_module, text):
    return load_file(write_module(text), Units()).cls


def test_a_module_reads_its_options(write_module):
    sensor = create(loaded(write_module, SENSOR), {"offset": 2.5, "city": "Austin"})
    assert sensor.measure() == {0: 72.5, 1: 50.0}
    assert (sensor.options.i2c.address, sensor.options.city) == ("0x76", "Austin")
    with pytest.raises(InvalidOptions, match="offset"):
        create(loaded(write_module, SENSOR), {"offset": 50})


def test_a_function_reads_values_switches_outputs_and_runs_its_actions(write_module):
    context = FakeContext(latest={MEASUREMENT: 18.0})
    regulator = create(
        loaded(write_module, REGULATOR),
        {"measurement": {"measurement": MEASUREMENT}, "setpoint": 20, "raise_output": {"channel": CHANNEL}},
        context,
    )
    regulator.run()
    assert context.outputs.calls == [("set", CHANNEL, "on", None, 10)]
    assert context.outputs.state(regulator.options.raise_output) == "on"
    assert context.actions_run == [{"value": 18.0}]
    # Warm enough: nothing more happens
    context.latest_values[MEASUREMENT] = 22.0
    regulator.run()
    assert len(context.outputs.calls) == 1


def test_what_a_function_says_and_asks_for_is_recorded(write_module):
    context = FakeContext(latest={MEASUREMENT: 18.0})
    regulator = create(
        loaded(write_module, REGULATOR),
        {"measurement": {"measurement": MEASUREMENT}, "setpoint": 20, "raise_output": {"channel": CHANNEL}},
        context,
    )
    reading = regulator.reading(regulator.options.measurement)
    assert (reading.value, reading.age) == (18.0, 0.0) and regulator.reading(CHANNEL) is None
    regulator.run_state["step"] = 2
    regulator.show("18 °C")
    regulator.waiting("No level yet")
    regulator.run_again(30)
    assert (context.run_state, context.shown, context.waits, context.again) == (
        {"step": 2},
        "18 °C",
        "No level yet",
        30,
    )
    output = regulator.options.raise_output
    assert regulator.outputs.set(output, "on").done
    context.outputs.answer = Answer("waiting", "It's kept off")
    answer = regulator.outputs.keep_off(output, "the tank is empty")
    assert not answer.done and answer.why == "It's kept off" and context.outputs.state(output) == "off"
    regulator.outputs.free(output)
    regulator.outputs.release(output)
    assert context.outputs.calls[1:] == [
        ("keep_off", CHANNEL, "the tank is empty"),
        ("free", CHANNEL),
        ("release", CHANNEL),
    ]
    change = Change("channel", CHANNEL, "on", datetime.now(UTC))
    assert change.of(output) and change.of(CHANNEL) and not change.of(regulator.options.measurement)
    assert not change.of(None)


def test_an_action_reports_what_it_did(write_module):
    context = FakeContext()
    switch = create(loaded(write_module, NOTIFY), {"channel": {"channel": CHANNEL}}, context)
    assert switch.run({}) == "Switched on"
    assert context.outputs.calls == [("set", CHANNEL, "on", None, None)]


def test_what_a_module_stores_saves_and_sleeps_is_recorded(write_module):
    context = FakeContext(
        state={"total": 5},
        history={MEASUREMENT: [(datetime(2026, 12, 1, hour, tzinfo=UTC), float(hour)) for hour in range(6)]},
    )
    sensor = create(loaded(write_module, SENSOR), {}, context)
    sensor.state["total"] += 1
    sensor.store({0: 70.0}, datetime(2026, 12, 1, tzinfo=UTC))
    sensor.sleep(30)
    sensor.log.info("measured")
    assert context.state == {"total": 6}
    assert context.stored == [({0: 70.0}, datetime(2026, 12, 1, tzinfo=UTC))]
    # A time without its time zone is refused in a test as it is by the daemon
    with pytest.raises(ModuleError, match="needs a time zone"):
        sensor.store({0: 70.0}, datetime(2026, 12, 1))
    assert context.slept == [30]
    assert sensor.stopping is False
    since, until = datetime(2026, 12, 1, 2, tzinfo=UTC), datetime(2026, 12, 1, 4, tzinfo=UTC)
    assert [value for _, value in sensor.history(MEASUREMENT, since, until)] == [2.0, 3.0]
    assert sensor.units.convert(212, "fahrenheit", "celsius") == 100
    assert sensor.calc.dewpoint(20, 50) == pytest.approx(9.26, abs=0.01)


def test_create_says_what_is_wrong_with_a_declaration(write_module):
    broken = loaded(write_module, SENSOR)
    import sys

    sys.modules[broken.__module__].MODULE = {"kind": "input", "id": "x", "name": "X", "measurements": []}
    with pytest.raises(AssertionError, match="measurements"):
        create(broken)


def test_calculations():
    assert calc.dewpoint(25, 100) == pytest.approx(25, abs=0.01)
    assert calc.dewpoint(-10, 60) == pytest.approx(-15.8, abs=0.3)
    assert calc.saturated_vapor_pressure(20) == pytest.approx(2338, rel=0.01)
    assert calc.vapor_pressure_deficit(20, 100) == 0
    assert calc.vapor_pressure_deficit(25, 60) == pytest.approx(1267, rel=0.01)
    with pytest.raises(ValueError, match="above 0"):
        calc.dewpoint(20, 0)


DIMMER = """
from mycodo.module import Output, PwmNotSetUp, SetupError

MODULE = {
    "kind": "output",
    "id": "dimmer",
    "name": "Dimmer",
    "channels": [{"channel": 0, "type": "pwm"}, {"channel": 1, "type": "on_off"}],
    "options": [
        {"id": "pin", "type": "gpio_pin", "label": "Light", "can": "pwm", "required": True},
        {"id": "relay", "type": "gpio_pin", "label": "Relay"},
        {"id": "button", "type": "gpio_pin", "label": "Button"},
        {"id": "frequency", "type": "number", "label": "Frequency", "default": 1000, "unit": "hertz"},
    ],
}


class Dimmer(Output):
    def setup(self):
        try:
            self.light = self.bus.pwm()
        except PwmNotSetUp as error:
            raise SetupError(str(error)) from None
        self.relay = self.bus.output_pin(self.options.relay, active_low=True)
        self.button = self.bus.input_pin(self.options.button, pull="up", debounce=0.02, edges=True)

    def set(self, channel, state=None, amount=None, duration=None):
        if channel == 0:
            self.light.set(amount or 0, self.options.frequency)
        else:
            self.relay.set(state == "on")

    def presses(self):
        return sum(1 for edge in self.button.edges(0) if not edge.rising)
"""


def test_a_modules_pins_are_played_without_hardware(write_module):
    from mycodo.module import PinInUse, SetupError

    cls = loaded(write_module, DIMMER)
    context = FakeContext()
    module = create(cls, {"pin": "GPIO18", "relay": "GPIO17", "button": "GPIO5"}, context)
    module.setup()
    # What the module asked for, as it asked
    relay, light, button = context.bus.outputs["GPIO17"], context.bus.pwms["GPIO18"], context.bus.inputs["GPIO5"]
    assert (relay.active_low, relay.is_on) == (True, False) and (button.pull, button.debounce) == ("up", 0.02)
    module.set(0, amount=40)
    module.set(1, state="on")
    module.set(1, state="off")
    assert (light.duty, light.frequency, light.sets) == (40.0, 1000.0, [(40.0, 1000.0)])
    assert relay.switched == [True, False] and relay.value is False
    # A test plays the button: pressed pulls the pin low
    button.play(rising=False, seconds=10.0)
    button.play(rising=True, seconds=10.2)
    assert module.presses() == 1 and module.presses() == 0 and button.read() is True
    assert button.watched
    # A pin a device takes twice, and PWM the system doesn't have for a pin, are said as the daemon says them
    with pytest.raises(PinInUse, match="GPIO17 is taken twice"):
        context.bus.output_pin("GPIO17")
    context = FakeContext()
    context.bus.pwm_missing.add("GPIO18")
    module = create(cls, {"pin": "GPIO18"}, context)
    with pytest.raises(SetupError, match="PWM isn't set up for GPIO18. Run: sudo mycodo-admin hardware pwm GPIO18"):
        module.setup()
