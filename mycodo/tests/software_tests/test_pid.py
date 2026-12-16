# coding=utf-8
"""
Golden tests for the PID: the results of fixed scenarios are kept in
fixtures/pid_golden.json, and any change to them fails the test.

These record what the PID does now, not what it should do. If a change to
the PID behavior is intended, regenerate the file from the repository root
and commit it with the change, so the difference shows up in review:

    env/bin/python -m mycodo.tests.software_tests.test_pid
"""
import json
import logging
import os
from unittest.mock import MagicMock

import pytest

from mycodo.controllers.controller_pid import PIDController
from mycodo.tests.software_tests.hardware import make_module
from mycodo.utils.pid_controller_default import PIDControl

GOLDEN_FILE = os.path.join(os.path.dirname(__file__), 'fixtures', 'pid_golden.json')

logger = logging.getLogger(__name__)


def rounded(value):
    """Round floats (also in lists and dicts) so results compare across Python versions."""
    if isinstance(value, float):
        return round(value, 9) + 0.0  # + 0.0 turns -0.0 into 0.0
    if isinstance(value, (list, tuple)):
        return [rounded(each) for each in value]
    if isinstance(value, dict):
        return {key: rounded(each) for key, each in value.items()}
    return value


# ---------------------------------------------------------------------------
# PID math (PIDControl)
# ---------------------------------------------------------------------------

MATH_DEFAULTS = dict(setpoint=25, kp=1.0, ki=0.0, kd=0.0, direction='both', band=0,
                     integrator_min=-500, integrator_max=500)

MATH_SCENARIOS = {
    'math_p_only': (dict(), [20, 22, 24, 25, 26, 30]),
    'math_pid': (dict(kp=2.0, ki=0.5, kd=1.0), [20, 21, 23, 24, 25, 26, 25]),
    'math_integrator_limits': (dict(ki=1.0, integrator_min=-5, integrator_max=5),
                               [10, 10, 10, 40, 40, 40, 40]),
    'math_band_raise': (dict(ki=0.1, direction='raise', band=1), [22, 24.5, 25.5, 27, 22]),
    'math_band_lower': (dict(ki=0.1, direction='lower', band=1), [28, 25.5, 24.5, 22, 28]),
    'math_band_both': (dict(ki=0.1, kd=0.5, band=1), [22, 23, 25, 25.5, 27, 25, 23]),
}


def run_math(settings, measurements):
    options = {**MATH_DEFAULTS, **settings}
    pid = PIDControl(logger, **options)
    steps = []
    for measurement in measurements:
        returned = pid.update_pid_output(measurement)
        steps.append({
            'measurement': measurement,
            'returned': returned,
            'setpoint_band': pid.setpoint_band,
            'error': pid.error,
            'P': pid.P_value,
            'I': pid.I_value,
            'D': pid.D_value,
            'integrator': pid.integrator,
            'control_variable': pid.control_variable,
        })
    return steps


# ---------------------------------------------------------------------------
# PID controller (PIDController.check_pid and manipulate_output)
# ---------------------------------------------------------------------------

CONTROLLER_DEFAULTS = dict(
    setpoint=25, p=1.0, i=0.0, d=0.0, direction='both', band=0,
    integrator_min=-500, integrator_max=500, period=10,
    is_activated=True, is_paused=False, is_held=False,
    raise_output_type='on_off', raise_min_duration=0, raise_max_duration=0,
    raise_min_off_duration=0, raise_always_min_pwm=False,
    lower_output_type='on_off', lower_min_duration=0, lower_max_duration=0,
    lower_min_off_duration=0, lower_always_min_pwm=False,
    send_lower_as_negative=False, store_lower_as_negative=False)

