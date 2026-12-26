"""A module in a process of its own, from the daemon's side: for every module that isn't Mycodo's own.

The service (see ``mycodo.isolation``) starts the process, and the daemon talks to it directly. Its file
is loaded there and its methods are called there. What it asks for through ``self`` is answered here.

A call that takes too long ends with the process, so a device with one is never stuck: the next call
starts another. So does one after the process ended by itself, whatever ended it.
"""

import asyncio
import contextlib
import dataclasses
import itertools
import json
import logging
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any

from mycodo.daemon.calling import BUSY, TookTooLong, seen
from mycodo.daemon.context import OWN_KEYS, DeviceContext
from mycodo.daemon.questions import AT_ONCE, Questions
from mycodo.isolation import wire
from mycodo.isolation.service import Modules, Process, ServiceError
from mycodo.module import Change, ModuleError
from mycodo.module.loading import ModuleLoadError, Problem, read_file
from mycodo.registry import LoadedModule
from mycodo.registry import options as option_tools
from mycodo.services.devices import RUN_KEY

# Seconds loading a module's file can take: what it imports at the top is loaded with it
LOAD_TIMEOUT = 60.0
# Seconds an async def method has to end once it's cancelled, before its process is ended
CANCEL_TIMEOUT = 2.0
# Seconds a process can leave what it's sent unread, and that the reason it ended is waited for
SEND_TIMEOUT, WHY_TIMEOUT = 10.0, 2.0
# Seconds in which what a process said before it ended is still read
LAST_WORDS = 0.5
# What one process can ask in a second, and at once after it was quiet: questions, and bytes of them
QUESTIONS, QUESTIONS_AT_ONCE = 200.0, 1000.0
BYTES, BYTES_AT_ONCE = 2_000_000.0, 8_000_000.0
# A stored value counts as this many questions
VALUE_COUNTS = 2
# Lines a second in the log, and at once. More are left out.
LINES, LINES_AT_ONCE = 100.0, 500.0
# Bytes of a message that take long enough to read that it isn't done on the loop
LONG = 16384
CHANGED = "Its file has changed since Mycodo read it: restart Mycodo to use it as it is now"


class Ended(ModuleError):
    """The module's process ended, with why."""


class Allowance:
    """So much a second, and so much at once after a quiet time."""

    def __init__(self, a_second: float, at_once: float) -> None:
        self._a_second, self._most = a_second, at_once
        self._left, self._at = at_once, asyncio.get_running_loop().time()

    def take(self, amount: float = 1.0) -> float:
        """Use some of it. Returns the seconds until that's made up for: 0 while there's some left."""
        now = asyncio.get_running_loop().time()
        self._left = min(self._most, self._left + (now - self._at) * self._a_second) - amount
        self._at = now
        return max(0.0, -self._left / self._a_second)

    def has(self) -> bool:
        """Use one if there's one left."""
        self.take(0)
        if self._left < 1:
            return False
        self._left -= 1
        return True


