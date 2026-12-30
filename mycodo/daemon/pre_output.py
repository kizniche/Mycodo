"""An output that's on before each measurement of an Input, and while it's taken if wanted."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, MutableMapping
from typing import Any

from mycodo.daemon.runner import MEASURE_TIMEOUT, SETUP_TIMEOUT
from mycodo.daemon.sharing import Sharing
from mycodo.module import ModuleError
from mycodo.registry import pre_output
from mycodo.services import DeviceInfo

# It goes off by itself so many seconds after it should have been switched off, if that couldn't be done
SPARE = 30.0


class PreOutput:
    """One Input's. It asks for the channel as a Function does: what others want of it counts again afterwards."""

    def __init__(self, device: DeviceInfo, sharing: Sharing, turns: MutableMapping[str, asyncio.Lock]) -> None:
        """:param turns: a lock for each channel, the same for all Inputs: two with one channel take turns"""
        self._device, self._sharing, self._turns = device, sharing, turns
        # A request of its own: one of the Input's Actions can have asked for the same channel
        self._asker = f"{device.id} {pre_output.OUTPUT}"
        # Seconds a measurement can take
        self._longest = SETUP_TIMEOUT + max(MEASURE_TIMEOUT, device.period or 0.0)

    def _options(self) -> tuple[str, float, bool]:
        options = self._device.options
        chosen: Any = options.get(pre_output.OUTPUT) or {}
        return (
            str(chosen.get("channel") or ""),
            float(options.get(pre_output.DURATION) or 0),
            bool(options.get(pre_output.DURING)),
        )

    @contextlib.asynccontextmanager
    async def on(self) -> AsyncIterator[None]:
        """Switch it on, wait, and let the measurement be taken. Raises ModuleError when it isn't on: what's
        measured without it would be recorded as if it had been."""
        channel, seconds, during = self._options()
        if not channel or not seconds:
            yield
            return
        async with self._turns.setdefault(channel, asyncio.Lock()):
            try:
                await self._switch_on(channel, seconds + (self._longest if during else 0.0) + SPARE)
                await asyncio.sleep(seconds)
                if not (still := self._sharing.is_on(channel)):
                    what = "was switched off before it was done" if still is False else "isn't known to be on any more"
                    raise ModuleError(f"Not measured: its Pre Output {what}")
                if not during:
                    await self._switch_off(channel)
                yield
            finally:
                # At once, also when this is ended in the middle
                with contextlib.suppress(LookupError):
                    self._sharing.withdraw(channel, self._asker)

    async def _switch_on(self, channel: str, lasts: float) -> None:
        try:
            self._sharing.ask(channel, self._asker, self._device.name, True, lasts=lasts)
            answer = await self._sharing.answer(channel, self._asker)
        except LookupError:
            raise ModuleError("Not measured: its Pre Output isn't there any more, or isn't activated") from None
        if not answer.done:
            raise ModuleError(f"Not measured: its Pre Output isn't on. {answer.why}")

    async def _switch_off(self, channel: str) -> None:
        with contextlib.suppress(LookupError):
            self._sharing.withdraw(channel, self._asker)
            await self._sharing.answer(channel, self._asker)
