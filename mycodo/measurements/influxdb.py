"""Measurement values in InfluxDB 2.x.

Every value is a point named ``mycodo`` with the tag ``measurement_id`` and the field ``value``,
in the measurement's storage unit. A series is found by its ID alone, so renaming a measurement
or changing its display unit never splits its history.

This talks to InfluxDB's HTTP API directly: Mycodo needs five requests, and InfluxData's client
library would bring a second HTTP stack with it.
"""

import asyncio
import csv
import io
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from mycodo.measurements.types import (
    Function,
    Point,
    PointsRefused,
    StoreError,
    check_every,
    check_id,
    check_time,
    check_value,
)

NAME = "mycodo"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
# An answer of more bytes than this (about a thousand values) is read in a thread
READ_APART = 100_000


class InfluxDBStore:
    def __init__(
        self,
        url: str,
        token: str,
        org: str,
        bucket: str,
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.org = org
        self.bucket = bucket
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._url = url.rstrip("/")
        self._headers = {"Authorization": f"Token {token}"}

    async def check(self) -> None:
        response = await self._request("GET", "/api/v2/buckets", params={"org": self.org, "name": self.bucket})
        if not response.json().get("buckets"):
            raise StoreError(f"InfluxDB has no bucket named {self.bucket} in the organization {self.org}")

    async def write(self, points: list[Point]) -> None:
        if not points:
            return
        lines = []
        for point in points:
            value = check_value(point.value)
            microseconds = (check_time(point.time) - _EPOCH) // _MICROSECOND
            lines.append(f"{NAME},measurement_id={check_id(point.measurement_id)} value={value!r} {microseconds}")
        try:
            await self._request(
                "POST",
                "/api/v2/write",
                params={"org": self.org, "bucket": self.bucket, "precision": "us"},
                content="\n".join(lines).encode(),
            )
        except _Refused as error:
            # 422: InfluxDB wrote the points it could take and refused the rest (older than
            # the bucket keeps, for example). Other refusals: it wrote none of them.
            raise PointsRefused(str(error), partial=error.status == 422) from None

    async def last(self, measurement_ids: list[str], since: datetime | None = None) -> dict[str, Point]:
        if not measurement_ids:
            return {}
        ids = " or ".join(f'r.measurement_id == "{check_id(measurement_id)}"' for measurement_id in measurement_ids)
        points = await self._query(f"{self._from(since or _EPOCH, None)} |> filter(fn: (r) => {ids}) |> last()")
        return {point.measurement_id: point for point in points}

    async def before(self, measurement_id: str, time: datetime) -> Point | None:
        points = await self._query(f"{self._from(_EPOCH, time)} |> {_only(measurement_id)} |> last()")
        return points[-1] if points else None

    async def range(self, measurement_id: str, start: datetime, end: datetime, limit: int | None = None) -> list[Point]:
        query = f"{self._from(start, end)} |> {_only(measurement_id)}"
        if limit is not None:
            query += f" |> limit(n: {int(limit)})"
        return await self._query(query)

    async def aggregate(
        self, measurement_id: str, start: datetime, end: datetime, every: timedelta, function: Function
    ) -> list[Point]:
        seconds = check_every(every)
        return await self._query(
            f"{self._from(start, end)} |> {_only(measurement_id)}"
            f" |> aggregateWindow(every: {seconds}s, fn: {Function(function).value}, createEmpty: false)"
            " |> toFloat()"
        )

    async def delete(self, measurement_id: str) -> None:
        await self._request(
            "POST",
            "/api/v2/delete",
            params={"org": self.org, "bucket": self.bucket},
            json={
                "start": "1970-01-01T00:00:00Z",
                "stop": "2262-01-01T00:00:00Z",
                "predicate": f'_measurement="{NAME}" AND measurement_id="{check_id(measurement_id)}"',
            },
        )

    async def close(self) -> None:
        await self._client.aclose()

    def _from(self, start: datetime, end: datetime | None) -> str:
        stop = "" if end is None else f", stop: {_time(end)}"
        return (
            f'from(bucket: "{_text(self.bucket)}") |> range(start: {_time(start)}{stop})'
            f' |> filter(fn: (r) => r._measurement == "{NAME}" and r._field == "value")'
        )

    async def _query(self, flux: str) -> list[Point]:
        response = await self._request(
            "POST",
            "/api/v2/query",
            params={"org": self.org},
            json={
                "query": f'{flux} |> keep(columns: ["_time", "_value", "measurement_id"])',
                "type": "flux",
                # Plain CSV with one header line per table, without InfluxDB's annotation lines
                "dialect": {"header": True, "annotations": []},
            },
            headers={"Accept": "application/csv"},
        )
        # Reading many values takes a while, in which everything else would stand still
        if len(response.content) > READ_APART:
            return await asyncio.to_thread(self._read, response.text)
        return self._read(response.text)

    @staticmethod
    def _read(text: str) -> list[Point]:
        """The points in an answer, oldest first."""
        points = []
        header: list[str] | None = None
        for row in csv.reader(io.StringIO(text)):
            if not row:
                # A blank line ends a table; the next one starts with its own header
                header = None
            elif header is None:
                header = row
            elif "error" in header and "_time" not in header:
                # A query that fails while it runs is answered with 200 and a table holding the error
                raise StoreError(f"InfluxDB couldn't run the query: {dict(zip(header, row, strict=False))['error']}")
            else:
                values = dict(zip(header, row, strict=True))
                time = datetime.fromisoformat(values["_time"]).astimezone(UTC)
                points.append(Point(values["measurement_id"], time, float(values["_value"])))
        return sorted(points, key=lambda point: point.time)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        content: bytes | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            response = await self._client.request(
                method,
                self._url + path,
                params=params,
                content=content,
                json=json,
                headers={**self._headers, **(headers or {})},
            )
        except httpx.HTTPError as error:
            raise StoreError(f"InfluxDB can't be reached at {self._url}: {error or type(error).__name__}") from None
        status = response.status_code
        if status == 401:
            raise StoreError("InfluxDB refused the token")
        if status >= 400:
            try:
                message = response.json().get("message", "")
            except ValueError:
                message = response.text[:200]
            text = f"InfluxDB answered {status}: {message}"
            # Too many requests and server errors pass; the other 4xx answers are about the request itself
            raise StoreError(text) if status == 429 or status >= 500 else _Refused(text, status)
        return response


class _Refused(StoreError):
    """InfluxDB refused the request itself: sending it again gets the same answer."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def _only(measurement_id: str) -> str:
    return f'filter(fn: (r) => r.measurement_id == "{check_id(measurement_id)}")'


def _time(time: datetime) -> str:
    return check_time(time).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _text(value: str) -> str:
    """A value inside a Flux string."""
    return value.replace("\\", "\\\\").replace('"', '\\"')
