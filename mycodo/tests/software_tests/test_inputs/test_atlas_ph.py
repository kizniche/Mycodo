# coding=utf-8
"""Tests for the Atlas Scientific pH Input, with the device mocked."""
from unittest.mock import MagicMock

from mycodo.inputs.atlas_ph import InputModule as AtlaspHSensor
from mycodo.tests.software_tests.hardware import make_module


def test_compensation_temp_set_reports_stored_value():
    sensor = make_module(AtlaspHSensor, atlas_device=MagicMock())
    sensor.atlas_device.query.side_effect = ['ok', '25.00']
    sensor.atlas_device.build_string.side_effect = lambda value: value

    result = sensor.compensation_temp_set({'compensation_temp_c': 25})

    assert result == 'Command: T,25.00, Returned: ok, Stored Temp: 25.00'
