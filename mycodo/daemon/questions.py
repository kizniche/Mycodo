"""What a module in a process of its own asks through ``self``, answered by the daemon.

Each question is answered as if the module asked it here: what waits for something does so in a thread
of the device's, and never on the daemon's loop. What arrives was written by a user's code, so it's
only ever looked up in the list of questions there are.
"""

import asyncio
import concurrent.futures
import contextlib
import json
import math
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from mycodo.daemon.context import (
    ASKER_ENDED,
    ENDED_TEXT,
    HISTORY_ON_THE_LOOP,
    I2C_ON_THE_LOOP,
    MYCODOS_KEY,
    OWN_KEYS,
    SHOWN_MOST,
    UART_ON_THE_LOOP,
    DeviceContext,
)
from mycodo.hardware.gpio import EDGES_ON_THE_LOOP, InputPin, OutputPin, PwmPin
from mycodo.hardware.i2c import Device
from mycodo.hardware.uart import Port
from mycodo.isolation import wire
from mycodo.module import ModuleError
from mycodo.module.hardware import I2CError, PinError, UartError
from mycodo.registry import options as option_tools
from mycodo.services.devices import RUN_KEY

# Questions of one module that are answered at the same time. One that waits for a pin's edges takes long.
AT_ONCE = 32
# Those of them that can wait for edges: the others stay free for all else it asks
EDGES_MOST = 24
# Seconds a bus can be held, before other devices have their turn
HOLD_MOST = 5.0
# Points of one history(), and characters of all that's in one device's saved state
POINTS_MOST, STATE_MOST = 100_000, 4_000_000
# Pins and I2C devices one module has at a time, and bytes of one transfer (the kernel's own limit)
HANDLES_MOST, TRANSFER_MOST = 200, 8192
_ADDRESS = re.compile("(0[xX])?[0-7]?[0-9a-fA-F]")
# Seconds that what's still being done with the hardware is waited for, once the module is gone
FINISH_TIMEOUT = 5.0


@dataclass
class _Held:
    """A bus that's held for a module, between two of its transfers."""

    handle: int
    holding: contextlib.AbstractContextManager[None]


