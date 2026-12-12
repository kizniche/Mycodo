# coding=utf-8
"""The Flux queries query_flux() builds, with InfluxDB replaced by a fake that records them."""
import datetime
from types import SimpleNamespace

import mock
import pytest

from mycodo.utils import influx
from mycodo.utils.utils import utc_from_timestamp, utc_now

SETTINGS = SimpleNamespace(measurement_db_host='localhost', measurement_db_port=8086,
                           measurement_db_user='user', measurement_db_password='password',
                           measurement_db_dbname='mycodo_db', measurement_db_retention_policy='autogen',
                           measurement_db_version='2', measurement_db_name='influxdb')


@pytest.fixture()
def queries():
    """The queries sent to InfluxDB."""
    sent = []
    client = mock.Mock()
    client.query_api.return_value.query.side_effect = lambda query: sent.append(query) or []
    with mock.patch.object(influx, 'db_retrieve_table_daemon', return_value=SETTINGS), \
            mock.patch('influxdb_client.InfluxDBClient', return_value=client):
        yield sent


@pytest.mark.parametrize('value, literal', [
    ('C', '"C"'),
    ('a"b', '"a\\"b"'),
    ('a\\b', '"a\\\\b"'),
    ('${secret}', '"\\${secret}"'),
    (0, '"0"'),
])
def test_flux_string(value, literal):
    assert influx.flux_string(value) == literal


def test_values_are_quoted_in_the_query(queries):
    influx.query_flux('C', 'a4d2b1c8-1f3e-4d5a-9b6c-7d8e9f0a1b2c', measure='temperature', channel=0,
                      value='LAST', past_sec=60, min_value='1.5', limit='10', group_sec='30')
    assert queries == [
        'from(bucket: "mycodo_db") |> range(start: -60s)'
        ' |> filter(fn: (r) => r._value > 1.5)'
        ' |> filter(fn: (r) => r["_measurement"] == "C")'
        ' |> filter(fn: (r) => r["device_id"] == "a4d2b1c8-1f3e-4d5a-9b6c-7d8e9f0a1b2c")'
        ' |> filter(fn: (r) => r["channel"] == "0")'
        ' |> filter(fn: (r) => r["measure"] == "temperature")'
        ' |> aggregateWindow(every: 30s, fn: mean)'
        ' |> limit(n:10)'
        ' |> last()']


def test_a_value_cant_change_the_query(queries):
    influx.query_flux('C")\n|> drop(columns: ["_value"])\n//', 'x', value='LAST')
    assert len(queries) == 1
    assert '== "C\\")\n|> drop(columns: [\\"_value\\"])\n//")' in queries[0]


@pytest.mark.parametrize('start_str', ['2026-12-12T00:00:00.000000Z', '-1h30m'])
def test_times_and_durations(queries, start_str):
    influx.query_flux('C', 'x', start_str=start_str)
    assert f'|> range(start: {start_str})' in queries[0]


@pytest.mark.parametrize('kwargs', [
    {'start_str': '2026-12-12T00:00:00Z) |> drop(columns: ["_value"]'},
    {'end_str': 'now() |> yield()'},
    {'ts_str': '2026-12-12T00:00:00Z'},  # used to add InfluxQL, which always failed
])
def test_queries_that_are_refused(queries, kwargs):
    assert influx.query_flux('C', 'x', **kwargs) is None
    assert queries == []


def test_utc_helpers():
    """The same naive UTC values as datetime.utcnow() and datetime.utcfromtimestamp()."""
    now = utc_now()
    assert now.tzinfo is None
    assert abs(now - datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)) < datetime.timedelta(seconds=5)
    assert utc_from_timestamp(0) == datetime.datetime(1970, 1, 1)
    assert utc_from_timestamp(1797000000.5) == datetime.datetime(2026, 12, 11, 14, 40, 0, 500000)
