"""The daemon's control API: how the web server and mycodo-admin talk to the running daemon.

A small HTTP API on a Unix socket in /run/mycodo, so only the mycodo user reaches it and no
port is open. It carries what only the running daemon knows or can do: how devices are doing,
their newest values, restarting one after its settings changed, and the stream of events.
Settings themselves are read and changed through the service layer, not here.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from mycodo.daemon.daemon import Daemon
from mycodo.daemon.runner import reason
from mycodo.measurements.types import check_id

# Seconds between comment lines on an idle event stream, which keep the connection open
KEEPALIVE = 15.0


def create_app(daemon: Daemon) -> Starlette:
    async def status(request: Request) -> Response:
        return JSONResponse(daemon.status())

    async def devices(request: Request) -> Response:
        return JSONResponse({device_id: found.as_dict() for device_id, found in daemon.statuses().items()})

    async def device(request: Request) -> Response:
        found = daemon.status_of(request.path_params["device_id"])
        if found is None:
            return _error(404, "The device isn't active")
        return JSONResponse(found.as_dict())

    async def log(request: Request) -> Response:
        """A device's newest log lines, the oldest first. Also for one that isn't active any more."""
        return JSONResponse({"lines": daemon.device_log.lines(request.path_params["device_id"])})

    async def reload(request: Request) -> Response:
        found = await daemon.reload(request.path_params["device_id"])
        return JSONResponse({"active": found is not None, "status": found.as_dict() if found else None})

    async def measure(request: Request) -> Response:
        try:
            values = await daemon.measure(request.path_params["device_id"])
        except LookupError as error:
            return _error(404, str(error))
        except Exception as error:
            return _error(502, reason(error))
        return JSONResponse({"values": {str(channel): value for channel, value in values.items()}})

    async def latest(request: Request) -> Response:
        try:
            ids = [check_id(measurement_id) for measurement_id in request.query_params.getlist("id")]
        except ValueError as error:
            return _error(400, str(error))
        found = daemon.latest(ids)
        return JSONResponse(
            {
                measurement_id: {"time": point.time.isoformat(), "value": point.value}
                for measurement_id, point in found.items()
            }
        )

    async def pins(request: Request) -> Response:
        """The system's pins, each with who has it now."""
        return JSONResponse(await run_in_threadpool(daemon.pin_states))

    async def events(request: Request) -> Response:
        return StreamingResponse(_events(daemon), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    return Starlette(
        routes=[
            Route("/status", status),
            Route("/devices", devices),
            Route("/devices/{device_id}", device),
            Route("/devices/{device_id}/log", log),
            Route("/devices/{device_id}/reload", reload, methods=["POST"]),
            Route("/devices/{device_id}/measure", measure, methods=["POST"]),
            Route("/measurements/latest", latest),
            Route("/pins", pins),
            Route("/events", events),
        ]
    )


def _error(status: int, message: str) -> Response:
    return JSONResponse({"error": message}, status_code=status)


async def _events(daemon: Daemon) -> AsyncIterator[str]:
    """Server-sent events: one per line of what happens in the daemon, from now on."""
    queue = daemon.subscribe()
    try:
        yield ": connected\n\n"
        while True:
            try:
                async with asyncio.timeout(KEEPALIVE):
                    event: dict[str, Any] | None = await queue.get()
            except TimeoutError:
                yield ": still here\n\n"
                continue
            if event is None:
                # The daemon is stopping: the stream ends, so the server can
                return
            yield f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
    finally:
        daemon.unsubscribe(queue)
