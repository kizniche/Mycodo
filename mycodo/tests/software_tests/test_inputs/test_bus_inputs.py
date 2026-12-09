# coding=utf-8
"""
Inputs that read their sensor over I2C or serial and convert the raw data
themselves. A fake bus returns known raw data, and get_measurement() must
return the matching values.

The raw data in each test is worked out from the sensor's datasheet formula for
a chosen reading (written next to it), so a change in how an Input converts
its data shows up here.
"""
import sys
from types import SimpleNamespace

import mock
import pytest

PASSES = {'is_enabled': True}


def make_input(module, fake_libraries, input_dev, channels):
    """An Input with smbus2 and serial faked, set up as if Mycodo had started it."""
    fakes = fake_libraries('smbus2', 'serial')
    sensor = module.InputModule(None, testing=True)
    sensor.input_dev = SimpleNamespace(**input_dev)
    sensor.channels_measurement = {channel: SimpleNamespace(**PASSES) for channel in range(channels)}
    return sensor, fakes['smbus2'].SMBus.return_value, fakes['serial'].Serial.return_value


@pytest.fixture(autouse=True)
def no_sleep():
    """The Inputs wait for their sensors; the fakes answer at once."""
    with mock.patch('time.sleep'):
        yield


def values(measurements):
    return {channel: measurement['value'] for channel, measurement in measurements.items()
            if 'value' in measurement}


def test_bh1750(fake_libraries):
    from mycodo.inputs import bh1750
    sensor, bus, _ = make_input(bh1750, fake_libraries, dict(
        i2c_location='0x23', i2c_bus=1, resolution=1, sensitivity=69), channels=1)
    sensor.initialize()
    # 600 counts in high resolution mode at the default sensitivity = 600 / 1.2 = 500 lx.
    # The sensor sends the high byte first; read_word_data puts the first byte low.
    bus.read_word_data.return_value = 0x5802

    assert values(sensor.get_measurement()) == {0: pytest.approx(500.0)}
    assert bus.write_byte.call_args_list[-1] == mock.call(0x23, 0x20)  # one-time high resolution


def test_sht2x(fake_libraries):
    from mycodo.inputs import sht2x
    sensor, bus, _ = make_input(sht2x, fake_libraries, dict(i2c_location='0x40', i2c_bus=1), channels=4)
    sensor.initialize()
    # Temperature 0x6680: -46.85 + 175.72 * 26240 / 65536 = 23.51 C
    # Humidity 0x7C80 (the datasheet's example): -6 + 125 * 31872 / 65536 = 54.79 %
    bus.read_byte.side_effect = [0x66, 0x80, 0x7C, 0x80]

    result = values(sensor.get_measurement())

    assert result[0] == pytest.approx(23.507, abs=0.001)
    assert result[1] == pytest.approx(54.792, abs=0.001)
    assert result[2] == pytest.approx(13.8, abs=0.2)  # dew point
    assert result[3] == pytest.approx(1309, abs=20)  # vapor pressure deficit, Pa
    assert [c.args for c in bus.write_byte.call_args_list] == [(0x40, 0xF3), (0x40, 0xF5)]


def crc8(data):
    """The DHT20's CRC-8 (polynomial 0x31, start 0xFF), written out from the datasheet."""
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x31) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def test_dht20(fake_libraries):
    from mycodo.inputs import dht20
    sensor, bus, _ = make_input(dht20, fake_libraries, dict(i2c_location='0x38', i2c_bus=1), channels=4)
    bus.read_byte.return_value = 0x18  # calibrated, ready
    sensor.initialize()
    # 20-bit humidity 0x80000 = 50 %, 20-bit temperature 0x66666 = 200 * 0.4 - 50 = 30 C
    data = [0x1C, 0x80, 0x00, 0x06, 0x66, 0x66]
    bus.read_i2c_block_data.return_value = data + [crc8(data)]

    result = values(sensor.get_measurement())

    assert result[0] == pytest.approx(30.0, abs=0.001)
    assert result[1] == pytest.approx(50.0, abs=0.001)
    assert result[2] == pytest.approx(18.4, abs=0.2)  # dew point


