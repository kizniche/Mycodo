from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from mycodo.databases.models import Method, MethodData
from mycodo.utils.method import DurationMethod


def make_duration_method(*rows, logger=None):
    query = Mock()
    query.filter.return_value.all.return_value = list(rows)
    return DurationMethod(Method(method_type='Duration', name='Test method'), query, logger)


@pytest.mark.parametrize('repeat_duration', [None, 600])
def test_duration_method_with_only_repeat_ends_immediately(repeat_duration):
    method = make_duration_method(MethodData(duration_sec=0, duration_end=repeat_duration))
    start = datetime(2026, 1, 1)

    assert method.calculate_setpoint(start + timedelta(seconds=1), start) == (None, True)
    assert method.determine_end_time(start) == start


def test_duration_method_with_only_repeat_says_why_it_ended():
    """A PID using it switches off, so the log says why."""
    logger = Mock()
    method = make_duration_method(MethodData(duration_sec=0, duration_end=None), logger=logger)
    start = datetime(2026, 1, 1)

    assert method.calculate_setpoint(start + timedelta(seconds=1), start) == (None, True)
    logger.warning.assert_called_once()
    assert 'Test method' in logger.warning.call_args.args[0]


def test_duration_method_with_timed_step_still_repeats():
    method = make_duration_method(
        MethodData(duration_sec=10, setpoint_start=20, setpoint_end=30),
        MethodData(duration_sec=0, duration_end=30),
    )
    start = datetime(2026, 1, 1)

    assert method.calculate_setpoint(start + timedelta(seconds=15), start) == (25, False)
    assert method.calculate_setpoint(start + timedelta(seconds=30), start) == (None, True)
    assert method.determine_end_time(start) == start + timedelta(seconds=30)
