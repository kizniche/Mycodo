"""The output modules that come with Mycodo, against played pins."""

import pytest

from mycodo.builtin.outputs import gpio_on_off, gpio_pwm
from mycodo.module import ModuleError, PinInUse
from mycodo.module.testing import FakeContext, create
from mycodo.registry import InvalidOptions, Registry


def test_they_load_with_the_other_modules_that_come_with_mycodo():
    registry = Registry.with_builtin()
    assert registry.problems == {}
    assert sorted(module.id for module in registry.all("output")) == [
        "gpio_on_off",
        "gpio_pwm",
        "kasa_plug",
        "kasa_strip_2",
        "kasa_strip_3",
        "kasa_strip_6",
        "linked_outputs",
        "mqtt_duty_cycle",
        "mqtt_on_off",
        "mqtt_value",
        "pump_atlas_ezo_pmp",
    ]
    on_off, pwm = registry.find("output", "gpio_on_off"), registry.find("output", "gpio_pwm")
    assert [channel["type"] for channel in on_off.declaration["channels"]] == ["on_off"]
    assert [channel["type"] for channel in pwm.declaration["channels"]] == ["pwm"]
    # The pin of the PWM one is chosen among the pins that have PWM
    assert pwm.options[0]["can"] == "pwm" and "can" not in on_off.options[0]


def test_a_pin_is_switched_on_and_off():
    context = FakeContext()
    relay = create(gpio_on_off.GpioOnOff, {"pin": "GPIO17"}, context)
    relay.setup()
    pin = context.bus.outputs["GPIO17"]
    # Taken as it is, on at high
    assert (pin.active_low, pin.switched) == (False, [])
    relay.set(0, "on")
    assert relay.get(0) is True
    relay.set(0, "off", duration=None)
    assert pin.switched == [True, False] and relay.get(0) is False
    # A relay board that switches on at low: the module still says on and off
    context = FakeContext()
    board = create(gpio_on_off.GpioOnOff, {"pin": "GPIO27", "on_level": "low"}, context)
    board.setup()
    assert context.bus.outputs["GPIO27"].active_low is True
    board.set(0, "on")
    assert context.bus.outputs["GPIO27"].is_on is True
    with pytest.raises(InvalidOptions):
        create(gpio_on_off.GpioOnOff, {"pin": "GPIO17", "on_level": "sideways"})
    # Without a pin there's nothing to set up
    with pytest.raises(ModuleError, match="A pin needs an option of type gpio_pin with a pin chosen"):
        create(gpio_on_off.GpioOnOff, {}).setup()
    with pytest.raises(PinInUse):
        relay.setup()


def test_a_pin_gets_a_duty_cycle():
    context = FakeContext()
    fan = create(gpio_pwm.GpioPwm, {"pin": "GPIO18", "frequency": 25000}, context)
    fan.setup()
    pwm = context.bus.pwms["GPIO18"]
    fan.set(0, "on", amount=40)
    fan.set(0, "off", amount=0)
    assert pwm.sets == [(40.0, 25000.0), (0.0, 25000.0)]
    # A load that's fully on while the pin is low
    context = FakeContext()
    light = create(gpio_pwm.GpioPwm, {"pin": "GPIO12", "invert": True}, context)
    light.setup()
    light.set(0, "on", amount=25)
    light.set(0, "off")
    assert context.bus.pwms["GPIO12"].sets == [(75.0, 1000.0), (100.0, 1000.0)]
    # PWM the system doesn't have for the pin: what to run is the device's message
    context = FakeContext()
    context.bus.pwm_missing.add("GPIO5")
    with pytest.raises(ModuleError, match="PWM isn't set up for GPIO5. Run: sudo mycodo-admin hardware pwm GPIO5"):
        create(gpio_pwm.GpioPwm, {"pin": "GPIO5"}, context).setup()
    for wrong in ({"pin": "GPIO5", "frequency": 0}, {"pin": "GPIO5", "frequency": 2_000_000}):
        with pytest.raises(InvalidOptions):
            create(gpio_pwm.GpioPwm, wrong)
