"""The daemon's control API: how the web server and mycodo-admin talk to the running daemon.

A small HTTP API on a Unix socket in /run/mycodo, so only the mycodo user reaches it and no
port is open. It carries what only the running daemon knows or can do: how devices are doing,
their newest values, restarting one after its settings changed, and the stream of events.
Settings themselves are read and changed through the service layer, not here.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse as _JSONResponse
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from mycodo.daemon.daemon import Daemon
from mycodo.daemon.libraries import DontFit, LibrariesError, NoLibraries, NothingBefore, Unusable
from mycodo.daemon.outputs import Refused
from mycodo.daemon.runner import reason
from mycodo.daemon.sending import NotSent, SomeRefused
from mycodo.isolation.libraries import LibraryError
from mycodo.measurements.types import check_id
from mycodo.module import ModuleError
from mycodo.registry import InvalidOptions
from mycodo.services.devices import CantCheck, ServiceError
from mycodo.text import json_bytes

# Seconds between comment lines on an idle event stream, which keep the connection open
KEEPALIVE = 15.0


class JSONResponse(_JSONResponse):
    """An answer that can always be sent: what a module says can have half a character in it (see
    ``mycodo.text``), which would make the whole answer fail, also for the devices of other modules."""

    def render(self, content: Any) -> bytes:
        return json_bytes(content)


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

    async def units_changed(request: Request) -> Response:
        await daemon.units_changed(request.path_params["device_id"])
        return JSONResponse({})

    async def method_changed(request: Request) -> Response:
        await daemon.method_changed(request.path_params["method_id"])
        return JSONResponse({})

    async def reload_actions(request: Request) -> Response:
        """Take up a Function's or an Input's Actions as they are now. The device itself goes on as it is."""
        await daemon.reload_actions(request.path_params["device_id"])
        return JSONResponse({})

    async def measure(request: Request) -> Response:
        try:
            values = await daemon.measure(request.path_params["device_id"])
        except LookupError as error:
            return _error(404, str(error))
        except Exception as error:
            return _error(502, reason(error))
        return JSONResponse({"values": {str(channel): value for channel, value in values.items()}})

    async def command(request: Request) -> Response:
        """Run one of the commands a device's module declares."""
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        fields = asked.get("fields")
        try:
            said = await daemon.command(
                request.path_params["device_id"],
                str(asked.get("command", "")),
                fields if isinstance(fields, dict) else {},
                by=str(asked.get("by", ""))[:200],
            )
        except LookupError as error:
            return _error(404, str(error))
        except InvalidOptions as error:
            return JSONResponse({"error": "Some fields aren't right", "errors": dict(error.errors)}, status_code=400)
        except Exception as error:
            return _error(502, reason(error))
        return JSONResponse({"said": said})

    async def run_actions(request: Request) -> Response:
        """Start a Function's or an Input's Actions now: one of its lists."""
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        try:
            started = await daemon.run_actions(
                request.path_params["device_id"], str(asked.get("list", "")), by=str(asked.get("by", ""))[:200]
            )
        except LookupError as error:
            return _error(404, str(error))
        except Exception as error:
            return _error(502, reason(error))
        return JSONResponse({"started": started})

    async def run_action(request: Request) -> Response:
        """Run one Action now, and say what it did. With ``wait`` false it's only begun: a run can take
        an hour, and what it did is a line of its parent's log."""
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        wait = asked.get("wait", True) is not False
        try:
            said = await daemon.run_action(
                request.path_params["device_id"], by=str(asked.get("by", ""))[:200], wait=wait
            )
        except LookupError as error:
            return _error(404, str(error))
        except Exception as error:
            return _error(502, reason(error))
        return JSONResponse({"said": said} if wait else {"started": True})

    async def clock(request: Request) -> Response:
        """Whether the system's clock is right. Asked with POST, a user says that it is."""
        if request.method == "POST":
            asked = await _asked(request)
            if isinstance(asked, Response):
                return asked
            await daemon.clock_is_right(by=str(asked.get("by", ""))[:200])
        return JSONResponse({"right": daemon.clock.right})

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

    async def check(request: Request) -> Response:
        """Have a user's module check options, in its own process, before the web server saves them."""
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        options = asked.get("options")
        try:
            await daemon.check_options(
                str(asked.get("kind", "")),
                str(asked.get("module", "")),
                str(asked.get("digest", "")),
                options if isinstance(options, dict) else {},
            )
        except InvalidOptions as error:
            return JSONResponse({"error": "Some options aren't right", "errors": dict(error.errors)}, status_code=400)
        except LookupError as error:
            return _error(404, str(error))
        except CantCheck as error:
            return _error(502, str(error))
        return JSONResponse({"right": True})

    async def find(request: Request) -> Response:
        """What's there to choose from for an option of a module."""
        try:
            return JSONResponse({"found": await daemon.find(**request.path_params)})
        except LookupError as error:
            return _error(404, str(error))
        except ModuleError as error:
            return _error(502, str(error))

    async def try_input(request: Request) -> Response:
        """Have an Input that isn't there yet measure once."""
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        options = asked.get("options")
        try:
            tried, device = await daemon.try_input(
                str(asked.get("module", "")), options if isinstance(options, dict) else {}
            )
        except InvalidOptions as error:
            return JSONResponse({"error": "Some options aren't right", "errors": dict(error.errors)}, status_code=400)
        except LookupError as error:
            return _error(404, str(error))
        except (ModuleError, ServiceError) as error:
            return _error(502, str(error))
        values = [
            {
                "channel": one.channel,
                "kind": one.kind,
                "name": one.name,
                "unit": one.storage_unit,
                "value": tried.values[one.id],
            }
            for one in device.measurements
            if one.id in tried.values
        ]
        return JSONResponse({"works": tried.works, "said": tried.said, "values": values})

    async def libraries(request: Request) -> Response:
        """The libraries of users' modules: which each one has, and the versions."""
        if daemon.libraries is None:
            return _error(404, "Users' modules aren't run on this system, so there are no libraries for them")
        return JSONResponse(await daemon.libraries.overview())

    async def _libraries(request: Request, do: Callable[[dict[str, Any]], Awaitable[Any]]) -> Response:
        """Change something about libraries. It answers once that's done, which can be after minutes of
        installing, with all there is to know then."""
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        try:
            await do(asked)
        except LookupError as error:
            return _error(404, str(error))
        except NoLibraries as error:
            return _error(404, str(error))
        except (DontFit, Unusable, NothingBefore) as error:
            # Nothing is wrong: what was asked for can't be, and what there was stays
            return _error(409, str(error))
        except LibraryError as error:
            return _error(400, str(error))
        except LibrariesError as error:
            return _error(502, str(error))
        return await libraries(request)

    async def typed_libraries(request: Request) -> Response:
        async def do(asked: dict[str, Any]) -> None:
            given = asked.get("libraries")
            if not isinstance(given, list):
                raise LibraryError("libraries is a list of names, each with the versions that will do")
            await daemon.set_typed_libraries(given)

        return await _libraries(request, do)

    async def libraries_index(request: Request) -> Response:
        async def do(asked: dict[str, Any]) -> None:
            if daemon.libraries is None:
                raise NoLibraries("Users' modules aren't run on this system, so there are no libraries for them")
            await daemon.libraries.set_index(asked)

        return await _libraries(request, do)

    async def libraries_choice(request: Request) -> Response:
        async def do(asked: dict[str, Any]) -> None:
            if not isinstance(asked.get("own"), bool):
                raise LibraryError("own is true for libraries of its own, and false for the shared ones")
            await daemon.choose_libraries(request.path_params["kind"], request.path_params["module"], asked["own"])

        return await _libraries(request, do)

    async def libraries_update(request: Request) -> Response:
        async def do(asked: dict[str, Any]) -> None:
            compare = asked.get("compare", True)
            if not isinstance(compare, bool):
                raise LibraryError("compare is true or false")
            await daemon.update_libraries(request.path_params["name"], compare=compare)

        return await _libraries(request, do)

    async def libraries_back(request: Request) -> Response:
        async def do(asked: dict[str, Any]) -> None:
            await daemon.libraries_as_before(request.path_params["name"])

        return await _libraries(request, do)

    async def libraries_again(request: Request) -> Response:
        async def do(asked: dict[str, Any]) -> None:
            await daemon.try_libraries_again(request.path_params["kind"], request.path_params["module"])

        return await _libraries(request, do)

    async def runs(request: Request) -> Response:
        """What's kept of the place of each run, by its ID: newer than what's in the database, by a minute at most."""
        return JSONResponse({one: run.kept for one, run in daemon.methods.runs.items() if run.kept is not None})

    async def channels(request: Request) -> Response:
        """Every running Output's channels: what each is set to, since when, by what."""
        return JSONResponse({"channels": [daemon.describe(channel) for channel in daemon.channel_states()]})

    async def _asked(request: Request) -> dict[str, Any] | Response:
        try:
            asked = await request.json()
        except ValueError:
            return _error(400, "What was sent isn't JSON")
        return asked if isinstance(asked, dict) else _error(400, "What was sent isn't an object")

    async def _done(doing: Any) -> Response:
        """A channel that was asked to change: what it is now, or why it isn't what was asked."""
        try:
            channel = await doing
        except LookupError as error:
            return _error(404, str(error))
        except Refused as error:
            # Not done, and nothing is wrong: it's held, or a limit isn't over
            return _error(409, str(error))
        except ModuleError as error:
            return _error(400, str(error))
        except Exception as error:
            return _error(502, reason(error))
        return JSONResponse(daemon.describe(channel))

    async def switch(request: Request) -> Response:
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        return await _done(
            daemon.switch(
                request.path_params["channel_id"],
                state=asked.get("state"),
                amount=asked.get("amount"),
                duration=asked.get("duration"),
                by=str(asked.get("by", ""))[:200],
            )
        )

    async def hold(request: Request) -> Response:
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        return await _done(
            daemon.hold(request.path_params["channel_id"], asked.get("hold"), by=str(asked.get("by", ""))[:200])
        )

    async def override(request: Request) -> Response:
        """Switch a channel over what the Functions want, for a time or until it's given back."""
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        despite = asked.get("despite")
        return await _done(
            daemon.override(
                request.path_params["channel_id"],
                state=asked.get("state"),
                amount=asked.get("amount"),
                duration=asked.get("duration"),
                by=str(asked.get("by", ""))[:200],
                despite=[str(one) for one in despite] if isinstance(despite, list) else (),
            )
        )

    async def give_back(request: Request) -> Response:
        return await _done(daemon.give_back(request.path_params["channel_id"]))

    async def allow(request: Request) -> Response:
        return await _done(daemon.allow(request.path_params["channel_id"]))

    async def notifications(request: Request) -> Response:
        """How sending messages goes. A POST says that the settings of it were changed."""
        if request.method == "POST":
            await daemon.notifier.settings_changed()
        return JSONResponse(daemon.notifier.state())

    async def test_notification(request: Request) -> Response:
        """Send a test, and answer once it's sent."""
        try:
            await daemon.notifier.test(request.path_params["way"])
        except (NotSent, SomeRefused) as error:
            return _error(502, str(error))
        return JSONResponse({})

    async def pins(request: Request) -> Response:
        """The system's pins, each with who has it now. With ``?levels=1`` also what each is set to do and
        whether it's high."""
        said = await run_in_threadpool(daemon.pin_states)
        if request.query_params.get("levels"):
            said["levels"] = await run_in_threadpool(daemon.pin_levels)
        return JSONResponse(said)

    async def bus(request: Request) -> Response:
        """What answers on an I2C bus."""
        asked = await _asked(request)
        if isinstance(asked, Response):
            return asked
        path = asked.get("path")
        try:
            found, users = await run_in_threadpool(
                daemon.bus_answers, request.path_params["bus"], path if isinstance(path, str) else None
            )
        except ModuleError as error:
            return _error(502, str(error))
        return JSONResponse(
            {
                "bus": found.bus,
                "found": [f"0x{address:02x}" for address in found.found],
                "drivers": {f"0x{address:02x}": name for address, name in sorted(found.drivers.items())},
                "unasked": [f"0x{address:02x}" for address in found.unasked],
                "in_use": {f"0x{address:02x}": ids for address, ids in sorted(users.items())},
                "held_low": found.held_low,
            }
        )

    async def events(request: Request) -> Response:
        return StreamingResponse(_events(daemon), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    return Starlette(
        routes=[
            Route("/status", status),
            Route("/devices", devices),
            Route("/devices/{device_id}", device),
            Route("/devices/{device_id}/log", log),
            Route("/devices/{device_id}/reload", reload, methods=["POST"]),
            Route("/devices/{device_id}/units", units_changed, methods=["POST"]),
            Route("/methods/{method_id}/changed", method_changed, methods=["POST"]),
            Route("/runs", runs),
            Route("/devices/{device_id}/measure", measure, methods=["POST"]),
            Route("/devices/{device_id}/command", command, methods=["POST"]),
            Route("/devices/{device_id}/actions/run", run_actions, methods=["POST"]),
            Route("/devices/{device_id}/actions/reload", reload_actions, methods=["POST"]),
            Route("/devices/{device_id}/run", run_action, methods=["POST"]),
            Route("/clock", clock, methods=["GET", "POST"]),
            Route("/measurements/latest", latest),
            Route("/pins", pins),
            Route("/notifications", notifications, methods=["GET", "POST"]),
            Route("/notifications/test/{way}", test_notification, methods=["POST"]),
            Route("/i2c/{bus:int}/ask", bus, methods=["POST"]),
            Route("/modules/check", check, methods=["POST"]),
            Route("/modules/{kind}/{module_id}/find/{option_id}", find),
            Route("/inputs/try", try_input, methods=["POST"]),
            Route("/libraries", libraries),
            Route("/libraries/typed", typed_libraries, methods=["POST"]),
            Route("/libraries/index", libraries_index, methods=["POST"]),
            Route("/libraries/modules/{kind}/{module}/choice", libraries_choice, methods=["POST"]),
            Route("/libraries/modules/{kind}/{module}/again", libraries_again, methods=["POST"]),
            Route("/libraries/environments/{name}/update", libraries_update, methods=["POST"]),
            Route("/libraries/environments/{name}/back", libraries_back, methods=["POST"]),
            Route("/channels", channels),
            Route("/channels/{channel_id}/set", switch, methods=["POST"]),
            Route("/channels/{channel_id}/hold", hold, methods=["POST"]),
            Route("/channels/{channel_id}/override", override, methods=["POST"]),
            Route("/channels/{channel_id}/override", give_back, methods=["DELETE"]),
            Route("/channels/{channel_id}/allow", allow, methods=["POST"]),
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
