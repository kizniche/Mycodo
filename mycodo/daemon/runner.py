"""Running one Input: calling its module on time, and keeping track of how it's doing.

A module's method that is a plain ``def`` runs in a thread, an ``async def`` one on the daemon's
loop. One call at a time per device. A call that fails or takes too long marks the device as
in error with the reason, and the next period tries again: a sensor that drops off for a minute
comes back on its own.
"""

import asyncio
import contextlib
import inspect
from collections.abc import Callable, Mapping
from concurrent.futures import Executor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mycodo.daemon.context import DeviceContext
from mycodo.module import Input, ModuleError
from mycodo.registry import LoadedModule

# Seconds a module's setup(), one measure() and teardown() may take
SETUP_TIMEOUT = 60.0
MEASURE_TIMEOUT = 30.0
TEARDOWN_TIMEOUT = 10.0
# Seconds before a listening Input that failed is started again
RETRY_INTERVAL = 15.0

STARTING, RUNNING, ERROR, STOPPED = "starting", "running", "error", "stopped"


@dataclass
class Status:
    """How a device is doing."""

    state: str = STARTING
    # Why, when the state is error
    message: str = ""
    # Failures since the device was started
    errors: int = 0
    last_measured_at: datetime | None = None
    # The newest values by channel, as the module reported them
    last_values: dict[int, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "message": self.message,
            "errors": self.errors,
            "last_measured_at": self.last_measured_at.isoformat() if self.last_measured_at else None,
            "last_values": {str(channel): value for channel, value in self.last_values.items()},
        }


class InputRunner:
    def __init__(
        self,
        module: LoadedModule,
        context: DeviceContext,
        executor: Executor,
        on_change: Callable[[str, Status], None] | None = None,
        measure_timeout: float | None = None,
        retry_interval: float = RETRY_INTERVAL,
    ) -> None:
        self.device = context.device
        self.status = Status()
        self._module = module
        self._context = context
        self._executor = executor
        self._on_change = on_change
        self._listens = bool(module.declaration.get("listens", False))
        self._period = self.device.period or 15.0
        # A measurement can take as long as the usual limit, or the period when that's longer
        self._measure_timeout = measure_timeout or max(MEASURE_TIMEOUT, self._period)
        self._retry_interval = retry_interval
        self._instance: Input | None = None
        self._ready = False
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._thread: asyncio.Future[Any] | None = None

    def start(self) -> None:
        """Start measuring (or listening) in the background. Returns at once."""
        if self._task is None:
            run = self._listen() if self._listens else self._measure_every_period()
            self._task = asyncio.create_task(run, name=f"device-{self.device.id}")

    async def stop(self) -> None:
        """Stop the device: let a call that's running finish, then let the module release its hardware."""
        self._context.stop()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._thread is not None and not self._thread.done():
            await asyncio.wait({self._thread}, timeout=TEARDOWN_TIMEOUT)
        if self._ready and self._instance is not None:
            try:
                await self._call(self._instance.teardown, TEARDOWN_TIMEOUT)
            except Exception as error:
                self._context.log.warning("%s: teardown() failed: %s", self.device.name, _reason(error))
        self._ready = False
        self._set(STOPPED)

    async def measure_now(self) -> dict[int, float]:
        """Measure once, now, and store the values. Raises what the module raises."""
        if self._listens:
            raise ModuleError(f"{self.device.name} records values as they arrive and can't be asked to measure")
        async with self._lock:
            try:
                return await self._measure()
            except Exception as error:
                self._failed(error)
                raise

    async def _measure_every_period(self) -> None:
        loop = asyncio.get_running_loop()
        due = loop.time() + (self.device.start_offset or 0.0)
        while True:
            await asyncio.sleep(max(0.0, due - loop.time()))
            async with self._lock:
                try:
                    await self._measure()
                except Exception as error:
                    self._failed(error)
            # On the clock, not after the measurement: a slow sensor doesn't shift the times.
            # Periods missed while a call ran long are skipped, not caught up.
            due += self._period
            if due < loop.time():
                due += self._period * ((loop.time() - due) // self._period + 1)

    async def _measure(self) -> dict[int, float]:
        instance = await self._set_up()
        values = await self._call(instance.measure, self._measure_timeout)
        if not isinstance(values, Mapping):
            raise ModuleError(f"measure() returns values by channel, such as {{0: 21.5}}, not {type(values).__name__}")
        self._context.store(values)
        self.status.last_measured_at = datetime.now(UTC)
        self.status.last_values = {
            channel: float(value) for channel, value in values.items() if isinstance(value, int | float)
        }
        self._set(RUNNING)
        return self.status.last_values

    async def _listen(self) -> None:
        while True:
            try:
                instance = await self._set_up()
                self._set(RUNNING)
                await self._call(instance.listen, None)
                if self._context.stopping:
                    return
                raise ModuleError("listen() returned, though the device wasn't asked to stop")
            except Exception as error:
                self._failed(error)
            await asyncio.sleep(self._retry_interval)

    async def _set_up(self) -> Input:
        if self._instance is None:
            instance = self._module.cls(self._context)
            assert isinstance(instance, Input)
            self._instance = instance
        if not self._ready:
            await self._call(self._instance.setup, SETUP_TIMEOUT)
            self._ready = True
        return self._instance

    async def _call(self, method: Callable[..., Any], timeout: float | None) -> Any:
        """Call a module's method: on the loop when it's async, in a thread when it isn't."""
        if inspect.iscoroutinefunction(method):
            try:
                return await asyncio.wait_for(method(), timeout)
            except TimeoutError:
                raise ModuleError(f"{method.__name__}() didn't finish in {timeout:g} seconds") from None
        if self._thread is not None and not self._thread.done():
            # A thread can't be stopped from outside: a second call would pile up behind the first
            raise ModuleError("The module is still busy with its last call")
        self._thread = asyncio.get_running_loop().run_in_executor(self._executor, method)
        done, _ = await asyncio.wait({self._thread}, timeout=timeout)
        if not done:
            raise ModuleError(f"{method.__name__}() didn't finish in {timeout:g} seconds")
        return self._thread.result()

    def _failed(self, error: Exception) -> None:
        self.status.errors += 1
        if isinstance(error, ModuleError):
            self._context.log.error("%s: %s", self.device.name, error)
        else:
            self._context.log.error("%s: %s", self.device.name, _reason(error), exc_info=error)
        self._set(ERROR, _reason(error))

    def _set(self, state: str, message: str = "") -> None:
        changed = (self.status.state, self.status.message) != (state, message)
        self.status.state, self.status.message = state, message
        if changed and self._on_change is not None:
            self._on_change(self.device.id, self.status)


def _reason(error: Exception) -> str:
    """An error as the device page shows it: the module's own words, or the error's name with them."""
    return str(error) if isinstance(error, ModuleError) else f"{type(error).__name__}: {error}"
