import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.measurements import InfluxDBStore, MemoryStore, Point


@pytest.fixture
def anyio_backend():
    return "asyncio"


def influxdb_settings():
    """The InfluxDB to test against, when one is given (CI starts one; see CONTRIBUTING.md)."""
    names = ("URL", "TOKEN", "ORG", "BUCKET")
    values = [os.environ.get(f"MYCODO_TEST_INFLUXDB_{name}") for name in names]
    return dict(zip(("url", "token", "org", "bucket"), values, strict=True)) if all(values) else None


@pytest.fixture(params=["memory", "influxdb"])
async def store(request):
    """Each kind of store, so both are held to the same answers."""
    if request.param == "memory":
        yield MemoryStore()
        return
    settings = influxdb_settings()
    if settings is None:
        pytest.skip("No InfluxDB to test against (MYCODO_TEST_INFLUXDB_URL, _TOKEN, _ORG, _BUCKET)")
    store = InfluxDBStore(**settings)
    yield store
    await store.close()


@pytest.fixture
def series():
    """Makes a measurement's points: one a minute from 12:00 on 2026-12-01 UTC, with the given values."""

    def make(*values, start=datetime(2026, 12, 1, 12, 0, tzinfo=UTC), step=timedelta(minutes=1)):
        measurement_id = str(uuid.uuid4())
        points = [Point(measurement_id, start + step * index, value) for index, value in enumerate(values)]
        return measurement_id, points

    return make