class Questions:
    """The questions of one process."""

    def __init__(self, context: DeviceContext) -> None:
        self._context, self._loop = context, asyncio.get_running_loop()
        name = f"module-{context.device.id}"
        self._threads = ThreadPoolExecutor(
            max_workers=AT_ONCE,
            thread_name_prefix=f"{name}-asked",
            initializer=ASKER_ENDED.set,
            initargs=(self._has_ended,),
        )
        # A bus is held by a thread: everything a module does on one is done in the same
        self._bus = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"{name}-bus")
        # What it does with the hardware now
        self._hardware: set[asyncio.Future[Any]] = set()
        self._over, self._waiting_for_edges = False, 0
        self._pins: dict[int, InputPin | OutputPin | PwmPin] = {}
        self._devices: dict[int, Device] = {}
        self._ports: dict[int, Port] = {}
        self._number = 0
        # In the bus's thread only: what's held, and how often its time was over before it was let go of
        self._held: list[_Held] = []
        self._too_long: dict[int, int] = {}
        self._state, self._history = asyncio.Lock(), asyncio.Lock()
        # Characters of each value it keeps: counted when it first keeps one
        self._sizes: dict[str, int] | None = None
        self._quick: dict[str, Callable[..., Any]] = {
            "problem": lambda message: context.problem(str(message)[: wire.SAID_MOST]),
            "run_again": context.run_again,
            "show": context.show,
            "waiting": context.waiting,
            "run_actions": lambda which, values: context.run_actions(which, _named(values)),
            "run_actions_in_order": lambda lists: context.run_actions_in_order(
                [(str(which), _named(values)) for which, values in lists]
            ),
            "end_actions": context.end_actions,
            "send_message": lambda text, title, by, to, needed: context.send_message(text, title, by, to, needed),
            "clock_right": lambda: context.clock_right,
            "on_time": lambda: context.on_time,
            "stand_down": context.stand_down,
            "with_unit": lambda measurement, value, difference, per: context.with_unit(
                str(measurement), float(value), bool(difference), bool(per)
            ),
            "stored_in": lambda measurement: context.stored_in(str(measurement)),
            "name_of": lambda chosen: context.name_of(str(chosen)),
            "devices.state": lambda device: context.devices.state(str(device)),
            "period": lambda: context.period,
            "outputs.state": lambda channel: context.outputs.state(str(channel)),
        }
        self._slow: dict[str, Callable[..., Any]] = {
            "reading": lambda measurement, max_age: context.reading(str(measurement), max_age),
            "method": lambda option: context.method(option if option is None else str(option)).plain(),
            "tracked": lambda name: context.tracked(str(name)).plain(),
            "program": lambda option, do, given: context.asked_of_program(str(option), str(do), _named(given)),
            "store": lambda values, time, late: context.store(values, time, bool(late)),
            "outputs.set": lambda channel, state, amount, duration, going_on, lapses: context.outputs.set(
                str(channel), state=state, amount=amount, duration=duration, going_on=bool(going_on), lapses=lapses
            ),
            "outputs.release": lambda channel: context.outputs.release(str(channel)),
            "outputs.keep_off": lambda channel, why, wait: context.outputs.keep_off(
                str(channel), str(why)[:SHOWN_MOST], bool(wait)
            ),
            "outputs.free": lambda channel: context.outputs.free(str(channel)),
            "save_options": lambda values: option_tools.finished(context.save_options(_named(values))),
            "outputs.about": lambda channel: context.outputs.about(str(channel)),
            "devices.activate": lambda device, active: context.devices.activate(str(device), active),
            "devices.command": lambda device, command, fields: context.devices.command(
                str(device), str(command), **_named(fields)
            ),
        }
        self._with_pins: dict[str, Callable[..., Any]] = {
            "bus.output_pin": lambda option, active_low, on: self._pin(
                context.bus.output_pin(_pin_name(option), active_low=bool(active_low), on=on)
            ),
            "bus.input_pin": lambda option, pull, debounce, active_low, edges: self._pin(
                context.bus.input_pin(
                    _pin_name(option), pull=pull, debounce=debounce, active_low=bool(active_low), edges=bool(edges)
                )
            ),
            "bus.pwm": lambda option: self._pin(context.bus.pwm(_pin_name(option))),
            "pin": self._ask_a_pin,
        }
        self._on_the_bus: dict[str, Callable[..., Any]] = {
            "bus.i2c": self._i2c,
            "i2c.transfer": self._transfer,
            "i2c.hold": self._hold,
            "i2c.let_go": self._let_go,
            "bus.uart": self._uart,
            "uart": self._ask_a_port,
        }

    def _has_ended(self) -> bool:
        return self._over

    async def answer(self, what: str, given: list[Any], on_a_loop: bool) -> Any:
        """The answer to a question. Raises what the module's call raises.

        :param on_a_loop: whether an ``async def`` method asks, which can't wait for everything
        """
        if self._over:
            raise ModuleError(ENDED_TEXT)
        if what in self._quick:
            return self._quick[what](*given)
        if what.startswith("outputs.") and on_a_loop:
            # Done in a moment, as for an async def method in the daemon
            return self._slow[what](*given)
        if what in self._slow:
            return await self._in(self._threads, self._slow[what], given)
        if what == "history":
            if on_a_loop:
                raise ModuleError(HISTORY_ON_THE_LOOP)
            async with self._history:
                return await self._in(self._threads, self._points, given)
        if what in self._with_pins:
            if what == "pin" and given[1:2] == ["edges"] and given[2:] != [0]:
                return await self._edges(given, on_a_loop)
            return await self._in(self._threads, self._with_pins[what], given, hardware=True)
        if what in self._on_the_bus:
            if on_a_loop:
                raise ModuleError(UART_ON_THE_LOOP if "uart" in what else I2C_ON_THE_LOOP)
            return await self._in(self._bus, self._on_the_bus[what], given, hardware=True)
        name, _, do = what.partition(".")
        if name in ("state", "run_state") and do in ("save", "delete"):
            return await self._save(name, given[0], given[1] if do == "save" else None, on_a_loop)
        raise ModuleError(f"There's nothing called {what[:40]} to ask for")

    async def _edges(self, given: list[Any], on_a_loop: bool) -> Any:
        if on_a_loop:
            raise PinError(EDGES_ON_THE_LOOP)
        if self._waiting_for_edges >= EDGES_MOST:
            raise PinError(f"{EDGES_MOST} threads of a module can wait for edges at the same time, not more")
        self._waiting_for_edges += 1
        try:
            return await self._in(self._threads, self._ask_a_pin, given, hardware=True)
        finally:
            self._waiting_for_edges -= 1

    async def _in(
        self, threads: ThreadPoolExecutor, do: Callable[..., Any], given: list[Any], hardware: bool = False
    ) -> Any:
        def begin() -> Any:
            if self._over:
                # It waited for its turn, and whoever asked is gone
                raise ModuleError(ENDED_TEXT)
            return do(*given)

        doing = self._loop.run_in_executor(threads, begin)
        if hardware:
            self._hardware.add(doing)
            doing.add_done_callback(self._hardware.discard)
        return await doing

    async def finish(self) -> "asyncio.Future[Any] | None":
        """The process has ended: begin nothing more, and free the pins and buses it had. Returns what's
        still being done with the hardware, when that doesn't end."""
        self._over = True
        # First, since a read could wait for a long time
        self._context.bus.let_go_of_ports()
        self._threads.shutdown(wait=False)
        self._hardware.add(let_go := self._loop.run_in_executor(self._bus, self._let_go_of_all))
        self._bus.shutdown(wait=False)
        let_go.add_done_callback(self._hardware.discard)
        _, left = await asyncio.wait(set(self._hardware), timeout=FINISH_TIMEOUT)
        if left:
            return self._loop.create_task(self._finish_late(left))
        self._context.bus.let_go()
        return None

    async def _finish_late(self, left: "set[asyncio.Future[Any]]") -> None:
        await asyncio.wait(left)
        self._context.bus.let_go()

    # What it keeps, and asks of the store

    async def _save(self, name: str, key: Any, text: str | None, on_a_loop: bool) -> None:
        if not isinstance(key, str):
            raise TypeError("A key of the saved state is text")
        if name == "run_state":
            if not self._context.run_state.is_its_own(key):
                raise ModuleError(MYCODOS_KEY)
            if self._context.run_state.ended:
                return
            key = RUN_KEY + key
        elif key.startswith(OWN_KEYS):
            raise ModuleError(f"A key of the saved state can't begin with {key.partition(':')[0]}: that's Mycodo's")
        # One at a time for a device, so what others save is written in between
        async with self._state:
            writing = await self._in(self._threads, self._keep, [key, text])
            try:
                await asyncio.wrap_future(writing)
            except Exception:
                if not on_a_loop:
                    raise
                self._context.state.written(writing)

    def _keep(self, key: str, text: str | None) -> "concurrent.futures.Future[None]":
        """Set a value of the saved state, or take it away. Returns the writing of it."""
        state = self._context.state
        if self._sizes is None:
            self._sizes = {kept: len(kept) + len(json.dumps(value)) for kept, value in state.items()}
        if text is None:
            self._sizes.pop(key, None)
            return state.save(key, None, gone=True)
        size = len(key) + len(text)
        if sum(self._sizes.values()) - self._sizes.get(key, 0) + size > STATE_MOST:
            raise ModuleError(f"A device's saved state can be {STATE_MOST // 1_000_000} MB in all, not more")
        writing = state.save(key, json.loads(text))
        self._sizes[key] = size
        return writing

    def _points(
        self, measurement: Any, since: datetime, until: datetime | None, every: timedelta | None
    ) -> list[tuple[datetime, float]]:
        if not isinstance(since, datetime) or not isinstance(until, datetime | None):
            raise TypeError(
                "history() goes from one time to another: datetime.now(UTC) - timedelta(hours=1), for example"
            )
        if not isinstance(every, timedelta | None):
            raise TypeError("every is the length of a window: timedelta(minutes=5), for example")
        points = self._context.history(str(measurement), since, until, every, limit=POINTS_MOST + 1)
        if len(points) > POINTS_MOST:
            raise ModuleError(
                f"history() has more than {POINTS_MOST:,} values for this time: ask for a shorter one, or for one "
                "value per window with every"
            )
        return points

    # Pins and buses

    def _new(self) -> int:
        # What was let go of when setup() failed isn't had any more
        self._pins = {number: pin for number, pin in self._pins.items() if not pin.closed}
        self._devices = {number: device for number, device in self._devices.items() if not device.closed}
        self._ports = {number: port for number, port in self._ports.items() if not port.closed}
        if len(self._pins) + len(self._devices) + len(self._ports) >= HANDLES_MOST:
            raise ModuleError(f"A module can have {HANDLES_MOST} pins, I2C devices and serial ports at a time")
        self._number += 1
        return self._number

    def _pin(self, pin: InputPin | OutputPin | PwmPin) -> tuple[int, str]:
        try:
            number = self._new()
        except ModuleError:
            pin.close()
            raise
        self._pins[number] = pin
        return number, pin.name

    def _ask_a_pin(self, number: int, what: str, *given: Any) -> Any:
        pin = self._pins.get(number)
        if pin is None:
            raise PinError("The pin was let go of, and can't be used through this any more")
        if what == "close":
            self._pins.pop(number, None)
            return pin.close()
        if isinstance(pin, InputPin) and what == "read":
            return pin.read()
        if isinstance(pin, InputPin) and what == "edges":
            timeout = given[0] if given else None
            if timeout is not None and not (isinstance(timeout, int | float) and math.isfinite(timeout)):
                raise PinError(f"edges() waits a number of seconds, not {timeout!r}")
            return [(edge.rising, edge.seconds, edge.count) for edge in pin.edges(timeout)]
        if isinstance(pin, OutputPin) and what == "value":
            return pin.value
        if isinstance(pin, OutputPin | PwmPin) and what == "set":
            return pin.set(*given)
        if isinstance(pin, PwmPin) and what == "off":
            return pin.off()
        raise PinError(f"{pin.name} can't do that")

    def _uart(self, option: dict[str, Any] | None) -> tuple[int, str, int]:
        if option is not None:
            name, baud = option.get("device"), option.get("baud")
            if not isinstance(name, str) or not name.startswith("/dev/") or ".." in name:
                raise TypeError("A serial port is asked for with an option of type uart")
            if isinstance(baud, bool) or not isinstance(baud, int) or baud <= 0:
                raise TypeError("A serial port has a baud rate")
        port = self._context.bus.uart(SimpleNamespace(**option) if option is not None else None)
        number = next((number for number, one in self._ports.items() if one is port), None)
        if number is None:
            number = self._new()
            self._ports[number] = port
        return number, port.device, port.baud

    def _ask_a_port(self, number: int, what: str, *given: Any) -> Any:
        port = self._ports.get(number)
        if port is None:
            raise UartError("There's no such serial port")
        if what == "clear":
            return port.clear()
        data = given[0]
        if what == "write" and isinstance(data, bytes) and len(data) <= TRANSFER_MOST:
            return port.write(data)
        timeout = given[1] if len(given) > 1 else None
        if isinstance(timeout, bool) or not isinstance(timeout, int | float) or not math.isfinite(timeout):
            raise TypeError("A serial port is read for a number of seconds")
        if what == "read" and isinstance(data, int) and not isinstance(data, bool) and 0 <= data <= TRANSFER_MOST:
            return port.read(data, timeout)
        if what == "read_until" and isinstance(data, bytes) and data:
            return port.read_until(data, timeout)
        raise UartError(f"A serial port can't do that: {what}. It sends and gives {TRANSFER_MOST} bytes at a time")

    def _i2c(self, option: dict[str, Any] | None) -> tuple[int, int, int]:
        if option is not None:
            path, address = option.get("path"), option.get("address")
            if not isinstance(path, str | None) or not isinstance(address, str) or not _ADDRESS.fullmatch(address):
                raise TypeError("An I2C device is asked for with an option of type i2c")
        device = self._context.bus.i2c(SimpleNamespace(**option) if option is not None else None)
        number = next((number for number, one in self._devices.items() if one is device), None)
        if number is None:
            number = self._new()
            self._devices[number] = device
        return number, device.bus, device.address

    def _device(self, number: int) -> Device:
        device = self._devices.get(number)
        if device is None:
            raise I2CError("There's no such I2C device")
        return device

    def _transfer(self, number: int, write: bytes, read: int) -> tuple[bytes, int]:
        device = self._device(number)
        if not isinstance(write, bytes) or isinstance(read, bool) or not isinstance(read, int):
            raise TypeError("An I2C transfer has bytes to write and a number of bytes to read")
        if not 0 <= read <= TRANSFER_MOST or len(write) > TRANSFER_MOST:
            raise I2CError(f"One I2C transfer has {TRANSFER_MOST} bytes at most")
        if self._too_long:
            raise I2CError(
                f"The bus was held for more than {HOLD_MOST:g} seconds, so the other devices on it have had their turn"
            )
        return device.write_read(write, read), device.bus

    def _hold(self, number: int) -> None:
        holding = self._device(number).held()
        holding.__enter__()
        self._held.append(_Held(number, holding))
        if len(self._held) == 1:
            first = self._held[0]
            self._loop.call_soon_threadsafe(self._loop.call_later, HOLD_MOST, self._its_time_is_over, first)

    def _let_go(self, number: int) -> None:
        if self._too_long.get(number):
            self._too_long[number] -= 1
            if not self._too_long[number]:
                del self._too_long[number]
            return
        held = next((one for one in reversed(self._held) if one.handle == number), None)
        if held is not None:
            self._held.remove(held)
            held.holding.__exit__(None, None, None)

    def _its_time_is_over(self, first: _Held) -> None:
        with contextlib.suppress(RuntimeError):
            # RuntimeError: the process has ended, and let go of it already
            self._bus.submit(self._let_others, first)

    def _let_others(self, first: _Held) -> None:
        if not self._held or self._held[0] is not first:
            return
        for held in self._held:
            self._too_long[held.handle] = self._too_long.get(held.handle, 0) + 1
        self._let_go_of_all()
        self._context.log.warning(
            "It held an I2C bus for more than %g seconds: the others on it have their turn", HOLD_MOST
        )

    def _let_go_of_all(self) -> None:
        while self._held:
            with contextlib.suppress(Exception):
                self._held.pop().holding.__exit__(None, None, None)


def _named(values: Any) -> dict[str, Any]:
    """Values by their names, as a module passes them to its Actions or to a command."""
    if not isinstance(values, dict) or not all(isinstance(name, str) for name in values):
        raise TypeError("Values are passed by their names")
    return values


def _pin_name(option: Any) -> str | None:
    if option is not None and not isinstance(option, str):
        raise TypeError("A pin is asked for by its name")
    return option
