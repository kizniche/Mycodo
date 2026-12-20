"""The sensor modules that come with Mycodo, against the bytes their sensors send."""

import pytest

from mycodo.builtin.inputs import htu21d, tmp006
from mycodo.module import ModuleError, NoAnswer, SetupError
from mycodo.module.testing import FakeContext, create


def a_tmp006(context, config=b"\x78\x80", voltage=-100, die=0x0BA4):
    """A TMP006 at 0x40 with a value ready: the die at 23.28 °C, as one read on a Raspberry Pi."""
    sensor = context.bus.device(0x40)
    sensor.registers = {
        0xFE: b"\x54\x49",
        0xFF: b"\x00\x67",
        0x02: config,
        0x01: die.to_bytes(2, "big", signed=True),
        0x00: voltage.to_bytes(2, "big", signed=True),
    }
    return sensor


def test_the_tmp006_reads_the_object_and_its_own_temperature():
    context = FakeContext()
    sensor = a_tmp006(context)
    module = create(tmp006.TMP006, {}, context)
    module.setup()
    # Switched on, averaging 16 samples: the configuration register, most significant byte first
    assert sensor.written[-1] == b"\x02\x78\x00"
    values = module.measure()
    assert values[1] == pytest.approx(23.28125)
    # What Adafruit's TMP006 library works out from the same two registers is 25.1752. It adds
    # 273.14 where this adds 273.15 to get to kelvin, which is the small difference.
    assert values[0] == pytest.approx(25.1752, abs=0.02)


@pytest.mark.parametrize("voltage, expected", [(-200, 22.8417), (0, 27.4561), (150, 30.7848)])
def test_the_object_temperature_follows_the_voltage(voltage, expected):
    assert tmp006.object_temperature(voltage * 156.25e-9, 23.28125) == pytest.approx(expected, abs=0.02)


def test_fewer_samples_and_another_address():
    context = FakeContext()
    context.bus.device(0x44, bus=3).registers = {0xFE: b"\x54\x49", 0xFF: b"\x00\x67"}
    module = create(tmp006.TMP006, {"i2c": {"address": "0x44", "bus": 3}, "samples": 4}, context)
    module.setup()
    # Bus 3, not the usual 1: the module takes whichever bus its option names
    assert context.bus.devices[(3, 0x44)].written[-1] == b"\x02\x74\x00"


def test_something_else_at_the_address_isnt_taken_for_a_tmp006():
    context = FakeContext()
    context.bus.device(0x40).registers = {0xFE: b"\x00\x00", 0xFF: b"\x10\x50"}
    with pytest.raises(SetupError, match="The device at 0x40 on I2C bus 1 isn't a TMP006: it says it's 0000:1050"):
        create(tmp006.TMP006, {}, context).setup()


def test_the_tmp006_is_waited_for_until_it_has_a_value():
    context = FakeContext()
    sensor = a_tmp006(context, config=b"\x78\x00")
    module = create(tmp006.TMP006, {"samples": 1}, context)
    module.setup()
    with pytest.raises(ModuleError, match="The TMP006 had no value ready after 1.25 seconds"):
        module.measure()
    assert sum(context.slept) == pytest.approx(1.3)
    context.stopping = True
    with pytest.raises(ModuleError, match="The device was stopped while the TMP006 was measuring"):
        module.measure()
    context.stopping = False
    sensor.registers[0x02] = b"\x78\x80"
    assert set(module.measure()) == {0, 1}


def test_the_htu21d_checksum_is_the_datasheets():
    # The three examples in the datasheet
    assert htu21d.crc8(b"\xdc") == 0x79
    assert htu21d.crc8(b"\x68\x3a") == 0x7C
    assert htu21d.crc8(b"\x4e\x85") == 0x6B


def with_checksum(value):
    data = value.to_bytes(2, "big")
    return data + bytes([htu21d.crc8(data)])


def test_the_htu21d_reads_temperature_and_humidity():
    context = FakeContext()
    sensor = context.bus.device(0x40)
    module = create(htu21d.HTU21D, {}, context)
    module.setup()
    assert sensor.written == [b"\xfe"] and context.slept == [0.015]
    # The datasheet's own examples: 0x683A is 24.7 °C and 0x4E85 is 32.3 % (before the correction
    # for temperature). The sensor doesn't answer while it still measures.
    sensor.replies = [NoAnswer("busy"), with_checksum(0x683A), with_checksum(0x4E85)]
    values = module.measure()
    assert sensor.written[1:] == [b"\xf3", b"\xf5"]
    assert values[0] == pytest.approx(24.69, abs=0.01)
    assert values[1] == pytest.approx(32.33 + (25 - 24.69) * -0.15, abs=0.01)
    assert values[2] == pytest.approx(7.0, abs=0.2) and values[3] == pytest.approx(2104, abs=15)


def test_a_damaged_answer_from_the_htu21d_isnt_a_value():
    context = FakeContext()
    sensor = context.bus.device(0x40)
    module = create(htu21d.HTU21D, {}, context)
    module.setup()
    sensor.replies = [b"\x68\x3a\x00"]
    with pytest.raises(ModuleError, match="isn't a value .* and that the device there is an HTU21D"):
        module.measure()
    # Three zeros pass the checksum, and are what a line that's stuck low reads as
    sensor.replies = [b"\x00\x00\x00"]
    with pytest.raises(ModuleError, match="isn't a value"):
        module.measure()
    # One that never finishes
    sensor.replies = [NoAnswer("busy")] * 10
    with pytest.raises(ModuleError, match="didn't finish its measurement"):
        module.measure()
    # And one that isn't there at all is said as that
    sensor.write = lambda data: (_ for _ in ()).throw(NoAnswer("Nothing answers at 0x40 on I2C bus 1"))
    with pytest.raises(NoAnswer, match="Nothing answers at 0x40"):
        module.measure()


def test_humidity_outside_0_to_100_has_no_dew_point():
    context = FakeContext()
    sensor = context.bus.device(0x40)
    module = create(htu21d.HTU21D, {}, context)
    module.setup()
    # The sensor's range goes a little past both ends
    sensor.replies = [with_checksum(0x683A), with_checksum(0xFFFC)]
    values = module.measure()
    assert values[1] > 100 and set(values) == {0, 1}
