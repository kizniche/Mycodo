"""Calling a module's methods: here for the modules that are Mycodo's own (see ``apart`` for all others).

A plain ``def`` method runs in the device's own thread, an ``async def`` one on the daemon's loop.
"""

import asyncio
import functools
import inspect
import threading
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol, TypeVar

from mycodo.daemon.context import DeviceContext
from mycodo.module import Change, Function, Module, ModuleError
from mycodo.registry import LoadedModule

T = TypeVar("T")

BUSY = "The module is still busy with its last call"


class TookTooLong(ModuleError):
    """A call that didn't finish in its time. ``call`` is the thread's call when that's still running."""

    def __init__(self, message: str, call: "asyncio.Future[Any] | None" = None) -> None:
        super().__init__(message)
        self.call = call


class Ended(ModuleError):
    """The module's process ended, with why."""


async def in_a_thread(name: str, call: Callable[[], T]) -> T:
    """Run something that may never return in a thread that ends with the daemon: it doesn't hold up its stop, and
    takes no thread from others."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()

    def finish(result: T | None, error: Exception | None) -> None:
        if done.done():
            return
        if error is None:
            done.set_result(result)  # type: ignore[arg-type]
        else:
            done.set_exception(error)

    def work() -> None:
        result, error = None, None
        try:
            result = call()
        except Exception as wrong:
            error = wrong
        try:
            loop.call_soon_threadsafe(finish, result, error)
        except RuntimeError:
            # The daemon has stopped meanwhile
            return

    threading.Thread(target=work, name=name, daemon=True).start()
    return await done


class Calls(Protocol):
    """A device's module, wherever it runs."""

    # Whether what it runs in can end by itself
    can_end: bool
    # The call of the module that holds up the others, or the last one that did
    running: "asyncio.Future[Any] | None"

    @property
    def stuck(self) -> bool:
        """Whether a call that holds up the others hasn't returned."""

    @property
    def is_there(self) -> bool:
        """Whether there's an instance of the module to call."""

    def is_async(self, method: str) -> bool: ...

    def rest(self) -> float:
        """Seconds until there can be an instance again, after some that ended by themselves."""

    def hurry(self) -> None:
        """There can be an instance again at once: what waits for one doesn't wait for that time."""

    async def begin(self) -> bool:
        """See to it that there's an instance of the module. True when it's a new one, not set up yet."""

    async def call(
        self, method: str, timeout: float | None, *given: Any, fields: Mapping[str, Any] | None = None
    ) -> Any:
        """Call one of its methods, with the fields of a command for one. Raises TookTooLong, and what it raises."""

    async def run(self, changes: "deque[Change]", timeout: float | None) -> None:
        """A Function's run, with the changes since the last one. Each it took is taken off them."""

    def refresh(self) -> None:
        """The device's live options or its log level are others now: the module has them from its next call."""

    def stop(self) -> None:
        """The device is being stopped: the module is told."""

    def go_on(self) -> None:
        """For an Action that was told to end its run: its next one begins."""

    async def start_over(self) -> None:
        """Give up the instance: the next call of begin() makes another. Not while it's stuck."""

    async def cut_off(self, why: str) -> bool:
        """End what's still running of it. False where that can't be done."""

    async def close(self) -> None:
        """The device has stopped, and nothing of its module is called any more."""


class Here:
    """A module of Mycodo's own, in the daemon. A thread can't be stopped from outside: a call in it that
    takes longer than its time goes on, and nothing else of the module is called until it returns."""

    can_end = False

    def __init__(self, module: LoadedModule, context: DeviceContext) -> None:
        self._module, self._context = module, context
        self.instance: Module | None = None
        self.running: asyncio.Future[Any] | None = None
        # The device's own thread, started with the first call: one that doesn't return (a listen()
        # doesn't while its device runs) never keeps another device waiting
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"module-{context.device.id}")

    @property
    def stuck(self) -> bool:
        return self.running is not None and not self.running.done()

    @property
    def is_there(self) -> bool:
        return self.instance is not None

    def is_async(self, method: str) -> bool:
        return inspect.iscoroutinefunction(getattr(self._module.cls, method))

    def rest(self) -> float:
        return 0.0

    def hurry(self) -> None:
        pass

    async def begin(self) -> bool:
        if self.instance is not None:
            return False
        assert self._module.cls is not None
        self.instance = self._module.cls(self._context)
        return True

    async def call(
        self, method: str, timeout: float | None, *given: Any, fields: Mapping[str, Any] | None = None
    ) -> Any:
        assert self.instance is not None
        return await self._do(
            functools.partial(getattr(self.instance, method), *given, **(fields or {})), timeout, method
        )

    async def run(self, changes: "deque[Change]", timeout: float | None) -> None:
        function, context = self.instance, self._context
        assert isinstance(function, Function)

        def run() -> None:
            while changes and not context.stopping:
                function.changed(changes.popleft())
            if not context.stopping:
                function.run()

        await self._do(run, timeout, "run")

    async def _do(self, method: Callable[[], Any], timeout: float | None, name: str) -> Any:
        took_too_long = f"{name}() didn't finish in {timeout:g} seconds" if timeout is not None else ""
        if inspect.iscoroutinefunction(method):
            # Not asyncio.wait_for: on Python 3.11 it can swallow the cancellation of a device
            # being stopped, when the call finishes at the same moment
            limit = asyncio.timeout(timeout)
            try:
                async with limit:
                    return await method()
            except TimeoutError:
                if limit.expired():
                    raise TookTooLong(took_too_long) from None
                raise
        if self.stuck:
            raise ModuleError(BUSY)
        call = self.running = asyncio.get_running_loop().run_in_executor(self._thread, method)
        # A call nobody waits for any more (its device was stopped, or it ran past its limit) may
        # still fail. That's taken note of here, so it doesn't surface later as an error of the loop.
        call.add_done_callback(seen)
        done, _ = await asyncio.wait({call}, timeout=timeout)
        if not done:
            raise TookTooLong(took_too_long, call)
        return call.result()

    def refresh(self) -> None:
        # It has the context's own
        pass

    def stop(self) -> None:
        # It looks at ``self.stopping``, which is the context's
        pass

    def go_on(self) -> None:
        pass

    async def start_over(self) -> None:
        self.instance = None

    async def cut_off(self, why: str) -> bool:
        return False

    async def close(self) -> None:
        self._thread.shutdown(wait=False)


def seen(call: "asyncio.Future[Any]") -> None:
    if not call.cancelled():
        call.exception()