def test_dht20_bad_crc_stores_nothing(fake_libraries):
    from mycodo.inputs import dht20
    sensor, bus, _ = make_input(dht20, fake_libraries, dict(i2c_location='0x38', i2c_bus=1), channels=4)
    bus.read_byte.return_value = 0x18
    sensor.initialize()
    data = [0x1C, 0x80, 0x00, 0x06, 0x66, 0x66]
    bus.read_i2c_block_data.return_value = data + [crc8(data) ^ 0xFF]

    assert values(sensor.get_measurement()) == {}


def test_mlx90614(fake_libraries):
    from mycodo.inputs import mlx90614
    sensor, bus, _ = make_input(mlx90614, fake_libraries, dict(i2c_location='0x5a', i2c_bus=1), channels=2)
    sensor.initialize()
    # 0.02 K per count: 14908 = 25.01 C ambient (register 0x06), 15000 = 26.85 C object (0x07)
    bus.read_word_data.side_effect = lambda address, register: {0x06: 14908, 0x07: 15000}[register]

    result = values(sensor.get_measurement())

    assert result == {0: pytest.approx(25.01, abs=0.001), 1: pytest.approx(26.85, abs=0.001)}


def test_chirp(fake_libraries):
    from mycodo.inputs import chirp
    sensor, bus, _ = make_input(chirp, fake_libraries, dict(i2c_location='0x20', i2c_bus=1), channels=3)
    sensor.initialize()
    # Registers come byte-swapped: moisture 400 (reg 0), light 1000 (reg 4), temperature 235 (reg 5)
    bus.read_word_data.side_effect = lambda address, register: {0: 0x9001, 4: 0xE803, 5: 0xEB00}[register]

    result = values(sensor.get_measurement())

    # Light is inverted (more light, lower count): 65535 - 1000
    assert result == {0: pytest.approx(64535.0), 1: 400, 2: pytest.approx(23.5)}


def test_mh_z16_uart(fake_libraries):
    from mycodo.inputs import mh_z16
    sensor, _, serial_port = make_input(mh_z16, fake_libraries, dict(
        interface='UART', uart_location='/dev/ttyS0'), channels=1)
    with mock.patch.object(mh_z16, 'is_device', return_value=True):
        sensor.initialize()
    # Bytes 2 and 3 of the reply are the CO2 concentration: 0x0258 = 600 ppm
    serial_port.read.return_value = bytes([0xFF, 0x86, 0x02, 0x58, 0x00, 0x00, 0x00, 0x00, 0x20])

    assert values(sensor.get_measurement()) == {0: 600}
    serial_port.write.assert_called_once_with(
        bytearray([0xFF, 0x01, 0x86, 0x00, 0x00, 0x00, 0x00, 0x00, 0x79]))


# Inputs whose sensor library is included in mycodo/devices. The library is
# imported again in each test so it picks up that test's fake bus.

def included_library(monkeypatch, name):
    monkeypatch.delitem(sys.modules, f'mycodo.devices.{name}', raising=False)


def test_scd30(fake_libraries, monkeypatch):
    from mycodo.inputs import scd30
    included_library(monkeypatch, 'scd30_i2c')
    sensor, _, _ = make_input(scd30, fake_libraries, dict(i2c_location='0x61', i2c_bus=1), channels=5)
    sensor.enable_self_calibration = True
    i2c_msg = sys.modules['smbus2'].i2c_msg
    sensor.initialize()
    # Each word is followed by its CRC-8 (the datasheet's example: 0xBEEF -> 0x92).
    # CO2 450.5 ppm, 23.25 C and 45.5 % as big-endian IEEE floats, two words each.
    words = [0x43E1, 0x4000, 0x41BA, 0x0000, 0x4236, 0x0000]
    i2c_msg.read.side_effect = [
        [0x00, 0x01, crc8([0x00, 0x01])],  # data ready
        [byte for word in words for byte in (word >> 8, word & 0xFF, crc8([word >> 8, word & 0xFF]))]]

    result = values(sensor.get_measurement())

    assert crc8([0xBE, 0xEF]) == 0x92
    assert result[0] == pytest.approx(450.5)
    assert result[1] == pytest.approx(23.25)
    assert result[2] == pytest.approx(45.5)
    assert result[3] == pytest.approx(10.8, abs=0.1)  # dew point
    assert [c.args for c in i2c_msg.write.call_args_list] == [
        (0x61, [0x53, 0x06, 0x00, 0x01, crc8([0x00, 0x01])]),  # self-calibration on
        (0x61, [0x02, 0x02]),  # data ready?
        (0x61, [0x03, 0x00])]  # read measurement


