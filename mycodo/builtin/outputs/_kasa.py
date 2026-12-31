"""What the Kasa modules share: finding the device on the network, and switching its outlets.

They run on the daemon's loop (python-kasa is asyncio): no thread or server per device.
"""

import asyncio
import contextlib
import importlib
import time
from typing import Any

from mycodo.module import ModuleError, Output, SetupError
from mycodo.module.declaration import Dependency, Option

DEPENDENCIES: list[Dependency] = [{"pip": "python-kasa", "version": ">=0.13", "imports": "kasa"}]

OPTIONS: list[Option] = [
    {
        "id": "host",
        "type": "text",
        "private": True,
        "label": "Address",
        "required": True,
        "max_length": 253,
        "help": "The device's IP address or host name. A fixed address for it in the router keeps it the same.",
    },
    {
        "id": "status_update",
        "type": "duration",
        "label": "Status Update",
        "default": 30,
        "min": 0,
        "max": 86400,
        "help": "How often it's asked what it's at. That's how a switch at the device itself or in the Kasa app is "
        "noticed, and that it's gone from the network. 0: only after Mycodo switched it.",
    },
    {
        "id": "username",
        "type": "text",
        "private": True,
        "label": "TP-Link account",
        "section": "Login",
        "max_length": 254,
        "help": "The email address of the Kasa app's account. Newer devices need it, older ones don't.",
    },
    {
        "id": "password",
        "type": "secret",
        "label": "Password",
        "section": "Login",
        "help": "The Kasa app account's password.",
    },
]

# Seconds a read of the device answers for: one read serves every outlet's check
READ_FOR = 1.0
# Seconds to wait for the device to answer
TIMEOUT = 10


class KasaOutlets(Output):
    """A Kasa plug or strip. ``OUTLETS`` is how many outlets the module is for."""

    OUTLETS = 1

    async def setup(self) -> None:
        # Imported in a thread: python-kasa takes over a second on a Pi, and the loop is everyone's
        await asyncio.to_thread(importlib.import_module, "kasa")
        from kasa import AuthenticationError, Credentials, Discover, KasaException

        host = self.options.host.strip()
        credentials = Credentials(self.options.username, self.options.password or "") if self.options.username else None
        try:
            device = await Discover.discover_single(host, credentials=credentials, timeout=TIMEOUT)
            if device is None:
                raise SetupError(f"No Kasa device answers at {host}")
            try:
                await device.update()
            except BaseException:
                # Found, and then it failed: its connection is closed, not left to be collected
                await _disconnect(device)
                raise
        except AuthenticationError:
            raise SetupError(
                f"The Kasa device at {host} didn't take the login: check the TP-Link account and its password"
            ) from None
        except KasaException as error:
            raise SetupError(f"No Kasa device answers at {host}: {error}") from None
        outlets = len(device.children) or 1
        if outlets != self.OUTLETS:
            await _disconnect(device)
            raise SetupError(
                f"The {device.model} at {host} has {outlets} outlet{'s' * (outlets != 1)}, "
                f"and this module is for {self.OUTLETS}: add it as "
                + ("a Kasa plug" if outlets == 1 else f"a Kasa strip with {outlets} outlets")
            )
        self.device: Any = device
        self.host = host
        self._read_at = time.monotonic()

    def _outlet(self, channel: int) -> Any:
        return self.device.children[channel] if self.OUTLETS > 1 else self.device

    async def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        from kasa import KasaException

        outlet = self._outlet(channel)
        try:
            if state == "on":
                await outlet.turn_on()
            else:
                await outlet.turn_off()
        except KasaException as error:
            raise ModuleError(f"The Kasa device at {self.host} didn't answer: {error}") from None
        finally:
            # What it's at is read again, not taken from before
            self._read_at = 0.0

    async def get(self, channel: int) -> bool:
        from kasa import KasaException

        if time.monotonic() - self._read_at > READ_FOR:
            try:
                await self.device.update()
            except KasaException as error:
                raise ModuleError(f"The Kasa device at {self.host} didn't answer: {error}") from None
            self._read_at = time.monotonic()
        return bool(self._outlet(channel).is_on)

    async def teardown(self) -> None:
        device = getattr(self, "device", None)
        if device is not None:
            self.device = None
            await _disconnect(device)


async def _disconnect(device: Any) -> None:
    from kasa import KasaException

    # Closing a connection to a device that's gone: nothing is left open on this side
    with contextlib.suppress(KasaException, OSError):
        await device.disconnect()