# A measurement of None means it couldn't be read
CONTROLLER_SCENARIOS = {
    'raise_on_off': (dict(direction='raise', raise_min_duration=1, raise_max_duration=3,
                          raise_min_off_duration=5), [20, 24, 24.5, 25, 27]),
    'lower_on_off': (dict(direction='lower', lower_min_duration=1, lower_max_duration=3,
                          lower_min_off_duration=5), [30, 26, 25.5, 25, 22]),
    'both_on_off': (dict(), [20, 30, 25, 24]),
    'raise_pwm': (dict(direction='raise', raise_output_type='pwm'), [24, 20, 10, 25, 26]),
    'raise_pwm_min_max': (dict(direction='raise', raise_output_type='pwm',
                               raise_min_duration=20, raise_max_duration=80), [24.5, 20, 10, 26]),
    'raise_pwm_always_min': (dict(direction='raise', raise_output_type='pwm',
                                  raise_always_min_pwm=True), [20, 26]),
    'lower_pwm': (dict(direction='lower', lower_output_type='pwm',
                       lower_min_duration=20, lower_max_duration=80), [25.5, 30, 40, 24]),
    'lower_pwm_always_min': (dict(direction='lower', lower_output_type='pwm',
                                  lower_always_min_pwm=True), [30, 24]),
    'lower_pwm_send_negative': (dict(direction='lower', lower_output_type='pwm',
                                     send_lower_as_negative=True), [30, 40]),
    'lower_pwm_store_negative': (dict(direction='lower', lower_output_type='pwm',
                                      store_lower_as_negative=True), [30, 40]),
    'raise_value': (dict(direction='raise', raise_output_type='value', raise_min_duration=1,
                         raise_max_duration=3, raise_min_off_duration=5), [24.5, 23, 20]),
    'lower_value': (dict(direction='lower', lower_output_type='value', lower_min_duration=1,
                         lower_max_duration=3, send_lower_as_negative=True), [25.5, 27, 30]),
    'raise_volume': (dict(direction='raise', raise_output_type='volume', raise_min_duration=1,
                          raise_max_duration=3, raise_min_off_duration=5), [24.5, 23, 20]),
    'lower_volume': (dict(direction='lower', lower_output_type='volume', lower_min_duration=1,
                          lower_max_duration=3, store_lower_as_negative=True), [25.5, 27, 30]),
    'measurement_failed': (dict(), [20, None, 30]),
    'paused': (dict(i=0.5, is_paused=True), [20, 22, 24]),
    'held': (dict(i=0.5, is_held=True), [20, 22, 24]),
    'paused_and_held': (dict(i=0.5, is_paused=True, is_held=True), [20, 22, 24]),
    'not_activated': (dict(is_activated=False), [20, 30]),
    'band_both': (dict(i=0.1, d=0.5, band=1), [22, 23, 25, 25.5, 27, 25]),
}


def make_controller(settings):
    options = {**CONTROLLER_DEFAULTS, **settings}
    pid_math = PIDControl(
        logger, options['setpoint'], options['p'], options['i'], options['d'],
        options['direction'], options['band'], options['integrator_min'], options['integrator_max'])
    controller = make_module(
        PIDController,
        PID_Controller=pid_math,
        control=MagicMock(),
        setpoint=options['setpoint'],
        setpoint_tracking_type='',
        setpoint_tracking_id='',
        raise_output_id='raise_output', raise_output_channel=0,
        lower_output_id='lower_output', lower_output_channel=1,
        last_measurement=None, last_measurement_success=False,
        **{key: value for key, value in options.items()
           if key not in ('setpoint', 'p', 'i', 'd', 'direction', 'band',
                          'integrator_min', 'integrator_max')})
    return controller


