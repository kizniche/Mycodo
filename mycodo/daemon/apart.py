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
import math
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any

from mycodo.daemon.calling import BUSY, Ended, TookTooLong, seen
from mycodo.daemon.context import OWN_KEYS, DeviceContext
from mycodo.daemon.libraries import TYPED, Libraries
from mycodo.daemon.questions import AT_ONCE, Questions
from mycodo.daemon.runner import in_words
from mycodo.isolation import wire
from mycodo.isolation.service import Modules, Process, ServiceError
from mycodo.module import Change, ModuleError
from mycodo.module.loading import ModuleLoadError, Problem, read_file
from mycodo.registry import LoadedModule
from mycodo.registry import options as option_tools
from mycodo.registry.loader import digest
from mycodo.services.devices import RUN_KEY
from mycodo.text import sound

# Seconds loading a module's file can take: what it imports at the top is loaded with it
LOAD_TIMEOUT = 60.0
# Seconds an async def method has to end once it's cancelled, before its process is ended
CANCEL_TIMEOUT = 2.0
# Seconds a process can leave what it's sent unread, and that the reason it ended is waited for
SEND_TIMEOUT, WHY_TIMEOUT = 10.0, 2.0
# Seconds in which what a process said before it ended is still read
LAST_WORDS = 0.5
# What one process can ask in a second, and at once after it was quiet: questions, and bytes of them.
# A question takes about 0.9 ms of a Raspberry Pi 4's processor, so this is a fifth of one of its cores.
QUESTIONS, QUESTIONS_AT_ONCE = 200.0, 1000.0
BYTES, BYTES_AT_ONCE = 2_000_000.0, 8_000_000.0
# How many questions a stored value counts as besides its store(), and a save of the state (7 ms)
VALUE_COUNTS, SAVE_COUNTS = 0.25, 7
# Seconds a call gets at most for those its process was made to wait
WAITED_MOST = 900.0
# The same for a Function's run: what it asked for goes on for as long as that lasts
WAITED_MOST_IN_A_RUN = 60.0
# A process that ran for less than so many seconds ended early. The second in a row waits so long for
# the next, and each after it twice as long, up to the most.
EARLY, AGAIN_AFTER, AGAIN_MOST = 300.0, 5.0, 300.0
# Lines a second in the log, and at once. More are left out.
LINES, LINES_AT_ONCE = 100.0, 500.0
# Bytes of a message that take long enough to read that it isn't done on the loop
LONG = 16384
# Seconds one process's messages are read for before everything else in the daemon has its turn: what it
# sent in one go is there to be read without a wait, a hundred lines of its log and more
READS_FOR = 0.005
CHANGED = "Its file has changed since Mycodo read it: restart Mycodo to use it as it is now"
NOT_THE_SAME = "What it declares has to be the same each time its file is read, and isn't: {}"


