# coding=utf-8
"""
Tests for the Flux queries built for InfluxDB 1.x and 2.x, and the functions
that use them.

InfluxDB 1.8 crashes on Flux mean() and sum(), so for 1.x the query must not
use them, and the mean or sum is calculated after the query. No InfluxDB
server is needed: the client is mocked and the query string is captured.
"""
import datetime

import mock
import pytest

from mycodo.databases.models import Misc
from mycodo.utils import influx
from mycodo.utils.influx import _ManualRecord, _ManualTable

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 1, 1, tzinfo=UTC)


def make_settings(version):
    settings = mock.MagicMock()
    settings.measurement_db_name = 'influxdb'
    settings.measurement_db_version = version
    settings.measurement_db_host = 'localhost'
    settings.measurement_db_port = 8086
    settings.measurement_db_dbname = 'mycodo_db'
    settings.measurement_db_retention_policy = 'autogen'
    return settings


def make_tables(values):
    """Query result with one table holding the given values, one second apart."""
    records = [_ManualRecord(NOW + datetime.timedelta(seconds=i), v) for i, v in enumerate(values)]
    return [_ManualTable(records)]


@pytest.fixture()
def influx_db():
    """
    Patch the settings lookup and the InfluxDB client.

    Returns a helper: call it with the InfluxDB version and the tables the
    server should return. It returns a list that collects every query sent.
    """
    patches = []
    queries = []

    def setup(version, tables=None):
        settings = make_settings(version)

        def retrieve(table, **kwargs):
            if table is Misc:
                return settings
            return mock.MagicMock(unique_id=kwargs.get('unique_id'))

        client = mock.MagicMock()

        def query(flux):
            queries.append(flux)
            return tables if tables is not None else []

        client.query_api.return_value.query.side_effect = query

        for target, new in (
                ('mycodo.utils.influx.db_retrieve_table_daemon', retrieve),
                ('influxdb_client.InfluxDBClient', mock.MagicMock(return_value=client))):
            p = mock.patch(target, new)
            p.start()
            patches.append(p)
        return queries

    yield setup

    # Undo in reverse order. A test can call setup() more than once, which
    # patches the same targets again; undoing in the original order would
    # leave the first mock in place for the rest of the test run.
    for p in reversed(patches):
        p.stop()


# ---------------------------------------------------------------------------
# Query building
# ---------------------------------------------------------------------------

def test_v1_grouped_query_avoids_mean_and_median(influx_db):
    queries = influx_db('1')
    influx.query_flux('C', 'abc', group_sec=60, past_sec=3600)

    assert 'window(every: 60s)' in queries[0]
    assert 'reduce(' in queries[0]
    assert 'aggregateWindow' not in queries[0]
    assert 'median' not in queries[0]


def test_v2_grouped_query_uses_aggregate_window_mean(influx_db):
    queries = influx_db('2')
    influx.query_flux('C', 'abc', group_sec=60, past_sec=3600)

    assert 'aggregateWindow(every: 60s, fn: mean)' in queries[0]


@pytest.mark.parametrize('value', ['MEAN', 'SUM'])
def test_v1_mean_and_sum_are_not_sent_to_server(influx_db, value):
    queries = influx_db('1')
    influx.query_flux('C', 'abc', value=value, past_sec=3600)

    assert 'mean(' not in queries[0]
    assert 'median(' not in queries[0]
    assert 'sum(' not in queries[0]


def test_v2_mean_and_sum_are_sent_to_server(influx_db):
    queries = influx_db('2')
    influx.query_flux('C', 'abc', value='MEAN', past_sec=3600)
    influx.query_flux('C', 'abc', value='SUM', past_sec=3600)

    assert queries[0].endswith('|> mean()')
    assert queries[1].endswith('|> sum(column: "_value")')


# ---------------------------------------------------------------------------
# Results returned to callers
# ---------------------------------------------------------------------------

def test_v1_average_is_mean_not_median(influx_db):
    # Mean is 4.0, median would be 2.5
    influx_db('1', tables=make_tables([1.0, 2.0, 3.0, 10.0]))

    assert influx.average_past_seconds('abc', 'C', 0, 3600) == pytest.approx(4.0)


def test_v1_sum(influx_db):
    influx_db('1', tables=make_tables([1.0, 2.0, 3.0, 10.0]))

    assert influx.sum_past_seconds('abc', 'C', 0, 3600) == pytest.approx(16.0)


def test_v2_average_and_sum_use_server_result(influx_db):
    # InfluxDB 2.x returns the already calculated value
    influx_db('2', tables=make_tables([4.0]))
    assert influx.average_past_seconds('abc', 'C', 0, 3600) == pytest.approx(4.0)

    influx_db('2', tables=make_tables([16.0]))
    assert influx.sum_past_seconds('abc', 'C', 0, 3600) == pytest.approx(16.0)


@pytest.mark.parametrize('version, tables', [
    ('1', make_tables([30.0, 60.0, 10.0])),  # Raw durations, summed after the query
    ('2', make_tables([100.0])),             # Sum calculated by the server
])
def test_output_sec_on(influx_db, version, tables):
    influx_db(version, tables=tables)

    with mock.patch('mycodo.utils.influx.DaemonControl') as control:
        control.return_value.output_state.return_value = 'off'
        assert influx.output_sec_on('output_id', 3600) == pytest.approx(100.0)
