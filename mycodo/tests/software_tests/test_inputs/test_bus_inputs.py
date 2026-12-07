# coding=utf-8
"""
Inputs that read their sensor over I2C or serial and convert the raw data
themselves. A fake bus returns known raw data, and get_measurement() must
return the matching values.

The raw data in each test is worked out from the sensor's datasheet formula for
a chosen reading (written next to it), so a change in how an Input converts
its data shows up here.
"""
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
