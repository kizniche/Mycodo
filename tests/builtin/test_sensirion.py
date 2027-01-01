"""Sensirion's sensors, with answers worked out from their datasheets."""

import pytest

from mycodo.builtin.inputs import _sensirion, sht3x
from mycodo.module import ModuleError, NoAnswer
from mycodo.module.testing import FakeContext, create


def words(*values):
    """An answer: each value with its checksum."""
    return b"".join(value.to_bytes(2, "big") + bytes([_sensirion.crc8(value.to_bytes(2, "big"))]) for value in values)


def an_sht3x(address=0x44, **options):
    context = FakeContext()
    sensor = context.bus.device(address)
    module = create(sht3x.SHT3x, {"i2c": {"address": f"0x{address:x}"}, **options}, context)
    module.setup()
    return context, sensor, module


def test_the_checksum_is_the_datasheets():
    assert _sensirion.crc8(b"\xbe\xef") == 0x92
    assert _sensirion.command(0x2400) == b"\x24\x00"
    assert _sensirion.command(0x2400, 0xBEEF) == b"\x24\x00\xbe\xef\x92"


def test_the_sht3x_reads_temperature_and_humidity():
    context, sensor, module = an_sht3x(0x45)
    assert sensor.written == [b"\x30\xa2"]
    # Busy for a moment, then 25 °C and 50 %
    sensor.replies = [NoAnswer("busy"), words(26214, 32768)]
    values = module.measure()
    assert sensor.written[1:] == [b"\x24\x00"]
    assert values[0] == pytest.approx(25.0, abs=0.01) and values[1] == pytest.approx(50.0, abs=0.01)
    assert values[2] == pytest.approx(13.9, abs=0.1) and values[3] == pytest.approx(1584, abs=10)
    # Its lowest and highest, where there's no dew point without humidity
    sensor.replies = [words(0, 0), words(65535, 65535)]
    assert module.measure() == {0: -45.0, 1: 0.0}
    values = module.measure()
    assert (values[0], values[1]) == (130.0, 100.0)


def test_an_answer_from_the_sht3x_that_isnt_one():
    context, sensor, module = an_sht3x()
    damaged = bytearray(words(26214, 32768))
    damaged[3] ^= 1
    # Three zeros, as from a line that's stuck low, don't pass this checksum
    for answer in (bytes(damaged), bytes(6), b"\xff" * 6):
        sensor.replies = [answer]
        with pytest.raises(ModuleError, match="isn't a value .* the device there is an SHT3x"):
            module.measure()
    sensor.replies = [NoAnswer("busy")] * 10
    with pytest.raises(ModuleError, match="didn't finish its measurement"):
        module.measure()


def test_the_sht3xs_heater_every_few_measurements():
    context, sensor, module = an_sht3x(heater=True, heater_seconds=2.5, heater_measurements=3)
    sensor.replies = [words(26214, 32768)] * 6
    on, off = b"\x30\x6d", b"\x30\x66"
    for count in range(1, 7):
        sensor.written.clear()
        context.slept.clear()
        module.measure()
        # After the measurement, and off again before the next
        assert sensor.written == [b"\x24\x00", *([on, off] if count % 3 == 0 else [])]
        assert (2.5 in context.slept) == (count % 3 == 0)


def test_the_sht3xs_heater_stays_off_and_is_turned_off_whatever_happens(monkeypatch):
    context, sensor, module = an_sht3x()
    sensor.replies = [words(26214, 32768)] * 20
    for _ in range(20):
        module.measure()
    assert b"\x30\x6d" not in sensor.written

    context, sensor, module = an_sht3x(heater=True, heater_seconds=5, heater_measurements=1)
    sensor.replies = [words(26214, 32768)]
    wait = module.sleep
    monkeypatch.setattr(module, "sleep", lambda seconds: 1 / 0 if seconds == 5 else wait(seconds))
    with pytest.raises(ZeroDivisionError):
        module.measure()
    assert sensor.written[-1] == b"\x30\x66"
