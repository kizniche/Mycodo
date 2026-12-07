# coding=utf-8
"""Tests for sending the anonymous usage statistics."""
from collections import OrderedDict

import mock
import pytest

from mycodo.utils import stats

# Sample stats, as read back from the stats CSV (every value is a string)
STATS = OrderedDict([
    ('id', 'a1b2c3d4e5f6'), ('uptime', '12.3456'), ('alembic_version', '5966b3569c89'),
    ('num_sensors', '3'), ('country', 'US'), ('Mycodo_revision', '8.16.2'),
    ('ram_use_mb', '123.4'), ('master_branch', '0'), ('odd key', 'a b,c="d"\\e'), ('next=x', 'None')])

# What influxdb 5.3.2's make_lines() produced for STATS, the payload the
# stats server received before the influxdb package was removed
GOLDEN = (
    'id,anonymous_id=a1b2c3d4e5f6 value="a1b2c3d4e5f6"\n'
    'uptime,anonymous_id=a1b2c3d4e5f6 value="12.3456"\n'
    'alembic_version,anonymous_id=a1b2c3d4e5f6 value="5966b3569c89"\n'
    'num_sensors,anonymous_id=a1b2c3d4e5f6 value="3"\n'
    'country,anonymous_id=a1b2c3d4e5f6 value="US"\n'
    'Mycodo_revision,anonymous_id=a1b2c3d4e5f6 value="8.16.2"\n'
    'ram_use_mb,anonymous_id=a1b2c3d4e5f6 value="123.4"\n'
    'master_branch,anonymous_id=a1b2c3d4e5f6 value="0"\n'
    'odd\\ key,anonymous_id=a1b2c3d4e5f6 value="a b,c=\\"d\\"\\\\e"\n'
    'next\\=x,anonymous_id=a1b2c3d4e5f6 value="None"\n')


def stat_points():
    points = []
    for key, value in STATS.items():
        points = stats.add_stat_dict(points, STATS['id'], key, value)
    return points


def test_line_protocol_matches_the_influxdb_package():
    assert stats.stats_line_protocol(stat_points()) == GOLDEN


def test_write_stats_request():
    response = mock.Mock(status_code=204)
    with mock.patch.object(stats.requests, 'post', return_value=response) as post:
        stats.write_stats(stat_points())

    args, kwargs = post.call_args
    assert args == (f'http://{stats.STATS_HOST}:{stats.STATS_PORT}/write',)
    assert kwargs['params'] == {'db': stats.STATS_DATABASE}
    assert kwargs['data'] == GOLDEN.encode('utf-8')
    assert kwargs['auth'] == (stats.STATS_USER, stats.STATS_PASSWORD)
    assert kwargs['headers'] == {'Content-Type': 'application/octet-stream'}
    assert kwargs['timeout'] == 10


def test_write_stats_refused():
    response = mock.Mock(status_code=401, text='authorization failed')
    with mock.patch.object(stats.requests, 'post', return_value=response):
        with pytest.raises(stats.StatsServerError, match='401 authorization failed'):
            stats.write_stats(stat_points())


@pytest.mark.parametrize('value,expected', [(True, 'true'), (3, '3i'), (1.5, '1.5'), ('x', '"x"')])
def test_field_values(value, expected):
    assert stats.field_value(value) == expected
