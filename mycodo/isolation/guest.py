"""The program in a module's own process: it runs one module, and is all the module can reach of Mycodo.

It's told what to do over one connection, and asks over the same one. Three threads at least:

- The main thread reads what arrives, so an answer or a stop gets through whatever the module does.
- The module's plain ``def`` methods run in one thread, one at a time, as they would in the daemon.
- Its ``async def`` methods run on a loop in another, started with the first one.

What the module does with ``self`` is a question to the daemon, and the thread that asked waits for
the answer. When the connection closes the process ends: nothing of a module's goes on without the daemon.

Nothing but Python's own library is used here, so a module can have any version of any other. The daemon
checks what a module declares and what a user sets, and the values arrive finished.
"""

import asyncio
import contextlib
import functools
import importlib
import io
import itertools
import json
import logging
import os
import queue
import resource
import signal
import socket
import sys
import threading
import traceback
from collections.abc import Callable, Iterator, Mapping, MutableMapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType, ModuleType, SimpleNamespace
from typing import Any, NoReturn

import mycodo
from mycodo.isolation import libraries, wire
from mycodo.module import About, Answer, Change, Function, MethodAnswer, Module, ModuleError, Reading
from mycodo.module.hardware import Bytes
from mycodo.module.loading import (
    ModuleLoadError,
    Problem,
    declaration_of,
    find_class,
    methods_of,
    run_entry_point,
    run_text,
)
from mycodo.module.program import Run
from mycodo.units import Units

# Bytes of a thread's stack. The usual 8 MB each counts against what a module may use of the memory.
STACK = 1024 * 1024
# Characters of one line in the log
LINE_MOST = 8000