class Allowance:
    """So much a second, and so much at once after a quiet time."""

    def __init__(self, a_second: float, at_once: float) -> None:
        self._a_second, self._most = a_second, at_once
        self._left, self._at = at_once, time.monotonic()

    def take(self, amount: float = 1.0) -> float:
        """Use some of it. Returns the seconds until that's made up for: 0 while there's some left."""
        now = time.monotonic()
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
        context.may_log = self._may_log
        self.began = self._loop.time()
        # Seconds it was made to wait for asking too much, and since when it's waiting now
        self._waited = 0.0
        self._waits_since: float | None = None
        # Told of each change a Function took
        self.on_change_taken: Callable[[], None] | None = None
        # Why it ended, once it has. And what it asked of the hardware that hasn't returned since.
        self.ended: asyncio.Future[str] = self._loop.create_future()
        self.why = ""
        self.left: asyncio.Future[Any] | None = None

    @property
    def over(self) -> bool:
        return self._ending is not None

    @property
    def waited(self) -> float:
        """Seconds it was made to wait for asking too much."""
        return self._waited + (self._loop.time() - self._waits_since if self._waits_since is not None else 0.0)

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
        if self.over:
            answer.set_exception(Ended(self.why or "Its process has ended"))
            return number, answer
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
            since = self._loop.time()
            while True:
                size = wire.length(await self._reader.readexactly(wire.HEADER.size))
                body = await self._reader.readexactly(size)
                message = wire.unpack(body) if size < LONG else await asyncio.to_thread(wire.unpack, body)
                counts = await self._take(message)
                # One that asks too much is read more slowly, and waits by that
                wait = max(self._asked.take(counts), self._sent.take(size))
                if wait > 0:
                    self._waits_since = self._loop.time()
                    await asyncio.sleep(wait)
                    self._waited, self._waits_since = self.waited, None
                    since = self._loop.time()
                elif self._loop.time() - since > READS_FOR:
                    # What's there already is read without a wait, message after message: the others first
                    await asyncio.sleep(0)
                    since = self._loop.time()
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
                    problems = [Problem(sound(str(field)), sound(str(said))) for field, said in message["problems"]]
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
        if what == "store" and given and isinstance(given[0], Mapping):
            return 1 + VALUE_COUNTS * len(given[0])
        return SAVE_COUNTS if what.startswith(("state.", "run_state.")) else 1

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
            known = max(logging.DEBUG, min(logging.CRITICAL, int(level)))
            if self._may_log():
                self._context.log.log(
                    known,
                    "%s%s",
                    str(text)[: wire.SAID_MOST * 2],
                    f"\n{trace[-wire.TRACE_MOST :]}" if trace else "",
                )
        else:
            raise wire.WireError("It said something that isn't known")

    def _may_log(self) -> bool:
        """Whether the log has room for one more line of what it says. What's left out is counted."""
        if not self._lines.has():
            self._left_out += 1
            return False
        if self._left_out:
            left_out, self._left_out = self._left_out, 0
            self._context.log.warning("%d lines of its log were left out: more than %g a second", left_out, LINES)
        return True

    # Its end

    def end(self, why: str) -> "asyncio.Task[None]":
        """End it, with everything it started. The task is done once nothing of it is left."""
        if self._ending is None:
            self.why = why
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


class _Limit:
    """The time a call has. What its process is made to wait meanwhile isn't counted, up to a point."""

    def __init__(self, guest: Guest, method: str, seconds: float, waited_most: float | None = None) -> None:
        self._guest, self._method, self._seconds = guest, method, seconds
        self._waited_most = waited_most if waited_most is not None else WAITED_MOST
        self._loop = asyncio.get_running_loop()
        self._began, self._before = self._loop.time(), guest.waited
        # What's said once it's over and its process was ended for it
        self.why = ""

    @property
    def _waited(self) -> float:
        return min(self._waited_most, self._guest.waited - self._before)

    @property
    def left(self) -> float:
        """Seconds it has left, as it looks now. While its process waits, they don't get fewer."""
        left = self._began + self._seconds + self._waited - self._loop.time()
        return max(left, 0.05) if left > 0 else 0.0

    def __str__(self) -> str:
        waited = f", without the {self._waited:.0f} it was made to wait for asking too much" * (self._waited >= 1)
        return f"{self._method} didn't finish in {self._seconds:g} seconds{waited}"

    async def wait(self, answer: "asyncio.Future[Any]") -> bool:
        """Wait for a call. False when it hasn't finished in its time."""
        while not answer.done() and (left := self.left):
            await asyncio.wait({answer}, timeout=left)
        return answer.done()

    def end_it(self, answer: "asyncio.Future[Any]") -> None:
        """End the process when the call hasn't finished in its time, whether anybody waits for it or not."""
        if answer.done() or self._guest.over:
            return
        if left := self.left:
            self._loop.call_later(left, self.end_it, answer)
        else:
            self.why = f"{self}, so its process was ended"
            self._guest.end(self.why)