class Guest:
    """One process, for as long as it runs."""

    def __init__(self, modules: Modules, process: Process, context: DeviceContext) -> None:
        self._modules, self._process, self._context = modules, process, context
        self._loop = asyncio.get_running_loop()
        self._questions = Questions(context)
        self._numbers = itertools.count(1)
        self._calls: dict[int, asyncio.Future[Any]] = {}
        self._room = asyncio.Semaphore(AT_ONCE)
        self._answers: set[asyncio.Task[None]] = set()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reading: asyncio.Task[None] | None = None
        self._ending: asyncio.Task[None] | None = None
        self._asked, self._sent = Allowance(QUESTIONS, QUESTIONS_AT_ONCE), Allowance(BYTES, BYTES_AT_ONCE)
        self._lines, self._left_out = Allowance(LINES, LINES_AT_ONCE), 0
        # Told of each change a Function took
        self.on_change_taken: Callable[[], None] | None = None
        # Why it ended, once it has. And what it asked of the hardware that hasn't returned since.
        self.ended: asyncio.Future[str] = self._loop.create_future()
        self.left: asyncio.Future[Any] | None = None

    @property
    def over(self) -> bool:
        return self._ending is not None

    async def open(self) -> None:
        self._reader, self._writer = await asyncio.open_unix_connection(sock=self._process.connection)
        self._reading = self._loop.create_task(self._read(), name=f"guest-{self._context.device.id}")
        # Its connection closes when it ends. When the service is lost, this is what ends it.
        self._process.ended.add_done_callback(lambda ended: self._loop.call_later(LAST_WORDS, self.end, ended.result()))

    # What it's told

    def ask(self, message: Mapping[str, Any]) -> tuple[int, "asyncio.Future[Any]"]:
        """Have it do something. Returns the number that's known by, and what comes of it."""
        number, answer = next(self._numbers), self._loop.create_future()
        answer.add_done_callback(seen)
        self._calls[number] = answer
        self.tell({"id": number, **message})
        return number, answer

    def tell(self, message: Mapping[str, Any]) -> None:
        if self._writer is not None and not self.over:
            self._writer.write(wire.pack(message, wire.MOST_TO_A_MODULE))

    async def _send(self, answer: Mapping[str, Any]) -> None:
        """Send an answer, and wait until there's room for the next."""
        try:
            value = answer.get("value")
            if isinstance(value, list) and len(value) > 1000:
                packed = await asyncio.to_thread(wire.pack, answer, wire.MOST_TO_A_MODULE)
            else:
                packed = wire.pack(answer, wire.MOST_TO_A_MODULE)
        except wire.WireError as error:
            packed = wire.pack({"answer": answer["answer"], "error": wire.error_out(ModuleError(str(error)))})
        if self._writer is None or self.over:
            return
        self._writer.write(packed)
        try:
            async with asyncio.timeout(SEND_TIMEOUT):
                await self._writer.drain()
        except TimeoutError:
            self.end(f"Its process didn't read what it was sent for {SEND_TIMEOUT:g} seconds, so it was ended")
        except OSError:
            # It has ended: whoever reads finds out why
            pass

    # What it says

    async def _read(self) -> None:
        assert self._reader is not None
        try:
            while True:
                size = wire.length(await self._reader.readexactly(wire.HEADER.size))
                body = await self._reader.readexactly(size)
                message = wire.unpack(body) if size < LONG else await asyncio.to_thread(wire.unpack, body)
                counts = await self._take(message)
                # One that asks too much is read more slowly, and waits by that
                wait = max(self._asked.take(counts), self._sent.take(size))
                if wait > 0:
                    await asyncio.sleep(wait)
        except (asyncio.IncompleteReadError, OSError):
            why = "Its process ended"
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(WHY_TIMEOUT):
                    why = await asyncio.shield(self._process.ended)
        except (wire.WireError, ValueError, TypeError, KeyError, LookupError) as error:
            why = f"Its process sent something that makes no sense, so it was ended: {str(error)[:200]}"
        except Exception as error:
            # A mistake of Mycodo's: the device says so rather than wait for ever
            self._context.log.error("What its process sent failed: %s", error, exc_info=error)
            why = f"What its process sent couldn't be taken in: {type(error).__name__}"
        self.end(why)

    async def _take(self, message: Mapping[str, Any]) -> float:
        """One message. Returns what it counts as, in questions."""
        if "done" in message:
            answer = self._calls.pop(message["done"])
            if not answer.done():
                if "error" in message:
                    answer.set_exception(wire.error_of_a_module(message["error"]))
                elif "problems" in message:
                    problems = [Problem(str(field), str(said)) for field, said in message["problems"]]
                    answer.set_exception(ModuleLoadError(self._context.device.module, problems))
                else:
                    answer.set_result(message["value"])
            return 1
        given = message["given"]
        if not isinstance(given, list):
            raise wire.WireError("What a question is asked with is a list")
        if "tell" in message:
            self._told(message["tell"], given)
            return 1
        number, what = message["ask"], message["what"]
        if not isinstance(number, int) or not isinstance(what, str):
            raise wire.WireError("A question has a number and a name")
        await self._room.acquire()
        answering = self._loop.create_task(self._answer(number, what, given, message.get("on_a_loop") is True))
        self._answers.add(answering)
        answering.add_done_callback(self._answers.discard)
        stored = given[0] if what == "store" and given else ()
        return 1 + VALUE_COUNTS * (len(stored) if isinstance(stored, Mapping) else 0)

    async def _answer(self, number: int, what: str, given: list[Any], on_a_loop: bool) -> None:
        try:
            answer: dict[str, Any] = {"answer": number}
            try:
                answer["value"] = await self._questions.answer(what, given, on_a_loop)
            except Exception as error:
                answer["error"] = wire.error_out(error)
            await self._send(answer)
        finally:
            self._room.release()

    def _told(self, what: Any, given: list[Any]) -> None:
        if what == "took_change":
            if self.on_change_taken is not None:
                self.on_change_taken()
        elif what == "log":
            level, text, trace = given
            if not self._lines.has():
                self._left_out += 1
                return
            log = self._context.log
            if self._left_out:
                log.warning("%d lines of its log were left out: more than %g a second", self._left_out, LINES)
                self._left_out = 0
            known = max(logging.DEBUG, min(logging.CRITICAL, int(level)))
            log.log(known, "%s%s", str(text)[: wire.SAID_MOST * 2], f"\n{trace[-wire.TRACE_MOST :]}" if trace else "")
        else:
            raise wire.WireError("It said something that isn't known")

    # Its end

    def end(self, why: str) -> "asyncio.Task[None]":
        """End it, with everything it started. The task is done once nothing of it is left."""
        if self._ending is None:
            self._ending = self._loop.create_task(self._end(why))
        return self._ending

    async def _end(self, why: str) -> None:
        if self._reading is not None and not self._reading.done():
            self._reading.cancel()
        if self._writer is not None:
            self._writer.transport.abort()
        else:
            self._process.connection.close()
        # What waits for a pin's edges ends then
        self._context.halted = True
        try:
            await self._modules.end(self._process)
        except ServiceError as error:
            self._context.log.warning("Its process couldn't be ended: %s", error)
        # A switch that has begun is finished, and what hadn't begun isn't any more
        self.left = await self._questions.finish()
        if self._left_out:
            self._context.log.warning("%d lines of its log were left out", self._left_out)
        for answer in self._calls.values():
            if not answer.done():
                answer.set_exception(Ended(why))
        self._calls.clear()
        self.ended.set_result(why)