def test_mcp9808(fake_libraries, monkeypatch):
    from mycodo.inputs import mcp9808
    included_library(monkeypatch, 'adafruit_mcp9808')
    i2c = fake_libraries('Adafruit_GPIO.I2C')['Adafruit_GPIO.I2C']
    sensor, _, _ = make_input(mcp9808, fake_libraries, dict(i2c_location='0x18', i2c_bus=1), channels=1)
    device = i2c.get_i2c_device.return_value
    # Manufacturer 0x0054, device 0x0400; ambient 0x0195 = 405 / 16 = 25.3125 C
    device.readU16BE.side_effect = lambda register: {0x06: 0x0054, 0x07: 0x0400, 0x05: 0x0195}[register]
    sensor.initialize()

    assert values(sensor.get_measurement()) == {0: pytest.approx(25.3125)}
    i2c.get_i2c_device.assert_called_once_with(0x18, busnum=1)
    # Below zero: 0x1F70 has the sign bit set, 0xF70 / 16 - 256 = -9 C
    device.readU16BE.side_effect = lambda register: 0x1F70
    assert values(sensor.get_measurement()) == {0: pytest.approx(-9.0)}


def test_max31855(fake_libraries, monkeypatch):
    from mycodo.inputs import max31855
    included_library(monkeypatch, 'adafruit_max31855')
    fakes = fake_libraries('Adafruit_GPIO.SPI')
    sensor, _, _ = make_input(max31855, fake_libraries, dict(pin_clock=11, pin_cs=8, pin_miso=9), channels=2)
    sensor.initialize()
    spi = fakes['Adafruit_GPIO.SPI'].BitBang.return_value
    # Thermocouple 100 C = 400 (0.25 C steps) in bits 31-18, cold junction 25 C = 400 (0.0625 C steps) in bits 15-4
    spi.read.return_value = [0x06, 0x40, 0x19, 0x00]

    assert values(sensor.get_measurement()) == {0: pytest.approx(100.0), 1: pytest.approx(25.0)}
    gpio = fakes['Adafruit_GPIO'].get_platform_gpio.return_value
    fakes['Adafruit_GPIO.SPI'].BitBang.assert_called_once_with(gpio, 11, None, 9, 8)
    # Below zero: -250 C = 16384 - 1000 and -0.0625 C = 4096 - 1, two's complement
    spi.read.return_value = [0xF0, 0x60, 0xFF, 0xF0]
    assert values(sensor.get_measurement()) == {0: pytest.approx(-250.0), 1: pytest.approx(-0.0625)}


def test_amg8833(fake_libraries, monkeypatch):
    from mycodo.inputs import amg8833
    included_library(monkeypatch, 'adafruit_amg88xx')
    i2c = fake_libraries('Adafruit_GPIO.I2C', 'Adafruit_bitfield')['Adafruit_GPIO.I2C']
    sensor, _, _ = make_input(amg8833, fake_libraries, dict(i2c_location='0x69', i2c_bus=1), channels=64)
    sensor.initialize()
    # Pixels are 12-bit two's complement in 0.25 C steps, two registers each from 0x80:
    # pixel n reads n * 4 (n C), except the last, 0xFF8 = -8 = -2 C
    raw = [n * 4 for n in range(63)] + [0xFF8]
    i2c.get_i2c_device.return_value.readU16.side_effect = lambda register: raw[(register - 0x80) // 2]

    result = values(sensor.get_measurement())

    i2c.get_i2c_device.assert_called_once_with(0x69, busnum=1)
    assert result == {n: pytest.approx(float(n)) for n in range(63)} | {63: pytest.approx(-2.0)}