class Apart:
    """A device's module in a process of its own: a new one whenever the last one has ended."""

    can_end = True

    def __init__(
        self, module: LoadedModule, context: DeviceContext, modules: Modules, libraries: Libraries | None = None
    ) -> None:
        """
        :param libraries: says which environment has the module's libraries. None: it has none
        """
        self._module, self._context, self._modules, self._libraries = module, context, modules, libraries
        self.running: asyncio.Future[Any] | None = None
        # Told when the process ended by itself or for what it did, with why, and whether something was
        # called of it: whoever called is told too
        self.on_ended: Callable[[str, bool], None] | None = None
        self._guest: Guest | None = None
        # Calls somebody waits for, who's told when the process ends
        self._waited_for = 0
        # The options its process has
        self._options: Any = None
        # Processes in a row that ended early, and when the next can be started
        self._ends, self._again_at = 0, 0.0

    @property
    def stuck(self) -> bool:
        return self.running is not None and not self.running.done()

    @property
    def is_there(self) -> bool:
        return self._guest is not None and not self._guest.over

    def is_async(self, method: str) -> bool:
        return self._module.methods.get(method, False)

    def rest(self) -> float:
        return 0.0 if self.is_there else max(0.0, self._again_at - asyncio.get_running_loop().time())

    def hurry(self) -> None:
        self._again_at = 0.0

    async def begin(self) -> bool:
        if self.is_there:
            return False
        if self._guest is not None:
            # Its end is under way
            await asyncio.shield(self._guest.end(""))
            self._guest = None
        if (rest := self.rest()) > 0:
            raise ModuleError(f"Its process ended {self._ends} times in a row: the next is started in {in_words(rest)}")
        if self.stuck:
            raise ModuleError("What its last process asked of the hardware hasn't returned yet")
        if self._module.path is None:
            raise ModuleError("Modules of installed packages aren't run by this version yet")
        text = await asyncio.to_thread(read_file, self._module.path)
        process = await self._start()
        self._context.halted = False
        guest = Guest(self._modules, process, self._context)
        try:
            await guest.open()
            await self._load(guest, text)
        except BaseException as error:
            await asyncio.shield(guest.end("It wasn't loaded"))
            self.running = guest.left or self.running
            if isinstance(error, Ended):
                self._ended_early(guest)
            raise
        self._guest = guest
        guest.ended.add_done_callback(lambda ended: self._it_ended(guest, ended.result()))
        if self._context.stopping:
            self.stop()
        return True

    async def _start(self) -> Process:
        """A process with the module's libraries. While they're being installed, it waits for them."""
        if self._libraries is None:
            return await self._modules.start(self._context.device.id)
        # Mycodo's own module that runs what a user typed has the libraries for that
        key = (self._module.kind, self._module.id) if self._module.source != "builtin" else TYPED
        if self._libraries.is_waited_for(key):
            self._context.log.info("It's started once its libraries are installed")
        environment = await self._libraries.environment_of(key)
        try:
            return await self._modules.start(self._context.device.id, environment=environment)
        except ServiceError:
            if environment is None:
                raise
        # They can be gone from where they were built, or be others by now: looked at, and built again if so
        self._libraries.doubt(key)
        environment = await self._libraries.environment_of(key)
        return await self._modules.start(self._context.device.id, environment=environment)

    async def _load(self, guest: Guest, text: str) -> None:
        declared, path = self._module.declaration, str(self._module.path)
        said = await self._answer_to(guest, {"do": "load", "text": text, "path": path}, "Loading its file")
        found = said.get("declaration") if isinstance(said, dict) else None
        known = json.loads(json.dumps(dict(declared)))
        same_text = digest(text) == self._module.digest
        if not isinstance(found, dict):
            raise ModuleError("Its process sent no declaration")
        if found != known:
            other = ", ".join(sorted(key for key in found.keys() | known.keys() if found.get(key) != known.get(key)))
            raise ModuleError(NOT_THE_SAME.format(other) if same_text else CHANGED)
        use = {"do": "use", "units": self._context.units.own(), "device": self._device()}
        said = await self._answer_to(guest, use, "Its __init__()")
        if not isinstance(said, dict) or said.get("methods") != dict(self._module.methods):
            raise ModuleError(NOT_THE_SAME.format("the methods of its class") if same_text else CHANGED)

    async def _answer_to(self, guest: Guest, message: Mapping[str, Any], what: str) -> Any:
        limit = _Limit(guest, what, LOAD_TIMEOUT)
        _, answer = guest.ask(message)
        if not await limit.wait(answer):
            raise ModuleError(str(limit))
        return answer.result()

    def _device(self) -> dict[str, Any]:
        """What the module knows of its device."""
        context = self._context
        self._options = context.options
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
        message = {"do": "call", "method": "run", "changes": list(changes)}
        await self._call(message, timeout, "run", WAITED_MOST_IN_A_RUN)

    async def _call(
        self, message: Mapping[str, Any], timeout: float | None, method: str, waited_most: float | None = None
    ) -> Any:
        guest = self._guest
        if guest is None or guest.over:
            raise Ended(guest.why if guest is not None and guest.why else "Its process has ended")
        is_async = self.is_async(method)
        if self.stuck and not is_async:
            raise ModuleError(BUSY)
        limit = _Limit(guest, f"{method}()", timeout if timeout is not None else math.inf, waited_most)
        number, answer = guest.ask(message)
        if not is_async:
            self.running = answer
            if timeout is not None:
                # Also when nobody waits for it any more: it doesn't hold up the device for ever
                its_time = asyncio.get_running_loop().call_later(timeout, limit.end_it, answer)
                answer.add_done_callback(lambda _: its_time.cancel())
        self._waited_for += 1
        try:
            if is_async:
                return await self._async_call(guest, number, answer, limit)
            await asyncio.wait({answer})
            return answer.result()
        except Ended:
            if limit.why:
                raise TookTooLong(limit.why) from None
            raise
        finally:
            self._waited_for -= 1

    async def _async_call(self, guest: Guest, number: int, answer: "asyncio.Future[Any]", limit: _Limit) -> Any:
        try:
            done = await limit.wait(answer)
        except asyncio.CancelledError:
            await self._cancel(guest, number, answer)
            raise
        if done:
            return answer.result()
        too_long = str(limit)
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

    def _it_ended(self, guest: Guest, why: str) -> None:
        if guest.left is not None:
            self.running = guest.left
        # Not one that was ended to start over
        if why and self._ended_early(guest):
            why = f"{why} ({self._ends} times in a row)"
        if self._guest is guest and why and self.on_ended is not None:
            self.on_ended(why, self._waited_for > 0)

    def _ended_early(self, guest: Guest) -> float:
        """Count a process that ended. Returns how long the next one waits."""
        now = asyncio.get_running_loop().time()
        self._ends = self._ends + 1 if now - guest.began < EARLY else 1
        rest = min(AGAIN_MOST, AGAIN_AFTER * 2.0 ** min(self._ends - 2, 20)) if self._ends > 1 else 0.0
        self._again_at = now + rest
        return rest

    def refresh(self) -> None:
        guest, context = self._guest, self._context
        if guest is None or guest.over:
            # The next one begins with them
            return
        guest.tell({"do": "log_level", "level": context.device.log_level})
        if context.options != self._options:
            self._options = context.options
            guest.ask({"do": "options", "options": option_tools.finished(context.options)})

    def stop(self) -> None:
        if self._guest is not None:
            self._guest.tell({"do": "stop"})

    def go_on(self) -> None:
        if self._guest is not None and not self._guest.over:
            self._guest.tell({"do": "go_on"})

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
