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


def test_install_details_line_protocol():
    point = {'measurement': 'install_details', 'tags': {'anonymous_id': 'a1b2c3d4e5'},
             'fields': {'architecture': 'aarch64', 'python_bits': 32, 'python_version': '3.11.2',
                        'os_release': 'debian 12', 'docker': 0}}
    assert stats.stats_line_protocol([point]) == (
        'install_details,anonymous_id=a1b2c3d4e5 '
        'architecture="aarch64",docker=0i,os_release="debian 12",python_bits=32i,python_version="3.11.2"\n')


def test_install_details_fields():
    # A 32-bit OS on a 64-bit kernel: the kernel says aarch64, Python's pointers are 4 bytes
    with mock.patch.object(stats.platform, 'machine', return_value='aarch64'), \
            mock.patch.object(stats.struct, 'calcsize', return_value=4), \
            mock.patch.object(stats.platform, 'python_version', return_value='3.13.5'), \
            mock.patch.object(stats.distro, 'id', return_value='debian'), \
            mock.patch.object(stats.distro, 'version', return_value='13'), \
            mock.patch.object(stats, 'DOCKER_CONTAINER', True):
        assert stats.get_install_details() == {
            'architecture': 'aarch64', 'python_bits': 32, 'python_version': '3.13.5',
            'os_release': 'debian 13', 'docker': 1}


@pytest.mark.parametrize('version,expected', [('12', 12.0), ('24.04', 24.04), ('', 0.0), ('n/a', 0.0)])
def test_os_version(version, expected):
    with mock.patch.object(stats.distro, 'version', return_value=version):
        assert stats.get_os_version() == expected


def test_module_counts_send_custom_modules_only_as_a_count():
    rows = {
        stats.Input: [mock.Mock(device='DHT22'), mock.Mock(device='DHT22'),
                      mock.Mock(device='MY_GREENHOUSE_SENSOR'), mock.Mock(device=None)],
        stats.Output: [mock.Mock(output_type='wired')],
        stats.CustomController: [],
        stats.Actions: [mock.Mock(action_type='output_on_off'), mock.Mock(action_type='')],
        stats.Widget: [mock.Mock(graph_type='graph'), mock.Mock(graph_type='MY_WIDGET')],
    }
    with mock.patch.object(stats, 'db_retrieve_table_daemon', side_effect=lambda table: rows[table]), \
            mock.patch('mycodo.utils.inputs.parse_input_information', return_value={'DHT22': {}}), \
            mock.patch('mycodo.utils.outputs.parse_output_information', return_value={'wired': {}}), \
            mock.patch('mycodo.utils.functions.parse_function_information', return_value={}), \
            mock.patch('mycodo.utils.actions.parse_action_information', return_value={'output_on_off': {}}), \
            mock.patch('mycodo.utils.widgets.parse_widget_information', return_value={'graph': {}}):
        counts = stats.get_module_counts()

    assert counts == {'input:DHT22': 2, 'input:custom': 1, 'output:wired': 1,
                      'action:output_on_off': 1, 'widget:graph': 1, 'widget:custom': 1}
    assert not any('MY_' in key for key in counts)


@pytest.mark.parametrize('failing', ['get_install_details', 'get_module_counts'])
def test_a_failing_new_statistic_leaves_out_only_itself(failing):
    """The statistics sent before 8.20 still go out if the install details or module counts fail."""
    sent = []
    csv = OrderedDict([('stat', 'value'), ('id', 'a1b2c3d4e5f6'), ('Mycodo_revision', '8.20.0')])
    with mock.patch.object(stats, 'db_retrieve_table_daemon', return_value=mock.MagicMock()), \
            mock.patch.object(stats, 'add_update_csv'), \
            mock.patch.object(stats, 'return_stat_file_dict', return_value=csv), \
            mock.patch.object(stats, 'geocoder'), \
            mock.patch.object(stats, 'get_install_details', return_value={'docker': 0}), \
            mock.patch.object(stats, 'get_module_counts', return_value={'input:DHT22': 1}), \
            mock.patch.object(stats, failing, side_effect=RuntimeError('broken')), \
            mock.patch.object(stats, 'write_stats', side_effect=sent.extend):
        assert stats.send_anonymous_stats(0) == 0

    measurements = {point['measurement'] for point in sent}
    assert {'id', 'Mycodo_revision'} <= measurements
    assert {'install_details', 'module_counts'} - measurements == {failing.replace('get_', '')}
