"""The web server's line to the running daemon: its control API on a Unix socket.

Everything live comes from here: how the daemon and each device are doing, the newest values,
"measure now", and the stream of events. Settings don't: those are read and changed through
the service layer. A daemon that isn't running is an answer too (None, or DaemonDown), not an
error page.
"""

import json
import logging
from collections.abc import AsyncIterator, Iterable, Mapping
from pathlib import Path
from typing import Any

import httpx
from anyio import from_thread
from pydantic import BaseModel

from mycodo.registry import InvalidOptions, LoadedModule
from mycodo.registry import options as option_tools
from mycodo.services.devices import CantCheck

logger = logging.getLogger("mycodo.web")
# Measurements asked about in one request for their newest values
LATEST_AT_ONCE = 200
# Seconds a channel is given to be switched: a module's own limit, and a little more
SWITCH_TIMEOUT = 20.0
# Seconds for a module's own check of its options: what the daemon gives it, and its process's start and end
CHECK_TIMEOUT = 45.0
# Seconds a command is waited for: it may take a minute, after what its device is doing
COMMAND_TIMEOUT = 140.0
# And for a try of an Input, which can wait for the one before it: less than the minute after which a web server in
# front, such as nginx, gives a request up
TRY_TIMEOUT = 55.0


class DaemonDown(Exception):
    """The daemon doesn't answer on its socket."""

    def __init__(self) -> None:
        super().__init__("Mycodo's daemon isn't running")


class DaemonRefused(Exception):
    """The daemon answered that it can't do what was asked, with the reason.

    ``kept`` is true when nothing is wrong: a channel that's held, or whose limit isn't over yet.
    """

    def __init__(
        self,
        message: str,
        kept: bool = False,
        missing: bool = False,
        errors: Mapping[str, str] | None = None,
        slow: bool = False,
    ) -> None:
        super().__init__(message)
        # What's wrong with each option, where that's what it's about
        self.errors = dict(errors or {})
        # missing: what it was asked about isn't there, or isn't running
        self.kept, self.missing = kept, missing
        # slow: it isn't done yet, and can still be
        self.slow = slow


SLOW = "That takes longer than usual. Mycodo is still at it: look again in a moment"