class Apart:
    """A device's module in a process of its own: a new one whenever the last one has ended."""

    def __init__(self, module: LoadedModule, context: DeviceContext, modules: Modules) -> None:
        self._module, self._context, self._modules = module, context, modules
        self.running: asyncio.Future[Any] | None = None
        # Told when the process ended while nothing was called of it, with why
        self.on_ended: Callable[[str], None] | None = None
        self._guest: Guest | None = None
        # Calls somebody waits for, who's told when the process ends
        self._waited_for = 0

    @property
    def stuck(self) -> bool:
        return self.running is not None and not self.running.done()

    @property
    def is_there(self) -> bool:
        return self._guest is not None and not self._guest.over

    def is_async(self, method: str) -> bool:
        return self._module.methods.get(method, False)

    async def begin(self) -> bool:
        if self.is_there:
            return False
        if self._guest is not None:
            # Its end is under way
            await asyncio.shield(self._guest.end(""))
            self._guest = None
        if self.stuck:
            raise ModuleError("What its last process asked of the hardware hasn't returned yet")
        if self._module.path is None:
            raise ModuleError("Modules of installed packages aren't run by this version yet")
        text = await asyncio.to_thread(read_file, self._module.path)
        process = await self._modules.start(self._context.device.id)
        self._context.halted = False
        guest = Guest(self._modules, process, self._context)
        try:
            await guest.open()
            await self._load(guest, text)
        except BaseException:
            await asyncio.shield(guest.end("It wasn't loaded"))
            self.running = guest.left or self.running
            raise
        self._guest = guest
        guest.ended.add_done_callback(lambda ended: self._it_ended(guest, ended.result()))
        if self._context.stopping:
            self.stop()
        return True

    async def _load(self, guest: Guest, text: str) -> None:
        declared, path = self._module.declaration, str(self._module.path)
        said = await self._answer_to(guest, {"do": "load", "text": text, "path": path}, "Loading its file")
        if not isinstance(said, dict) or said.get("declaration") != json.loads(json.dumps(dict(declared))):
            raise ModuleError(CHANGED)
        use = {"do": "use", "units": self._context.units.own(), "device": self._device()}
        said = await self._answer_to(guest, use, "Its __init__()")
        if not isinstance(said, dict) or said.get("methods") != dict(self._module.methods):
            raise ModuleError(CHANGED)

    async def _answer_to(self, guest: Guest, message: Mapping[str, Any], what: str) -> Any:
        _, answer = guest.ask(message)
        try:
            async with asyncio.timeout(LOAD_TIMEOUT):
                return await answer
        except TimeoutError:
            raise ModuleError(f"{what} didn't finish in {LOAD_TIMEOUT:g} seconds") from None

    def _device(self) -> dict[str, Any]:
        """What the module knows of its device."""
        context = self._context
        return {
            "log_level": context.device.log_level,
            "options": option_tools.finished(context.options),
            "channels": [
                {**vars(channel), "options": option_tools.finished(channel.options)}
                for channel in context.channels.values()
            ],
            "measurements": [dataclasses.asdict(measurement) for measurement in context.measurements.values()],
            "state": {key: value for key, value in context.state.items() if not key.startswith(OWN_KEYS)},
            "run_state": {
                key.removeprefix(RUN_KEY): value for key, value in context.state.items() if key.startswith(RUN_KEY)
            },
        }

    async def call(
        self, method: str, timeout: float | None, *given: Any, fields: Mapping[str, Any] | None = None
    ) -> Any:
        if method not in self._module.methods:
            # Its base class's, which does nothing
            return None
        message: dict[str, Any] = {"do": "call", "method": method, "given": given}
        if fields is not None:
            message["fields"] = {name: option_tools.finished(value) for name, value in fields.items()}
        return await self._call(message, timeout, method)

    async def run(self, changes: "deque[Change]", timeout: float | None) -> None:
        assert self._guest is not None

        def taken() -> None:
            if changes:
                changes.popleft()

        self._guest.on_change_taken = taken
        await self._call({"do": "call", "method": "run", "changes": list(changes)}, timeout, "run")

    async def _call(self, message: Mapping[str, Any], timeout: float | None, method: str) -> Any:
        guest = self._guest
        if guest is None or guest.over:
            raise ModuleError("Its process has ended")
        is_async = self.is_async(method)
        if self.stuck and not is_async:
            raise ModuleError(BUSY)
        number, answer = guest.ask(message)
        if not is_async:
            self.running = answer
        too_long = f"{method}() didn't finish in {timeout:g} seconds" if timeout is not None else ""
        ended = f"{too_long}, so its process was ended"
        if timeout is not None and not is_async:
            # Also when nobody waits for it any more: it doesn't hold up the device for ever
            its_time = asyncio.get_running_loop().call_later(timeout, self._its_time_is_over, guest, answer, ended)
            answer.add_done_callback(lambda _: its_time.cancel())
        self._waited_for += 1
        try:
            if is_async:
                return await self._async_call(guest, number, answer, timeout, too_long)
            await asyncio.wait({answer})
            return answer.result()
        except Ended as error:
            if str(error) == ended:
                raise TookTooLong(ended) from None
            raise
        finally:
            self._waited_for -= 1

    async def _async_call(
        self, guest: Guest, number: int, answer: "asyncio.Future[Any]", timeout: float | None, too_long: str
    ) -> Any:
        try:
            done, _ = await asyncio.wait({answer}, timeout=timeout)
        except asyncio.CancelledError:
            await self._cancel(guest, number, answer)
            raise
        if done:
            return answer.result()
        await self._cancel(guest, number, answer)
        if not answer.cancelled() and answer.exception() is None:
            # It finished instead of ending
            return answer.result()
        raise TookTooLong(too_long + (", so its process was ended" if guest.over else ""))

    async def _cancel(self, guest: Guest, number: int, answer: "asyncio.Future[Any]") -> None:
        """Cancel an async def method. One that goes on all the same ends with its process."""
        guest.tell({"do": "cancel", "id": number})
        await asyncio.wait({answer}, timeout=CANCEL_TIMEOUT)
        if not answer.done():
            await asyncio.shield(guest.end("A method of it went on after it was cancelled, so its process was ended"))

    def _its_time_is_over(self, guest: Guest, answer: "asyncio.Future[Any]", why: str) -> None:
        if not answer.done():
            guest.end(why)

    def _it_ended(self, guest: Guest, why: str) -> None:
        if guest.left is not None:
            self.running = guest.left
        if self._guest is guest and why and not self._waited_for and self.on_ended is not None:
            self.on_ended(why)

    def stop(self) -> None:
        if self._guest is not None:
            self._guest.tell({"do": "stop"})

    async def start_over(self) -> None:
        guest, self._guest = self._guest, None
        if guest is not None:
            await asyncio.shield(guest.end(""))

    async def cut_off(self, why: str) -> bool:
        if self._guest is not None:
            await asyncio.shield(self._guest.end(why))
        return not self.stuck

    async def close(self) -> None:
        await self.start_over()
