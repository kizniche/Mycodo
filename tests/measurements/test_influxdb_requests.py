"""What the InfluxDB store sends and how it reads the answers, without an InfluxDB."""

import json
import threading
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from mycodo.measurements import Function, InfluxDBStore, Point, PointsRefused, StoreError

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
FIRST, SECOND = str(uuid.uuid4()), str(uuid.uuid4())


def store_answering(handler, bucket="mycodo"):
    """A store whose requests go to ``handler``, which are also kept in ``store.requests``."""
    requests = []

    def record(request):
        requests.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    store = InfluxDBStore("http://localhost:8086/", "the-token", "home", bucket, client=client)
    store.requests = requests
    return store


def csv_answer(text):
    return lambda request: httpx.Response(200, text=text.replace("\n", "\r\n"))


async def test_write_sends_line_protocol_in_microseconds():
    store = store_answering(lambda request: httpx.Response(204))
    await store.write([Point(FIRST, NOON, 21.5), Point(SECOND, NOON + timedelta(microseconds=1), -3)])
    (request,) = store.requests
    assert (request.method, request.url.path) == ("POST", "/api/v2/write")
    assert dict(request.url.params) == {"org": "home", "bucket": "mycodo", "precision": "us"}
    assert request.headers["Authorization"] == "Token the-token"
    assert request.content.decode().split("\n") == [
        f"mycodo,measurement_id={FIRST} value=21.5 1796126400000000",
        f"mycodo,measurement_id={SECOND} value=-3.0 1796126400000001",
    ]


async def test_writing_nothing_sends_nothing():
    store = store_answering(lambda request: httpx.Response(204))
    await store.write([])
    assert store.requests == []


async def test_a_query_names_the_bucket_the_time_range_and_the_measurement():
    store = store_answering(csv_answer(""), bucket='my "own" bucket')
    await store.aggregate(FIRST, NOON, NOON + timedelta(hours=1), timedelta(minutes=5), Function.MAX)
    (request,) = store.requests
    assert (request.url.path, dict(request.url.params)) == ("/api/v2/query", {"org": "home"})
    body = json.loads(request.content)
    assert body["dialect"] == {"header": True, "annotations": []}
    assert body["query"] == (
        'from(bucket: "my \\"own\\" bucket")'
        " |> range(start: 2026-12-01T12:00:00.000000Z, stop: 2026-12-01T13:00:00.000000Z)"
        ' |> filter(fn: (r) => r._measurement == "mycodo" and r._field == "value")'
        f' |> filter(fn: (r) => r.measurement_id == "{FIRST}")'
        " |> aggregateWindow(every: 300s, fn: max, createEmpty: false)"
        " |> toFloat()"
        ' |> keep(columns: ["_time", "_value", "measurement_id"])'
    )


async def test_before_asks_for_the_last_point_up_to_the_time():
    store = store_answering(csv_answer(""))
    assert await store.before(FIRST, NOON) is None
    (request,) = store.requests
    assert json.loads(request.content)["query"] == (
        'from(bucket: "mycodo")'
        " |> range(start: 1970-01-01T00:00:00.000000Z, stop: 2026-12-01T12:00:00.000000Z)"
        ' |> filter(fn: (r) => r._measurement == "mycodo" and r._field == "value")'
        f' |> filter(fn: (r) => r.measurement_id == "{FIRST}")'
        " |> last()"
        ' |> keep(columns: ["_time", "_value", "measurement_id"])'
    )


async def test_an_answer_with_several_tables_is_read():
    store = store_answering(
        csv_answer(
            ",result,table,_time,_value,measurement_id\n"
            f",_result,0,2026-12-01T12:02:00Z,21.5,{FIRST}\n"
            "\n"
            ",result,table,_time,_value,measurement_id\n"
            f",_result,1,2026-12-01T12:01:00.25Z,55,{SECOND}\n"
            "\n"
        )
    )
    assert await store.last([FIRST, SECOND]) == {
        FIRST: Point(FIRST, NOON + timedelta(minutes=2), 21.5),
        SECOND: Point(SECOND, NOON + timedelta(minutes=1, milliseconds=250), 55.0),
    }
    query = json.loads(store.requests[0].content)["query"]
    assert f'(r) => r.measurement_id == "{FIRST}" or r.measurement_id == "{SECOND}") |> last()' in query
    assert "range(start: 1970-01-01T00:00:00.000000Z)" in query


