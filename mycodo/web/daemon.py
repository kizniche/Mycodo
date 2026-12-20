"""The web server's line to the running daemon: its control API on a Unix socket.

Everything live comes from here: how the daemon and each device are doing, the newest values,
"measure now", and the stream of events. Settings don't: those are read and changed through
the service layer. A daemon that isn't running is an answer too (None, or DaemonDown), not an
error page.
"""

import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger("mycodo.web")
# Measurements asked about in one request for their newest values
LATEST_AT_ONCE = 200


class DaemonDown(Exception):
    """The daemon doesn't answer on its socket."""

    def __init__(self) -> None:
        super().__init__("Mycodo's daemon isn't running")


class DaemonRefused(Exception):
    """The daemon answered that it can't do what was asked, with the reason."""


class DaemonClient:
    def __init__(self, socket: Path, timeout: float = 5.0) -> None:
        self._socket = socket
        self._client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(socket)), base_url="http://daemon", timeout=timeout
        )

    async def close(self) -> None:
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

    async def pins(self) -> dict[str, Any] | None:
        """The system's board and pins, each with who has it now. None when the daemon isn't running."""
        try:
            found: dict[str, Any] = await self._get("/pins")
        except (DaemonDown, DaemonRefused):
            return None
        return found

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

    async def measure(self, device_id: str) -> dict[str, float]:
        """Have a device measure now. Raises DaemonDown, or DaemonRefused with the device's reason."""
        answer = await self._send("POST", f"/devices/{device_id}/measure", timeout=60.0)
        values: dict[str, float] = answer["values"]
        return values

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        """What happens in the daemon, as it happens: new values, and devices starting, failing and stopping.

        Ends when the daemon stops. Raises DaemonDown when it isn't running.
        """
        try:
            async with self._client.stream("GET", "/events", timeout=None) as response:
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
        except httpx.TransportError:
            raise DaemonDown from None
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        if response.status_code >= 400:
            raise DaemonRefused(str(answer.get("error") or f"The daemon answered {response.status_code}"))
        return answer