def run_controller(settings, measurements):
    controller = make_controller(settings)
    written = []
    controller.write_pid_values = lambda: written.append('pid_values')
    controller.write_pid_output_influxdb = \
        lambda unit, measurement, channel, value: written.append([unit, measurement, channel, value])

    steps = []
    for measurement in measurements:
        def get_measurement(value=measurement):
            controller.last_measurement_success = value is not None
            if value is not None:
                controller.last_measurement = value
        controller.get_last_measurement_pid = get_measurement

        controller.check_pid()

        steps.append({
            'measurement': measurement,
            'control_variable': controller.PID_Controller.control_variable,
            'output_calls': [[name, list(args), dict(sorted(kwargs.items()))]
                             for name, args, kwargs in controller.control.mock_calls],
            'written': list(written),
        })
        controller.control.reset_mock()
        written.clear()
    return steps


# ---------------------------------------------------------------------------
# Golden file
# ---------------------------------------------------------------------------

def run_scenario(name):
    if name in MATH_SCENARIOS:
        return rounded(run_math(*MATH_SCENARIOS[name]))
    return rounded(run_controller(*CONTROLLER_SCENARIOS[name]))


ALL_SCENARIOS = list(MATH_SCENARIOS) + list(CONTROLLER_SCENARIOS)


def load_golden():
    with open(GOLDEN_FILE) as golden:
        return json.load(golden)


def test_golden_file_has_every_scenario():
    assert sorted(load_golden()) == sorted(ALL_SCENARIOS)


@pytest.mark.parametrize('name', ALL_SCENARIOS)
def test_pid_scenario(name):
    expected = load_golden()[name]
    # Round trip through JSON, as the golden file was written
    result = json.loads(json.dumps(run_scenario(name)))
    for step, (expected_step, result_step) in enumerate(zip(expected, result)):
        assert result_step == expected_step, \
            f"{name}: step {step} (measurement {expected_step['measurement']}) changed"
    assert len(result) == len(expected)


# ---------------------------------------------------------------------------
# Pause and Hold after the PID has been running
# ---------------------------------------------------------------------------

def step_controller(controller, measurement):
    def get_measurement():
        controller.last_measurement_success = True
        controller.last_measurement = measurement
    controller.get_last_measurement_pid = get_measurement
    controller.control.reset_mock()
    controller.check_pid()
    return [[name, list(args), dict(kwargs)] for name, args, kwargs in controller.control.mock_calls]


def make_running_controller():
    controller = make_controller(dict(direction='raise', i=0.5))
    controller.write_pid_values = lambda: None
    controller.write_pid_output_influxdb = lambda *args: None
    step_controller(controller, 20)
    return controller


def test_held_pid_keeps_control_variable_and_outputs():
    controller = make_running_controller()
    calls_before_hold = step_controller(controller, 20)
    control_variable = controller.PID_Controller.control_variable
    integrator = controller.PID_Controller.integrator

    controller.is_held = True
    for measurement in (22, 24, 30):
        calls = step_controller(controller, measurement)
        assert controller.PID_Controller.control_variable == control_variable
        assert controller.PID_Controller.integrator == integrator
        assert calls == calls_before_hold


def test_held_pid_turns_outputs_off_without_a_measurement():
    controller = make_running_controller()
    controller.is_held = True

    def no_measurement():
        controller.last_measurement_success = False
    controller.get_last_measurement_pid = no_measurement
    controller.control.reset_mock()
    controller.check_pid()

    assert [name for name, _, _ in controller.control.mock_calls] == ['output_off']


def test_paused_pid_keeps_control_variable_and_leaves_outputs_alone():
    controller = make_running_controller()
    control_variable = controller.PID_Controller.control_variable
    integrator = controller.PID_Controller.integrator

    controller.is_paused = True
    for measurement in (22, 24, 30):
        assert step_controller(controller, measurement) == []
        assert controller.PID_Controller.control_variable == control_variable
        assert controller.PID_Controller.integrator == integrator


if __name__ == '__main__':
    with open(GOLDEN_FILE, 'w') as golden_file:
        json.dump({name: run_scenario(name) for name in ALL_SCENARIOS},
                  golden_file, indent=1, sort_keys=True)
        golden_file.write('\n')
    print(f"Wrote {GOLDEN_FILE}")
