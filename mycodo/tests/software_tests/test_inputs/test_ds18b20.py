# coding=utf-8
"""Tests for the DS18B20 Input, with the w1thermsensor library faked."""
import sys
from types import SimpleNamespace

import pytest

from mycodo.inputs.ds18b20 import InputModule as DS18B20Sensor
from mycodo.tests.software_tests import hardware


def make_sensor(fake_libraries, temperature):
    w1thermsensor = fake_libraries('w1thermsensor')['w1thermsensor']
    w1thermsensor.W1ThermSensor.return_value.get_temperature.return_value = temperature

    sensor = DS18B20Sensor(None, testing=True)
    sensor.input_dev = SimpleNamespace(location='28-000000000001')
    sensor.channels_measurement = {0: SimpleNamespace(is_enabled=True)}
    sensor.temperature_offset = 0.5
    sensor.initialize()
    return sensor, w1thermsensor


def test_reads_temperature_through_library(fake_libraries):
    sensor, w1thermsensor = make_sensor(fake_libraries, 21.25)

    w1thermsensor.W1ThermSensor.assert_called_once_with(
        w1thermsensor.Sensor.DS18B20, '28-000000000001')
    assert sensor.get_measurement()[0]['value'] == 21.75


def test_85_c_is_rejected(fake_libraries):
    sensor, _ = make_sensor(fake_libraries, 85)

    assert sensor.get_measurement() is None


def test_fake_libraries_are_removed_after_use():
    before = (sys.modules.get('RPi'), sys.modules.get('RPi.GPIO'))

    with pytest.MonkeyPatch.context() as monkeypatch:
        fakes = hardware.fake_libraries(monkeypatch, 'RPi.GPIO')

        import RPi.GPIO as GPIO
        assert GPIO is fakes['RPi.GPIO']
        assert sys.modules['RPi'].GPIO is fakes['RPi.GPIO']

    assert (sys.modules.get('RPi'), sys.modules.get('RPi.GPIO')) == before
