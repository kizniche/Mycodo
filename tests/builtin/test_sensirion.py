"""Sensirion's sensors, with answers worked out from their datasheets."""

import pytest

from mycodo.builtin.inputs import _sensirion, scd4x, sht3x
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


READY, NOT_READY = words(0x8006), words(0x8000)
# What an SCD4x has in its memory when it's new: an offset of 4 °C, at sea level, calibrating itself
NEW = [words(1498), words(0), words(1)]


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(scd4x.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(scd4x.time, "sleep", lambda seconds: waited.append(seconds))
    waited.clear()
    return now


# The times the SCD4x was given for its commands
waited: list[float] = []


def an_scd4x(memory=NEW, **options):
    context = FakeContext()
    sensor = context.bus.device(0x62)
    sensor.replies = list(memory)
    module = create(scd4x.SCD4x, options, context)
    module.setup()
    return context, sensor, module


def test_the_scd4xs_commands_are_the_datasheets_examples():
    assert _sensirion.command(0x2427, 1950) == bytes.fromhex("2427079e09")
    assert _sensirion.command(0x241D, round(5.4 * 65535 / 175)) == bytes.fromhex("241d07e648")
    assert _sensirion.command(0x362F, 480) == bytes.fromhex("362f01e0b4")


def test_the_scd4xs_settings_are_only_written_when_theyre_different(clock):
    begin, asked = ["3f86", "3646"], ["2318", "2322", "2313"]
    _, sensor, _ = an_scd4x(self_calibration_enabled=True)
    assert [sent.hex() for sent in sensor.written] == [*begin, *asked, "21b1"]

    _, sensor, _ = an_scd4x(temperature_offset=5.4, altitude=1950)
    assert [sent.hex() for sent in sensor.written] == [
        *begin,
        *["2318", "241d07e648", "2322", "2427079e09", "2313", "2416000081"],
        *["3615", "21b1"],
    ]
    _, sensor, _ = an_scd4x(altitude=1950, persist_settings=False)
    sent = [one.hex() for one in sensor.written]
    assert "2427079e09" in sent and "3615" not in sent and sent[-1] == "21b1"


def test_the_scd4x_reads_co2_temperature_and_humidity(clock):
    context, sensor, module = an_scd4x()
    sensor.written.clear()
    # The datasheet's example: 500 ppm, 25 °C and 37 %. It has a misprint: the first checksum is 0x33, not 0x7b
    sensor.replies = [NOT_READY, READY, bytes.fromhex("01f4336667a25eb93c")]
    values = module.measure()
    assert [sent.hex() for sent in sensor.written] == ["e4b8", "e4b8", "ec05"]
    assert values[0] == 500
    assert values[1] == pytest.approx(25, abs=0.01) and values[2] == pytest.approx(37, abs=0.01)
    assert values[3] == pytest.approx(9.3, abs=0.2) and values[4] == pytest.approx(1996, abs=15)
    module.teardown()
    assert sensor.written[-1].hex() == "3f86"


def test_the_scd4x_gets_its_time_also_while_the_device_is_stopped(clock):
    """The daemon's sleep() returns at once then, and the next setup() would find a sensor that doesn't answer."""
    context, sensor, module = an_scd4x()
    context.stopping = True
    context.slept.clear()
    waited.clear()
    module.teardown()
    assert waited == [0.5] and context.slept == []


def test_an_scd4x_that_lost_its_power_is_started_again(clock):
    context, sensor, module = an_scd4x()
    sensor.written.clear()
    sensor.replies = [NOT_READY] * 20 + NEW
    with pytest.raises(ModuleError, match="no value for 10 seconds.*started again"):
        module.measure()
    assert sensor.written[-1].hex() == "21b1"
    context.stopping = True
    sensor.replies = [NOT_READY]
    with pytest.raises(ModuleError, match="was stopped"):
        module.measure()


def test_the_scd4x_is_calibrated_once_it_has_measured_for_three_minutes(clock):
    context, sensor, module = an_scd4x()
    clock[0] += 100
    with pytest.raises(ModuleError, match="Try again in 81 seconds"):
        module.co2_calibration(480)
    clock[0] += 80
    sensor.written.clear()
    # The datasheet's example: a correction of -50 ppm
    sensor.replies = [bytes.fromhex("7fce7b")]
    assert module.co2_calibration(480) == "Calibrated to 480 ppm: a correction of -50 ppm"
    assert [sent.hex() for sent in sensor.written] == ["3f86", "362f01e0b4", "21b1"]
    # It measures again whatever happens, and the three minutes begin anew
    for reply, says in ((words(0xFFFF), "couldn't calibrate"), (NoAnswer("gone"), "gone")):
        with pytest.raises(ModuleError, match="Try again"):
            module.co2_calibration(480)
        clock[0] += 180
        sensor.replies = [reply]
        with pytest.raises(ModuleError, match=says):
            module.co2_calibration(480)
        assert sensor.written[-1].hex() == "21b1"