class DaemonClient:
    def __init__(self, socket: Path, timeout: float = 5.0) -> None:
        self._socket = socket
        self._client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket)), base_url="http://daemon", timeout=timeout
        )
        # Every open page has a connection of its own for as long as it's open. They have a client of their own,
        # without a limit, so that however many there are, there's always one to ask the daemon something with.
        unlimited = httpx.Limits(max_connections=None, max_keepalive_connections=0)
        self._streams = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket), limits=unlimited),
            base_url="http://daemon",
            timeout=None,
        )

    async def close(self) -> None:
        await self._streams.aclose()
        await self._client.aclose()

    async def status(self) -> dict[str, Any] | None:
        """How the daemon is doing, or None when it isn't running or can't say."""
        try:
            found: dict[str, Any] = await self._get("/status")
        except DaemonDown:
            return None
        except DaemonRefused as error:
            # It answers, and not with how it's doing: for the pages that's a daemon that isn't running
            logger.warning("The daemon couldn't say how it's doing: %s", error)
            return None
        return found

    async def devices(self) -> dict[str, dict[str, Any]]:
        """How each active device is doing, by device ID. Empty when the daemon isn't running."""
        try:
            found: dict[str, dict[str, Any]] = await self._get("/devices")
        except DaemonDown:
            return {}
        return found

    async def pins(self, levels: bool = False) -> dict[str, Any] | None:
        """The system's board and pins, each with who has it now. None when the daemon isn't running.

        :param levels: also say what each is set to do and whether it's high, under ``levels``
        """
        try:
            found: dict[str, Any] = await self._get("/pins?levels=1" if levels else "/pins")
        except (DaemonDown, DaemonRefused):
            return None
        return found

    async def notifications(self, changed: bool = False) -> dict[str, dict[str, Any]] | None:
        """How sending messages goes, by way. None when the daemon isn't running.

        :param changed: tells it that the settings of it were changed
        """
        try:
            found: dict[str, dict[str, Any]] = (
                await self._send("POST", "/notifications") if changed else await self._get("/notifications")
            )
        except (DaemonDown, DaemonRefused):
            return None
        return found

    async def test_notification(self, way: str) -> None:
        """Send a test message. Raises DaemonDown, or DaemonRefused with what went wrong."""
        await self._send("POST", f"/notifications/test/{way}", timeout=90.0)

    async def device(self, device_id: str) -> dict[str, Any] | None:
        """How one device is doing, or None when it isn't active or the daemon isn't running."""
        try:
            found: dict[str, Any] = await self._get(f"/devices/{device_id}")
        except (DaemonDown, DaemonRefused):
            return None
        return found

    async def log(self, device_id: str) -> list[dict[str, str]]:
        """A device's newest log lines, the oldest first. Empty when the daemon isn't running."""
        try:
            found: dict[str, list[dict[str, str]]] = await self._get(f"/devices/{device_id}/log")
        except (DaemonDown, DaemonRefused):
            return []
        return found.get("lines", [])

    async def latest(self, measurement_ids: list[str]) -> dict[str, dict[str, Any]]:
        """The newest value of each measurement that has one, by measurement ID."""
        found: dict[str, dict[str, Any]] = {}
        # In parts: an address only takes so many IDs, and a large installation has more
        for start in range(0, len(measurement_ids), LATEST_AT_ONCE):
            part = measurement_ids[start : start + LATEST_AT_ONCE]
            try:
                found.update(await self._get("/measurements/latest", params=[("id", one) for one in part]))
            except DaemonDown:
                return {}
            except DaemonRefused as error:
                logger.warning("The daemon didn't give the newest values: %s", error)
        return found

    async def reload(self, device_id: str) -> None:
        """Tell the daemon a device was added, changed or deleted. A daemon that isn't running
        takes the settings up when it starts, so that isn't an error."""
        try:
            await self._send("POST", f"/devices/{device_id}/reload")
        except DaemonDown:
            return

    async def units_changed(self, device_id: str) -> None:
        """Tell the daemon that a device's measurements are shown in other units: a Function says values in
        those. The device goes on as it is. Not an error when the daemon isn't running, as for ``reload``."""
        try:
            await self._send("POST", f"/devices/{device_id}/units")
        except DaemonDown:
            return

    async def method_changed(self, method_id: str) -> None:
        """Tell the daemon a method was added, changed or deleted: what uses it goes by it as it is now. Not
        an error when the daemon isn't running, as for ``reload``."""
        try:
            await self._send("POST", f"/methods/{method_id}/changed")
        except DaemonDown:
            return

    async def runs(self) -> dict[str, dict[str, Any]]:
        """What the daemon keeps of the place of each run, by its ID. Empty when it isn't running."""
        try:
            found: dict[str, dict[str, Any]] = await self._get("/runs")
        except (DaemonDown, DaemonRefused):
            return {}
        return found

    async def reload_actions(self, device_id: str) -> None:
        """Tell the daemon that an Action of a Function or an Input was added, deleted or put in another
        order. Its Actions are taken up, and the device itself isn't started again. Not an error when the
        daemon isn't running, as for ``reload``."""
        try:
            await self._send("POST", f"/devices/{device_id}/actions/reload")
        except DaemonDown:
            return

    async def check_options(self, kind: str, module: str, digest: str, options: Mapping[str, Any]) -> dict[str, str]:
        """Have a user's module check options. Returns what's wrong with each, none when they're right. Raises
        DaemonDown, or DaemonRefused with why they couldn't be checked."""
        asked = {"kind": kind, "module": module, "digest": digest, "options": options}
        try:
            await self._send("POST", "/modules/check", json=asked, timeout=CHECK_TIMEOUT)
        except DaemonRefused as error:
            if error.errors:
                return error.errors
            raise
        return {}

    async def find(self, kind: str, module: str, option: str) -> list[dict[str, str]]:
        """What's there to choose from for an option of a module, each with its "value" and "label". Raises
        DaemonDown, or DaemonRefused with why it can't be looked for."""
        answer = await self._send("GET", f"/modules/{kind}/{module}/find/{option}", timeout=20.0)
        found: list[dict[str, str]] = answer["found"]
        return found

    async def try_input(self, module: str, options: Mapping[str, Any]) -> dict[str, Any]:
        """Have an Input that isn't there yet measure once: whether it "works", what's "said" about it, and its
        "values". Raises DaemonDown or DaemonRefused."""
        asked = {"module": module, "options": dict(options)}
        answer: dict[str, Any] = await self._send("POST", "/inputs/try", json=asked, timeout=TRY_TIMEOUT)
        return answer

    async def measure(self, device_id: str, takes: float = 0.0) -> dict[str, float]:
        """Have a device measure now. Raises DaemonDown, or DaemonRefused with the device's reason.

        :param takes: seconds it waits before it measures: for its Pre Output
        """
        answer = await self._send("POST", f"/devices/{device_id}/measure", timeout=60.0 + takes)
        values: dict[str, float] = answer["values"]
        return values

    async def command(self, device_id: str, command: str, fields: Mapping[str, Any], by: str = "") -> str:
        """Run one of a device's commands. Returns what it said. Raises DaemonDown, or DaemonRefused with
        why not: its ``errors`` say what's wrong with each field, where that's it."""
        asked = {"command": command, "fields": dict(fields), "by": by}
        answer = await self._send("POST", f"/devices/{device_id}/command", json=asked, timeout=COMMAND_TIMEOUT)
        return str(answer.get("said", ""))

    async def run_actions(self, device_id: str, which: str = "", by: str = "") -> bool:
        """Start one of the lists of Actions of a Function or an Input now. False when it was skipped because it
        still runs. Raises DaemonDown, or DaemonRefused when the device isn't running or has no such list."""
        answer = await self._send("POST", f"/devices/{device_id}/actions/run", json={"list": which, "by": by})
        return bool(answer.get("started"))

    async def run_action(self, action_id: str, by: str = "") -> None:
        """Start one Action now, and don't wait for it: what it did is a line of its parent's log. Raises
        DaemonDown, or DaemonRefused when it can't run: it isn't active, or its Function or Input isn't."""
        await self._send("POST", f"/devices/{action_id}/run", json={"by": by, "wait": False})

    async def clock_is_right(self, by: str = "") -> bool:
        """Say that the system's clock is right, for what waits for that. Raises DaemonDown or DaemonRefused."""
        answer = await self._send("POST", "/clock", json={"by": by})
        return bool(answer.get("right"))

    async def bus(self, bus: int, path: str | None = None) -> dict[str, Any]:
        """What answers on an I2C bus. Raises DaemonDown, or DaemonRefused with what's in the way."""
        answer: dict[str, Any] = await self._send("POST", f"/i2c/{bus}/ask", json={"path": path}, timeout=30.0)
        return answer

    async def channels(self) -> dict[str, dict[str, Any]]:
        """What every running Output's channels are set to, by channel ID. Empty when the daemon isn't running."""
        try:
            found: dict[str, Any] = await self._get("/channels")
        except (DaemonDown, DaemonRefused):
            return {}
        return {str(one["channel"]): one for one in found.get("channels", [])}

    async def switch(
        self,
        channel_id: str,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        by: str = "",
    ) -> dict[str, Any]:
        """Set an Output's channel. Returns what it is now. Raises DaemonDown, or DaemonRefused with why
        it wasn't switched: its ``kept`` is true when nothing is wrong (a hold, a limit)."""
        asked = {"state": state, "amount": amount, "duration": duration, "by": by}
        answer: dict[str, Any] = await self._send(
            "POST", f"/channels/{channel_id}/set", json=asked, timeout=SWITCH_TIMEOUT
        )
        return answer

    async def hold(self, channel_id: str, hold: str | None, by: str = "") -> dict[str, Any]:
        """Keep a channel off or on until it's released (None). Raises as switch() does."""
        answer: dict[str, Any] = await self._send(
            "POST", f"/channels/{channel_id}/hold", json={"hold": hold, "by": by}, timeout=SWITCH_TIMEOUT
        )
        return answer

    async def override(
        self,
        channel_id: str,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        by: str = "",
        despite: Iterable[str] = (),
    ) -> dict[str, Any]:
        """Switch a channel over what the Functions want, for some seconds or until it's given back.
        Raises as switch() does.

        :param despite: the Functions keeping it off that the user was told about, and wants it on anyway
        """
        asked = {"state": state, "amount": amount, "duration": duration, "by": by, "despite": list(despite)}
        answer: dict[str, Any] = await self._send(
            "POST", f"/channels/{channel_id}/override", json=asked, timeout=SWITCH_TIMEOUT
        )
        return answer

    async def give_back(self, channel_id: str) -> dict[str, Any]:
        """End a manual override. Raises as switch() does."""
        answer: dict[str, Any] = await self._send("DELETE", f"/channels/{channel_id}/override", timeout=SWITCH_TIMEOUT)
        return answer

    async def allow(self, channel_id: str) -> dict[str, Any]:
        """Let a channel go on again after its longest time on. Raises as switch() does."""
        answer: dict[str, Any] = await self._send("POST", f"/channels/{channel_id}/allow", timeout=SWITCH_TIMEOUT)
        return answer

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        """What happens in the daemon, as it happens: new values, and devices starting, failing and stopping.

        Ends when the daemon stops. Raises DaemonDown when it isn't running.
        """
        try:
            async with self._streams.stream("GET", "/events") as response:
                async for line in response.aiter_lines():
                    if line.startswith("data: "):
                        yield json.loads(line[6:])
        except httpx.TransportError:
            raise DaemonDown from None

    async def _get(self, path: str, **more: Any) -> Any:
        return await self._send("GET", path, **more)

    async def _send(self, method: str, path: str, **more: Any) -> Any:
        try:
            response = await self._client.request(method, path, **more)
        except httpx.ReadTimeout:
            if more.get("timeout") == SWITCH_TIMEOUT:
                # It has the request, and one that switches others waits for the slowest of them
                raise DaemonRefused(SLOW, slow=True) from None
            if more.get("timeout") == TRY_TIMEOUT:
                raise DaemonRefused(f"It wasn't done after {TRY_TIMEOUT:g} seconds", slow=True) from None
            raise DaemonDown from None
        except httpx.TransportError:
            raise DaemonDown from None
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        if response.status_code >= 400:
            raise DaemonRefused(
                str(answer.get("error") or f"The daemon answered {response.status_code}"),
                kept=response.status_code == 409,
                missing=response.status_code == 404,
                errors=answer.get("errors"),
            )
        return answer


class DaemonChecks:
    """What the settings' rules ask users' modules: the daemon has it done, since no code of a user's runs in the
    web server. From a thread of the server's own, which waits."""

    def __init__(self, daemon: DaemonClient) -> None:
        self._daemon = daemon

    def validate(self, module: LoadedModule, options: BaseModel) -> None:
        values = option_tools.to_stored(options)
        try:
            errors = from_thread.run(self._daemon.check_options, module.kind, module.id, module.digest, values)
        except DaemonDown:
            raise CantCheck(
                f"{module.name} checks its options itself, which needs Mycodo's daemon, and that isn't running"
            ) from None
        except DaemonRefused as error:
            raise CantCheck(f"{module.name} couldn't check its options, so they aren't saved: {error}") from None
        if errors:
            raise InvalidOptions(errors)

    def upgrade(self, module: LoadedModule, version: int, options: dict[str, Any]) -> Any:
        raise CantCheck("The daemon converts options, not the web server")