class Guest:
    """One module's process, from its side."""

    def __init__(self, connection: socket.socket) -> None:
        self._connection, self._reading = connection, connection.makefile("rb")
        self._sending = threading.Lock()
        self._numbers = itertools.count(1)
        self._waiting: dict[int, tuple[threading.Event, list[Any]]] = {}
        self._work: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: dict[int, asyncio.Task[Any]] = {}
        # The module that was run, what it declares and where it's from. Then its class, once that was checked.
        self._ran: tuple[ModuleType, Any, str] | None = None
        self._cls: type[Module] | None = None
        self._methods: dict[str, bool] = {}
        self._instance: Module | None = None
        self.context: GuestContext | None = None
        # Why no module can be loaded here, when its libraries can't be used
        self.unusable = ""

    # The connection

    def serve(self) -> NoReturn:
        """Do what's asked until the connection closes. The process ends with it."""
        threading.Thread(target=self._work_off, name="module", daemon=True).start()
        while True:
            header = self._read(wire.HEADER.size)
            self._take(wire.unpack(self._read(wire.length(header, wire.MOST_TO_A_MODULE))))

    def _read(self, count: int) -> bytes:
        try:
            read = self._reading.read(count)
        except OSError:
            read = b""
        if len(read) < count:
            # At once, whatever the module's threads are in the middle of
            os._exit(0)
        return read

    def _send(self, message: Mapping[str, Any]) -> None:
        packed = wire.pack(message)
        try:
            with self._sending:
                self._connection.sendall(packed)
        except OSError:
            os._exit(0)

    def ask(self, what: str, *given: Any) -> Any:
        """A question to the daemon, and its answer. Raises what it raised there."""
        number, answered, answer = next(self._numbers), threading.Event(), []  # type: ignore[var-annotated]
        self._waiting[number] = (answered, answer)
        try:
            self._send({"ask": number, "what": what, "given": given, "on_a_loop": self.on_the_loop()})
        except wire.WireError as error:
            del self._waiting[number]
            raise ModuleError(str(error)) from None
        answered.wait()
        message = answer[0]
        if "error" in message:
            raise wire.error_for_a_module(message["error"])
        return message.get("value")

    def tell(self, what: str, *given: Any) -> None:
        """Something the daemon doesn't answer."""
        with contextlib.suppress(wire.WireError):
            self._send({"tell": what, "given": given})

    def on_the_loop(self) -> bool:
        """Whether this is called from an async def method."""
        try:
            return asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    def _take(self, message: dict[str, Any]) -> None:
        """One message. In the main thread: nothing of the module is run here."""
        if "answer" in message:
            waiting = self._waiting.pop(message["answer"], None)
            if waiting is not None:
                waiting[1].append(message)
                waiting[0].set()
            return
        do, number = message["do"], message.get("id", 0)
        if do == "cancel":
            task = self._tasks.get(number)
            if task is not None and self._loop is not None:
                self._loop.call_soon_threadsafe(task.cancel)
        elif do == "stop":
            if self.context is not None:
                self.context.stopped.set()
        elif do == "go_on":
            # For an Action that was asked to end its run: the next one begins
            if self.context is not None:
                self.context.stopped.clear()
        elif do == "log_level":
            _set_level(str(message["level"]))
        elif do == "call" and self._is_async(message["method"]):
            self._call_async(number, message)
        else:
            # The others are the module's own code, in its thread
            work = {
                "load": self._load,
                "try": self._try,
                "use": self._use,
                "check": self._check,
                "options": self._options,
                "call": self._call,
            }[do]
            self._work.put(functools.partial(self._answered, number, functools.partial(work, message)))

    def _work_off(self) -> None:
        while True:
            # Whatever one piece of work does, the next has its turn
            with contextlib.suppress(BaseException):
                self._work.get()()

    def _answered(self, number: int, work: Callable[[], Any]) -> None:
        """Do something, and send what came of it."""
        try:
            sent = {"done": number, "value": work()}
        except ModuleLoadError as error:
            problems = [[problem.field, problem.message] for problem in error.problems]
            sent = {"done": number, "problems": problems}
        except BaseException as error:
            # Also a SystemExit: a module that calls sys.exit() has failed, and isn't left without an answer
            sent = {"done": number, "error": _error(error)}
        try:
            self._send(sent)
        except wire.WireError as error:
            self._send({"done": number, "error": wire.error_out(ModuleError(f"What it returned: {error}"))})
        except BaseException as error:
            # A value with code of its own that failed when it was looked at
            self._send({"done": number, "error": wire.error_out(error)})

    # What's asked of the module

    def _try(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """Import what modules name as the libraries they use, to see that an environment can be used before
        any of them is started with it. Finding the libraries has run already what they run when they're found."""
        if self.unusable:
            raise ModuleError(self.unusable)
        names = message["imports"]
        for name in names:
            if not isinstance(name, str) or not all(part.isidentifier() for part in name.split(".")):
                raise ModuleError(f"{str(name)[:100]!r} isn't the name of something to import")
            try:
                importlib.import_module(name)
            except BaseException as error:
                raise ModuleError(f"import {name}: {type(error).__name__}: {error}") from None
        return {"imported": len(names)}

    def _load(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """Run the module's file. Returns what it declares, for the daemon to check."""
        if self.unusable:
            where = message.get("entry_point") or message["path"]
            raise ModuleLoadError(where, [Problem("libraries", self.unusable)])
        if "entry_point" in message:
            where = message["entry_point"]
            namespace = run_entry_point(where)
        else:
            where = message["path"]
            namespace = run_text(message["text"], Path(where))
        declaration = declaration_of(namespace, where)
        self._ran = (namespace, declaration, where)
        return {"declaration": _plain(declaration, where)}

    def _use(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """What it declares is right: find its class, and make one for a device when there's one."""
        assert self._ran is not None
        self._cls = find_class(*self._ran)
        self._cls.declaration = MappingProxyType(dict(self._ran[1]))
        self._methods = methods_of(self._cls, self._ran[1])
        device = message.get("device")
        if device is not None:
            _set_level(device["log_level"])
            self.context = GuestContext(self, device, Units.with_own(message["units"]))
            self._instance = self._cls(self.context)
        return {"methods": self._methods}

    def _check(self, message: Mapping[str, Any]) -> Any:
        """validate(), upgrade_options() and find(), which need no device."""
        assert self._cls is not None
        if "find" in message:
            return [[str(value), str(shown)] for value, shown in self._cls.find(message["find"])]
        if "version" in message:
            return self._cls.upgrade_options(message["version"], message["options"])
        self._cls.validate(message["options"])
        return None

    def _options(self, message: Mapping[str, Any]) -> None:
        """Other values of live options, taken up between two runs."""
        assert self.context is not None
        self.context.options = message["options"]

    def _is_async(self, method: str) -> bool:
        return self._methods.get(method, False)

    def _given(self, message: Mapping[str, Any]) -> Callable[[], Any]:
        """The module's method with what it's given."""
        if self._instance is None:
            raise ModuleError("The module wasn't loaded for a device")
        # The fields of a command, or what any other method is given
        method = getattr(self._instance, message["method"])
        return functools.partial(method, *message.get("given", ()), **dict(message.get("fields", ())))

    def _call(self, message: Mapping[str, Any]) -> Any:
        if "changes" in message:
            return self._run(message["changes"])
        said = self._given(message)()
        # What a command says is text, whatever it returned
        return said if said is None or "fields" not in message else str(said)

    def _run(self, changes: Sequence[Change]) -> None:
        """A Function's run, with the changes since the last one. The daemon is told of each as it's given:
        one that hadn't its turn is given to the next run."""
        function, context = self._instance, self.context
        assert isinstance(function, Function) and context is not None
        for change in changes:
            if context.stopping:
                return
            self.tell("took_change")
            function.changed(change)
        if not context.stopping:
            function.run()

    def _call_async(self, number: int, message: Mapping[str, Any]) -> None:
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            threading.Thread(target=self._loop.run_forever, name="module-loop", daemon=True).start()
        self._loop.call_soon_threadsafe(self._begin, number, message)

    def _begin(self, number: int, message: Mapping[str, Any]) -> None:
        assert self._loop is not None
        task = self._loop.create_task(self._do_async(number, message))
        self._tasks[number] = task
        task.add_done_callback(lambda _: self._tasks.pop(number, None))

    async def _do_async(self, number: int, message: Mapping[str, Any]) -> None:
        try:
            said = await self._given(message)()
        except BaseException as error:
            failed = error
            self._answered(number, lambda: _raise(failed))
        else:
            self._answered(number, lambda: said if said is None or "fields" not in message else str(said))


class GuestContext:
    """What ``self`` offers a module, answered by the daemon. It does what the daemon's own DeviceContext does."""

    def __init__(self, guest: Guest, device: Mapping[str, Any], units: Units) -> None:
        self._guest = guest
        self.options: Any = device["options"]
        self.channels: Mapping[int, Any] = {
            channel["number"]: SimpleNamespace(**channel) for channel in device["channels"]
        }
        self.measurements: Mapping[int, Any] = {
            measurement["channel"]: SimpleNamespace(**measurement) for measurement in device["measurements"]
        }
        self.log: logging.Logger = logging.getLogger("mycodo.device")
        self.units = units
        self.state = GuestState(guest, "state", device["state"])
        self.run_state = GuestState(guest, "run_state", device["run_state"])
        self.outputs = GuestOutputs(guest)
        self.devices = GuestDevices(guest)
        self.bus = GuestBus(guest)
        self.stopped = threading.Event()

    @property
    def stopping(self) -> bool:
        return self.stopped.is_set()

    def sleep(self, seconds: float) -> None:
        if self._guest.on_the_loop():
            raise ModuleError("sleep() is for a plain def method. In an async def one: await asyncio.sleep(seconds)")
        self.stopped.wait(seconds)

    def latest(self, measurement: Any, max_age: timedelta | float | None = None) -> float | None:
        newest = self.reading(measurement, max_age)
        return None if newest is None else newest.value

    def reading(self, measurement: Any, max_age: timedelta | float | None = None) -> Reading | None:
        found: Reading | None = self._guest.ask("reading", _id(measurement, "measurement"), max_age)
        return found

    def method(self, option: Any) -> MethodAnswer:
        return MethodAnswer.from_plain(self._guest.ask("method", None if option is None else _id(option, "method")))

    def tracked(self, name: str) -> MethodAnswer:
        return MethodAnswer.from_plain(self._guest.ask("tracked", str(name)))

    def program(self, option: Any) -> Run:
        named = "" if option is None else _id(option, "method")
        return Run(lambda do, given: self._guest.ask("program", named, do, dict(given)))

    def history(
        self, measurement: Any, since: datetime, until: datetime | None = None, every: timedelta | None = None
    ) -> list[tuple[datetime, float]]:
        points = self._guest.ask("history", _id(measurement, "measurement"), since, until, every)
        return [(time, value) for time, value in points]

    def store(self, values: Mapping[int, float], time: datetime | None = None, late: bool = False) -> None:
        self._guest.ask("store", values, time, late)

    def problem(self, message: str) -> None:
        self._guest.ask("problem", str(message))

    def run_again(self, when: float | datetime) -> None:
        self._guest.ask("run_again", when)

    def show(self, text: str, details: Mapping[str, Any] | None = None) -> None:
        self._guest.ask("show", str(text), dict(details or {}))

    def waiting(self, why: str) -> None:
        self._guest.ask("waiting", str(why))

    @property
    def on_time(self) -> bool:
        return bool(self._guest.ask("on_time"))

    def stand_down(self, why: str) -> None:
        self._guest.ask("stand_down", str(why))

    def save_options(self, values: Mapping[str, Any]) -> Any:
        return self._guest.ask("save_options", dict(values))

    def stored_in(self, measurement: Any) -> str | None:
        unit: str | None = self._guest.ask("stored_in", _id(measurement, "measurement"))
        return unit

    def name_of(self, chosen: Any) -> str:
        for kind in ("measurement", "channel", "device"):
            chosen = getattr(chosen, kind, chosen)
        return str(self._guest.ask("name_of", str(chosen)))

    def with_unit(self, measurement: Any, value: float, difference: bool = False, per: bool = False) -> str:
        of = _id(measurement, "measurement")
        return str(self._guest.ask("with_unit", of, float(value), bool(difference), bool(per)))

    @property
    def period(self) -> float | None:
        period: float | None = self._guest.ask("period")
        return period

    @property
    def clock_right(self) -> bool:
        return bool(self._guest.ask("clock_right"))

    def send_message(
        self, text: str, title: str = "", by: Sequence[str] = (), to: Sequence[str] = (), needed: str = ""
    ) -> str:
        if isinstance(by, str) or isinstance(to, str):
            raise ModuleError('send_message() takes lists: by=["email"]')
        ways, recipients = [str(one) for one in by], [str(one) for one in to]
        return str(self._guest.ask("send_message", str(text), str(title), ways, recipients, str(needed)))

    def run_actions(self, which: str, values: Mapping[str, Any]) -> bool:
        return bool(self._guest.ask("run_actions", str(which), dict(values)))

    def run_actions_in_order(self, lists: Sequence[tuple[str, Mapping[str, Any]]]) -> None:
        self._guest.ask("run_actions_in_order", [[str(which), dict(values)] for which, values in lists])

    def end_actions(self) -> None:
        self._guest.ask("end_actions")


class GuestState(MutableMapping[str, Any]):
    """``self.state`` and ``self.run_state``: kept here, and saved by the daemon when a value is assigned."""

    def __init__(self, guest: Guest, name: str, values: Mapping[str, Any]) -> None:
        self._guest, self._name, self._values = guest, name, dict(values)

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def __setitem__(self, key: str, value: Any) -> None:
        # Raises here for what can't be saved, as it was assigned
        saved = json.dumps(value)
        self._values[key] = value
        self._guest.ask(f"{self._name}.save", key, saved)

    def __delitem__(self, key: str) -> None:
        del self._values[key]
        self._guest.ask(f"{self._name}.delete", key)

    def __iter__(self) -> Iterator[str]:
        return iter(dict(self._values))

    def __len__(self) -> int:
        return len(self._values)


class GuestOutputs:
    def __init__(self, guest: Guest) -> None:
        self._guest = guest

    def set(
        self,
        channel: Any,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        going_on: bool = False,
        lapses: float | None = None,
    ) -> Answer:
        asked = (state, amount, duration, going_on, lapses)
        answer: Answer = self._guest.ask("outputs.set", _id(channel, "channel"), *asked)
        return answer

    def off(self, channel: Any) -> Answer:
        return self.set(channel, "off")

    def release(self, channel: Any) -> None:
        self._guest.ask("outputs.release", _id(channel, "channel"))

    def keep_off(self, channel: Any, why: str, wait: bool = True) -> Answer:
        answer: Answer = self._guest.ask("outputs.keep_off", _id(channel, "channel"), str(why), bool(wait))
        return answer

    def free(self, channel: Any) -> None:
        self._guest.ask("outputs.free", _id(channel, "channel"))

    def state(self, channel: Any) -> str | float | None:
        state: str | float | None = self._guest.ask("outputs.state", _id(channel, "channel"))
        return state

    def about(self, channel: Any) -> About:
        about: About = self._guest.ask("outputs.about", _id(channel, "channel"))
        return about


class GuestDevices:
    def __init__(self, guest: Guest) -> None:
        self._guest = guest

    def state(self, device: Any) -> str:
        return str(self._guest.ask("devices.state", _chosen(device)))

    def activate(self, device: Any, active: bool = True) -> bool:
        return bool(self._guest.ask("devices.activate", _chosen(device), active))

    def command(self, device: Any, command: str, **fields: Any) -> str:
        return str(self._guest.ask("devices.command", _chosen(device), str(command), fields))


def _chosen(device: Any) -> str:
    if device is None:
        raise ModuleError("No device is chosen")
    return _id(device, "device")


class GuestBus:
    """``self.bus``. The daemon has the buses and the pins open: here is only the number it knows each by."""

    def __init__(self, guest: Guest) -> None:
        self._guest = guest
        # For the module's own threads, which take turns on a bus one of them holds. Other devices' are the
        # daemon's to keep apart.
        self._turns: dict[int, threading.RLock] = {}

    def i2c(self, option: Any = None) -> "GuestI2C":
        if option is not None:
            option = {name: getattr(option, name, None) for name in ("bus", "address", "path")}
        number, bus, address = self._guest.ask("bus.i2c", option)
        return GuestI2C(self._guest, self._turns.setdefault(bus, threading.RLock()), number, bus, address)

    def uart(self, option: Any = None) -> "GuestUart":
        if option is not None:
            option = {name: getattr(option, name, None) for name in ("device", "baud")}
        return GuestUart(self._guest, *self._guest.ask("bus.uart", option))

    def output_pin(self, option: Any = None, active_low: bool = False, on: bool | None = None) -> "GuestOutputPin":
        return GuestOutputPin(self._guest, *self._guest.ask("bus.output_pin", option, active_low, on))

    def input_pin(
        self,
        option: Any = None,
        pull: str | None = None,
        debounce: float | None = None,
        active_low: bool = False,
        edges: bool = False,
    ) -> "GuestInputPin":
        asked = self._guest.ask("bus.input_pin", option, pull, debounce, active_low, edges)
        return GuestInputPin(self._guest, *asked)

    def pwm(self, option: Any = None) -> "GuestPwm":
        return GuestPwm(self._guest, *self._guest.ask("bus.pwm", option))


class GuestI2C:
    def __init__(self, guest: Guest, turn: threading.RLock, number: int, bus: int, address: int) -> None:
        self._guest, self._turn, self._number, self.bus, self.address = guest, turn, number, bus, address

    def write(self, data: Bytes) -> None:
        self._transfer(bytes(data), 0)

    def read(self, count: int) -> bytes:
        return self._transfer(b"", count)

    def write_read(self, data: Bytes, count: int) -> bytes:
        return self._transfer(bytes(data), count)

    def read_register(self, register: int, count: int = 1) -> bytes:
        return self._transfer(bytes([register]), count)

    def write_register(self, register: int, data: Bytes) -> None:
        self._transfer(bytes([register, *bytes(data)]), 0)

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        with self._turn:
            self._guest.ask("i2c.hold", self._number)
            try:
                yield
            finally:
                self._guest.ask("i2c.let_go", self._number)

    def _transfer(self, write: bytes, read: int) -> bytes:
        # The bus with the answer: an adapter can have another number since the last time
        with self._turn:
            answer, self.bus = self._guest.ask("i2c.transfer", self._number, write, read)
        return bytes(answer)


class GuestUart:
    def __init__(self, guest: Guest, number: int, device: str, baud: int) -> None:
        self._guest, self._number, self.device, self.baud = guest, number, device, baud

    def write(self, data: Bytes) -> None:
        self._guest.ask("uart", self._number, "write", bytes(data))

    def read(self, count: int, timeout: float = 1.0) -> bytes:
        return bytes(self._guest.ask("uart", self._number, "read", count, timeout))

    def read_until(self, end: Bytes = b"\n", timeout: float = 1.0) -> bytes:
        return bytes(self._guest.ask("uart", self._number, "read_until", bytes(end), timeout))

    def clear(self) -> None:
        self._guest.ask("uart", self._number, "clear")


class _GuestPin:
    def __init__(self, guest: Guest, number: int, name: str) -> None:
        self._guest, self._number, self.name = guest, number, name

    def _ask(self, what: str, *given: Any) -> Any:
        return self._guest.ask("pin", self._number, what, *given)

    def close(self) -> None:
        self._ask("close")


class GuestOutputPin(_GuestPin):
    def on(self) -> None:
        self.set(True)

    def off(self) -> None:
        self.set(False)

    def set(self, on: bool) -> None:
        self._ask("set", bool(on))

    @property
    def value(self) -> bool:
        return bool(self._ask("value"))


class GuestInputPin(_GuestPin):
    def read(self) -> bool:
        return bool(self._ask("read"))

    def edges(self, timeout: float | None = None) -> list[Any]:
        found = self._ask("edges", timeout)
        return [SimpleNamespace(rising=rising, seconds=seconds, count=count) for rising, seconds, count in found]


class GuestPwm(_GuestPin):
    def set(self, duty: float, frequency: float | None = None) -> None:
        self._ask("set", duty, frequency)

    def off(self) -> None:
        self._ask("off")


class _ToTheDaemon(logging.Handler):
    """The module's log lines, to the device's log."""

    def __init__(self, guest: Guest) -> None:
        super().__init__()
        self._guest = guest

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = record.getMessage()
            trace = "".join(traceback.format_exception(*record.exc_info)) if record.exc_info else ""
        except Exception as error:
            text, trace = f"A line that can't be written: {type(error).__name__}: {error}", ""
        if not record.name.startswith("mycodo.device"):
            # A library's own line
            text = f"{record.name}: {text}"
        self._guest.tell("log", record.levelno, text[:LINE_MOST], trace[-wire.TRACE_MOST :])


class _Printed(io.TextIOBase):
    """What a module prints, as lines in the device's log."""

    def __init__(self, guest: Guest, level: int) -> None:
        self._guest, self._level, self._line = guest, level, ""
        self._lock = threading.Lock()

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        with self._lock:
            *lines, self._line = (self._line + text).split("\n")
            if len(self._line) > LINE_MOST:
                lines.append(self._line)
                self._line = ""
        for line in lines:
            if line.strip():
                self._guest.tell("log", self._level, line[:LINE_MOST], "")
        return len(text)


def _set_level(level: str) -> None:
    logging.getLogger("mycodo.device").setLevel(logging.DEBUG if level == "debug" else logging.INFO)


def _raise(error: BaseException) -> NoReturn:
    raise error


def _error(error: BaseException) -> dict[str, Any]:
    trace = ""
    if not isinstance(error, ModuleError):
        # Making it runs the error's own code
        with contextlib.suppress(BaseException):
            trace = "".join(traceback.format_exception(error))
    return wire.error_out(error, trace)


def _id(value: Any, kind: str) -> str:
    """The ID in an option of type measurement or channel, or the ID itself."""
    if value is None and kind == "channel":
        raise ModuleError("No channel is chosen")
    return str(getattr(value, kind, value))


def _plain(declaration: Any, where: str) -> Any:
    """The declaration as plain data, which is all the daemon gets of it."""
    try:
        return json.loads(json.dumps(declaration))
    except (TypeError, ValueError, RecursionError) as error:
        problem = Problem("MODULE", f"It has a value that isn't plain data (text, numbers, lists): {error}")
        raise ModuleLoadError(where, [problem]) from None


def _unseen(guest: Guest, failed: threading.ExceptHookArgs) -> None:
    """A thread the module started ended with an error."""
    if failed.exc_type is SystemExit or failed.exc_value is None:
        return
    name = failed.thread.name if failed.thread is not None else "of the module"
    trace = "".join(traceback.format_exception(failed.exc_value))
    guest.tell("log", logging.ERROR, f"Its thread {name} ended: {_error(failed.exc_value)['text']}", trace)


def _only_pythons_own_libraries() -> None:
    """Take Mycodo's libraries off the path. What Mycodo has of its own is still found, by its package."""
    mycodos = Path(mycodo.__file__).parents[1]
    sys.path[:] = [
        folder
        for folder in sys.path
        if folder and not {"site-packages", "dist-packages"} & set(Path(folder).parts) and Path(folder) != mycodos
    ]


def run(connection: socket.socket, environment: Path | None = None) -> NoReturn:
    """Be a module's process, from here on. Nothing of the module is loaded before this.

    :param environment: the one that has the module's libraries
    """
    wire.keep_only(connection)
    _only_pythons_own_libraries()
    # Not for it: whoever stops Mycodo in a terminal stops the daemon. A function rather than SIG_IGN, which
    # the programs a module starts would have too.
    signal.signal(signal.SIGINT, lambda *_: None)
    # A crash doesn't write the device's passwords to the disk. 1 and not 0: see set_limits() of the fence.
    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_CORE, (1, 1))
    threading.stack_size(STACK)
    guest = Guest(connection)
    root, device = logging.getLogger(), logging.getLogger("mycodo.device")
    root.handlers = [_ToTheDaemon(guest)]
    root.setLevel(logging.WARNING)
    device.setLevel(logging.INFO)
    sys.stdout, sys.stderr = _Printed(guest, logging.INFO), _Printed(guest, logging.WARNING)
    threading.excepthook = functools.partial(_unseen, guest)
    try:
        # What a library runs when it's found is the module's code already, and what it prints is in its log
        libraries.use(environment)
    except libraries.LibraryError as error:
        guest.unusable = str(error)
    guest.serve()


if __name__ == "__main__":
    # On its own, with the connection's file descriptor: for tests, and where nothing copies itself
    run(socket.socket(fileno=int(sys.argv[1])), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
