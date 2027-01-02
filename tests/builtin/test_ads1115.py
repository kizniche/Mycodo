"""The ADS1115, played by its two registers as the datasheet describes them."""

import contextlib

import pytest

from mycodo.builtin.inputs import ads1115
from mycodo.module import ModuleError, NoAnswer
from mycodo.module.testing import FakeContext, create


def an_adc(pins, recorded=(0, 1, 2, 3), **options):
    """An ADS1115 whose pins read these values, one after another. Returns what it was told, too."""
    context = FakeContext(measurements=dict.fromkeys(recorded))
    adc = context.bus.device(0x48)
    adc.registers = {0x01: b"\x85\x83"}
    told = []

    def write_register(register, data):
        assert register == 0x01
        told.append(bytes(data).hex())
        adc.registers[0x01] = bytes(data)
        pin = (data[0] >> 4 & 0b111) - 4
        adc.registers[0x00] = pins[pin].pop(0).to_bytes(2, "big", signed=True)

    adc.write_register = write_register
    module = create(ads1115.ADS1115, options, context)
    module.setup()
    return context, adc, module, told


def test_each_pins_voltage():
    context, _, module, told = an_adc([[16384], [-8192], [0], [800]], measurements_for_average=1)
    values = module.measure()
    # At a gain of 1, a step is 0.125 mV
    assert values == {0: 2.048, 1: -1.024, 2: 0.0, 3: pytest.approx(0.1)}
    # Once, against ground, ±4.096 V, 128 a second, without the alert pin
    assert told == ["c383", "d383", "e383", "f383"]
    assert context.slept == [0.009] * 4


@pytest.mark.parametrize(
    ("gain", "told", "volts"),
    [
        (0, "c183", 3.072),
        (1, "c383", 2.048),
        (2, "c583", 1.024),
        (4, "c783", 0.512),
        (8, "c983", 0.256),
        (16, "cb83", 0.128),
    ],
)
def test_the_gains(gain, told, volts):
    _, _, module, sent = an_adc([[16384]], recorded=[0], adc_gain=gain, measurements_for_average=1)
    assert module.measure() == {0: volts} and sent == [told]


def test_an_average_of_the_recorded_channels_only():
    _, _, module, told = an_adc([[], [], [8000, 8010, 8020, 8030, 8040], []], recorded=[2])
    assert module.measure() == {2: pytest.approx(8020 * 0.000125)}
    assert told == ["e383"] * 5


def test_a_voltage_beyond_the_range_is_said(monkeypatch):
    _, _, module, _ = an_adc([[32767, 100], [5, 5], [-32768, 5], [5, 5]], measurements_for_average=1)
    said = []
    monkeypatch.setattr(module, "problem", said.append)
    assert module.measure()[0] == pytest.approx(4.096, abs=0.001)
    module.measure()
    assert said == ["The voltage is beyond ±4.096 V on channel 0, 2. Choose a Gain with a larger range", ""]


def test_an_adc_that_isnt_there_or_never_finishes():
    context = FakeContext(measurements={0: None})
    context.bus.device(0x48).replies = [NoAnswer("nothing there")]
    with pytest.raises(ModuleError, match="nothing there"):
        create(ads1115.ADS1115, {}, context).setup()
    _, adc, module, _ = an_adc([[1]], recorded=[0])
    adc.write_register = lambda register, data: adc.registers.update({0x01: b"\x05\x83"})
    with pytest.raises(ModuleError, match="didn't finish"):
        module.measure()


def test_two_inputs_on_one_adc_take_turns():
    """The chip takes no order while it measures, but its register shows the new one, as the datasheet says."""
    context = FakeContext(measurements={0: None})
    adc = context.bus.device(0x48)
    held, measuring, orders = [0], [None], []

    @contextlib.contextmanager
    def hold():
        held[0] += 1
        yield
        held[0] -= 1

    def write_register(register, data):
        assert held[0], "the other Input could give it an order in between"
        orders.append(data[0] >> 4 & 0b111)
        adc.registers[0x01] = bytes([data[0] & 0x7F, data[1]])
        if measuring[0] is None:
            measuring[0] = orders[-1]

    def read_register(register, count):
        if register == 0x01:
            if measuring[0] is not None:
                adc.registers[0x00] = (measuring[0] * 1000).to_bytes(2, "big")
                adc.registers[0x01] = bytes([adc.registers[0x01][0] | 0x80, adc.registers[0x01][1]])
                measuring[0] = None
        else:
            assert held[0]
        return adc.registers[register]

    adc.registers = {0x01: b"\x85\x83"}
    adc.held, adc.write_register, adc.read_register = hold, write_register, read_register
    module = create(ads1115.ADS1115, {"measurements_for_average": 2}, context)
    module.setup()
    assert module.measure() == {0: pytest.approx(4000 * 0.000125)}
    assert orders == [4, 4] and held == [0]


def test_what_another_program_had_it_measure_is_not_taken():
    _, adc, module, told = an_adc([[100, 300], [], [], []], recorded=[0], measurements_for_average=1)
    ours, others = adc.write_register, [b"\xd3\x83"]

    def write_register(register, data):
        ours(register, data)
        if others:
            adc.registers.update({0x01: others.pop(), 0x00: b"\x7f\x00"})

    adc.write_register = write_register
    assert module.measure() == {0: pytest.approx(300 * 0.000125)} and len(told) == 2
    others[:] = [b"\xd3\x83"] * 5
    adc.write_register = lambda register, data: adc.registers.update({0x01: others.pop()})
    with pytest.raises(ModuleError, match="kept busy"):
        module.measure()
