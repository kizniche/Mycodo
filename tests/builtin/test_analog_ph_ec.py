"""Analog pH and EC probes, whose voltages a test works out as the probes give them at a temperature."""

import pytest

from mycodo.builtin.inputs import _ads1115, analog_ph_ec
from mycodo.module import ModuleError, SetupError
from mycodo.module.testing import FakeContext, create

WATER = "0a0a0a0a-0000-4000-8000-000000000001"


class Tank:
    """A pH and an EC probe in water, each with a board that gives a voltage of its own."""

    def __init__(self, monkeypatch):
        self.ph, self.ec, self.temperature = 7.0, 1413.0, 25.0
        self.beyond = False
        monkeypatch.setattr(_ads1115, "Converter", lambda *given: self)
        self.reach, self.asked = 4.096, []

    def volts(self, channel):
        self.asked.append(channel)
        if channel == 0:
            # 1.6 V at pH 7 at any temperature, and a slope that goes with the absolute one
            return 1.6 - 0.17 * (self.ph - 7) * (self.temperature + 273.15) / 298.15, self.beyond
        # 50 mV when it's dry
        return 0.05 + self.ec * (1 + 0.02 * (self.temperature - 25)) / 6000, self.beyond

    def probes(self, recorded=(0, 1), context=None, **options):
        self.context = context or FakeContext(measurements=dict.fromkeys(recorded))
        module = create(analog_ph_ec.AnalogPHEC, options, self.context)
        module.setup()
        return module


@pytest.fixture
def tank(monkeypatch):
    return Tank(monkeypatch)


def calibrate(tank, module):
    tank.ph, tank.ec = 7.0, 1413.0
    module.calibrate_ph_slot_1(7.0), module.calibrate_ec_slot_1(1413.0)
    tank.ph, tank.ec = 4.0, 12880.0
    module.calibrate_ph_slot_2(4.0), module.calibrate_ec_slot_2(12880.0)


def test_the_typical_values_are_those_of_mycodo_8(monkeypatch):
    volts = {0: 2.032, 1: 2.112}
    tank = Tank(monkeypatch)
    tank.volts = lambda channel: (volts[channel], False)
    module = tank.probes()
    assert module.measure() == {0: pytest.approx(4.0), 1: pytest.approx(12880)}
    volts.update({0: 1.5, 1: 0.232})
    assert module.measure() == {0: pytest.approx(7.0), 1: pytest.approx(1413)}
    # Dry, which would be 2 below 0
    volts[1] = 0.0
    assert module.measure()[1] == 0.0


@pytest.mark.parametrize("calibrated_at", [25.0, 15.0, 30.0])
@pytest.mark.parametrize("measured_at", [25.0, 12.0, 31.0])
def test_calibrated_it_is_right_at_any_temperature(tank, calibrated_at, measured_at):
    module = tank.probes(temperature_comp_meas={"measurement": WATER})
    tank.temperature = tank.context.latest_values[WATER] = calibrated_at
    calibrate(tank, module)
    tank.temperature = tank.context.latest_values[WATER] = measured_at
    for ph, ec in ((5.5, 800.0), (7.0, 2000.0), (8.2, 5000.0)):
        tank.ph, tank.ec = ph, ec
        assert module.measure() == {0: pytest.approx(ph), 1: pytest.approx(ec)}


def test_the_calibration_is_kept_and_can_be_cleared_and_entered(tank):
    module = tank.probes()
    calibrate(tank, module)
    said = module.show_calibration()
    assert said.startswith("pH, slot 1: 1.6 V at pH 7 and 25 °C, slot 2: 2.11 V at pH 4 and 25 °C. EC, slot 1: ")
    assert "at 12880 µS/cm and 25 °C" in said
    # Started anew
    module = tank.probes(context=tank.context)
    assert module.show_calibration() == said and module.measure()[0] == pytest.approx(4.0)
    cleared = module.clear_ph_calibrate_slots()
    assert cleared == "pH: not calibrated, it goes by typical values"
    entered = module.enter_ph_calibration(
        ph_cal_v1=1.6, ph_cal_ph1=7.0, ph_cal_t1=25.0, ph_cal_v2=2.11, ph_cal_ph2=4.0, ph_cal_t2=25.0
    )
    assert said.startswith(entered)
    assert module.show_calibration() == said
    assert module.clear_ec_calibrate_slots() == "EC: not calibrated, it goes by typical values"


@pytest.mark.parametrize("slot", [1, 2])
@pytest.mark.parametrize("neutral", [1.5, 2.5])
@pytest.mark.parametrize("ph", [4.0, 7.0, 10.0])
def test_with_one_solution_the_typical_slope_goes_through_it(tank, slot, neutral, ph):
    volts = [neutral + (7 - ph) * 0.1773]
    tank.volts = lambda channel: (volts[0], False)
    module = tank.probes()
    said = getattr(module, f"calibrate_ph_slot_{slot}")(ph)
    assert f"slot {3 - slot}: not calibrated" in said
    assert module.measure()[0] == pytest.approx(ph)
    # A board whose pH 7 is at another voltage than the typical one is right as well, and not the wrong way around
    volts[0] = neutral + (7 - 5.5) * 0.1773
    assert module.measure()[0] == pytest.approx(5.5, abs=0.01)


def test_the_typical_voltage_can_be_the_first_one_that_is_calibrated(tank):
    tank.volts = lambda channel: (2.032, False)
    module = tank.probes()
    module.calibrate_ph_slot_1(7.0)
    assert module.measure()[0] == pytest.approx(7.0)


def test_a_calibration_that_cant_be_right_changes_nothing(tank):
    module = tank.probes()
    calibrate(tank, module)
    before = module.show_calibration()
    with pytest.raises(ModuleError, match="Both slots have the same pH.*clear the slots first"):
        module.calibrate_ph_slot_2(7.0)
    # Still in the first solution, with the second one's pH
    tank.ph = 7.0
    with pytest.raises(ModuleError, match="gives the same voltage in both solutions"):
        module.calibrate_ph_slot_2(4.0)
    tank.beyond = True
    with pytest.raises(ModuleError, match=r"beyond ±4\.096 V on channel 0"):
        module.calibrate_ph_slot_1(7.0)
    assert module.show_calibration() == before


def test_without_a_recent_temperature(tank):
    module = tank.probes(temperature_comp_meas={"measurement": WATER})
    with pytest.raises(ModuleError, match="no recent temperature of the solution"):
        module.calibrate_ec_slot_1(1413.0)
    module.measure()
    assert "It goes by 25 °C until there is" in tank.context.problems[-1]
    tank.context.latest_values[WATER] = 18.5
    module.measure()
    assert tank.context.problems[-1] == ""
    value = module.measure()
    tank.context.latest_values.clear()
    # The last one, so that the values don't jump
    assert module.measure() == value
    assert "It goes by 18.5 °C until there is" in tank.context.problems[-1]


def test_only_the_probe_that_is_there_is_read(tank):
    tank.probes(recorded=[1], adc_channel_ph=3, adc_channel_ec=3).measure()
    assert tank.asked == [3]
    with pytest.raises(SetupError, match="same channel"):
        tank.probes(adc_channel_ph=3, adc_channel_ec=3)


def test_a_voltage_beyond_the_range_is_said(tank):
    module = tank.probes()
    tank.beyond = True
    module.measure()
    assert tank.context.problems[-1].startswith("The voltage is beyond ±4.096 V on channel 0, 1")