async def test_an_empty_answer_is_no_points():
    store = store_answering(csv_answer("\n"))
    assert await store.range(FIRST, NOON, NOON + timedelta(hours=1)) == []


async def test_delete_names_the_measurement():
    store = store_answering(lambda request: httpx.Response(204))
    await store.delete(FIRST)
    (request,) = store.requests
    assert (request.url.path, dict(request.url.params)) == ("/api/v2/delete", {"org": "home", "bucket": "mycodo"})
    assert json.loads(request.content)["predicate"] == f'_measurement="mycodo" AND measurement_id="{FIRST}"'


async def test_check_says_when_the_bucket_is_missing():
    store = store_answering(lambda request: httpx.Response(200, json={"buckets": []}))
    with pytest.raises(StoreError, match="no bucket named mycodo in the organization home"):
        await store.check()
    store = store_answering(lambda request: httpx.Response(200, json={"buckets": [{"name": "mycodo"}]}))
    await store.check()


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx.Response(401, json={"code": "unauthorized", "message": "unauthorized access"}), "refused the token"),
        (httpx.Response(429, json={"message": "too many requests"}), "answered 429: too many requests"),
        (httpx.Response(503, text="upstream unavailable"), "answered 503: upstream unavailable"),
    ],
)
async def test_an_answer_that_can_pass_is_a_store_error_to_try_again(answer, message):
    store = store_answering(lambda request: answer)
    with pytest.raises(StoreError, match=message) as error:
        await store.write([Point(FIRST, NOON, 1.0)])
    assert not isinstance(error.value, PointsRefused)


@pytest.mark.parametrize(
    ("status", "message", "partial"),
    [
        # Some points were older than the bucket keeps: InfluxDB wrote the others
        (422, "failure writing points to database: partial write: points beyond retention policy dropped=2", True),
        (400, "unable to parse 'mycodo value=': missing field value", False),
        (413, "request too large", False),
    ],
)
async def test_points_influxdb_wont_take_are_told_apart_from_an_outage(status, message, partial):
    store = store_answering(lambda request: httpx.Response(status, json={"message": message}))
    with pytest.raises(PointsRefused, match=f"answered {status}") as error:
        await store.write([Point(FIRST, NOON, 1.0)])
    assert error.value.partial is partial


async def test_a_query_that_fails_while_running_is_a_store_error():
    store = store_answering(csv_answer("error,reference\nfailed to initialize execute state: bucket not found,897\n"))
    with pytest.raises(StoreError, match="couldn't run the query: failed to initialize execute state"):
        await store.range(FIRST, NOON, NOON + timedelta(hours=1))


async def test_an_unreachable_influxdb_is_a_store_error():
    def refuse(request):
        raise httpx.ConnectError("All connection attempts failed")

    store = store_answering(refuse)
    with pytest.raises(StoreError, match="can't be reached at http://localhost:8086: All connection attempts failed"):
        await store.range(FIRST, NOON, NOON + timedelta(hours=1))


async def test_a_long_answer_is_read_beside_the_rest(monkeypatch):
    """Reading very many values takes a while, in which the web server has to go on answering."""
    rows = [f"{(NOON + timedelta(seconds=n)).strftime('%Y-%m-%dT%H:%M:%SZ')},{n % 7},{FIRST}" for n in range(3000)]
    store = store_answering(csv_answer("\n".join(["_time,_value,measurement_id", *rows]) + "\n"))
    names = []
    read = store._read

    def noted(text):
        names.append(threading.current_thread() is threading.main_thread())
        return read(text)

    monkeypatch.setattr(store, "_read", noted)
    points = await store.range(FIRST, NOON, NOON + timedelta(hours=1))
    assert names == [False]
    assert len(points) == 3000 and points[-1] == Point(FIRST, NOON + timedelta(seconds=2999), 3.0)
