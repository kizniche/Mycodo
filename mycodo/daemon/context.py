"""What the daemon gives a running module: the real thing behind ``self`` in a module.

One per running device. It turns the values a module reports into stored measurements (the
measurement's own equation or scaling, then the unit its values are stored in), keeps the
module's saved state in the database, and answers for other devices' latest values from memory.
"""

import asyncio
import concurrent.futures
import contextlib
import itertools
import json
import logging
import math
import threading
from collections.abc import Callable, Coroutine, Iterator, Mapping, MutableMapping, Sequence
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from types import SimpleNamespace
from typing import Any, TypeVar

from pydantic import BaseModel
from sqlalchemy import select

from mycodo.boards import choose
from mycodo.daemon.methods import DeviceMethods, Methods
from mycodo.db import Database, DeviceKind, DeviceState
from mycodo.db import Device as DeviceRow
from mycodo.expressions import Expression, ExpressionError
from mycodo.hardware.gpio import InputPin, OutputPin, Pins, PwmPin
from mycodo.hardware.i2c import Buses, Device
from mycodo.hardware.uart import Port
from mycodo.measurements import MeasurementStore, MeasurementWriter, Point, StoreError, read_values
from mycodo.methods import Program, other_of
from mycodo.module import Answer, MethodAnswer, ModuleError, Reading, Run, tracking
from mycodo.module.program import KEEP_RUNS, RUN_MODULE, WAIT_FOR_CLOCK
from mycodo.module.values import Values
from mycodo.registry import InvalidOptions, LoadedModule
from mycodo.registry import options as option_tools
from mycodo.services import DeviceInfo, MeasurementInfo
from mycodo.services.devices import METHOD_KEY, RUN_KEY, STATE_MEASUREMENTS
from mycodo.units import UnitError, Units
from mycodo.units.automatic import automatic, said
from mycodo.units.shown import in_unit

T = TypeVar("T")

logger = logging.getLogger(__name__)

# Seconds a module waits for past values before it's told the store didn't answer
HISTORY_TIMEOUT = 30.0
# How the keys begin that Mycodo itself keeps in a device's saved state: what a Function's run is in the
# middle of, a channel that's held, a manual override, when it goes off, and that a method's values were recorded
OWN_KEYS = (RUN_KEY, "hold:", "override:", "ends:", "recorded:")
UART_ON_THE_LOOP = (
    "self.bus.uart() is for a plain def method: a serial port is waited for, "
    "which holds up every other device from an async def one"
)
I2C_ON_THE_LOOP = (
    "self.bus.i2c() is for a plain def method: talking to a bus waits for the device, "
    "which holds up every other device from an async def one"
)
HISTORY_ON_THE_LOOP = "history() waits for the store, so it's for a plain def method, not an async def one"
ENDED_TEXT = "The module's process has ended"
MYCODOS_KEY = "A key of run_state can't begin with method: or mycodo: those are Mycodo's"
# Under this it's kept that a Function stands down: one that's paused takes no channel over as it starts
STANDS_DOWN_KEY = f"{RUN_KEY}mycodo:stands_down"
# The options a Function can't change itself: they choose what it reads, or hold what isn't its to change
NOT_ITS_OWN = ("measurement", "measurements", "device", "channel", "secret", "code", "group_list")
# Characters of the line a Function says of what it's doing
SHOWN_MOST = 300
# And how many details it can say beside that
DETAILS_MOST = 20
LARGEST = 1e300


def _plain(details: Mapping[str, Any]) -> dict[str, Any]:
    """What can be sent on of what a Function says: numbers, texts, yes or no, and nothing."""
    found: dict[str, Any] = {}
    for name, value in itertools.islice(details.items(), DETAILS_MOST):
        if isinstance(value, str):
            value = value[:SHOWN_MOST]
        elif isinstance(value, int | float) and not isinstance(value, bool):
            if not abs(value) < LARGEST:
                continue
        elif value is not None and not isinstance(value, bool):
            continue
        found[str(name)[:SHOWN_MOST]] = value
    return found


class _Named(logging.LoggerAdapter[logging.Logger]):
    """A device's logger: every line starts with the device's name."""

    def log(self, level: int, msg: object, *args: Any, **kwargs: Any) -> None:
        if not self.isEnabledFor(level):
            return
        name = str((self.extra or {}).get("device"))
        if args:
            # The line is filled in with its arguments: a % in the name is not a place for one
            name = name.replace("%", "%%")
        self.logger.log(level, f"{name}: {msg}", *args, **kwargs)


def log_of(device: DeviceInfo) -> logging.LoggerAdapter[logging.Logger]:
    """A device's log, for a line about one that may not be running."""
    return named_log(device.id, device.name)


def named_log(device_id: str, name: str) -> logging.LoggerAdapter[logging.Logger]:
    return _Named(logging.getLogger(f"mycodo.device.{device_id}"), {"device": name})


class SavedState(MutableMapping[str, Any]):
    """A device's saved state: read once when the device starts, and written to the database on every change.

    A value is saved when it's assigned (``state["total"] = total``). Changing a list or dict that
    is in it doesn't save anything.

    A write can wait for seconds: for another process's, or for a slow SD card. So the daemon has one
    thread for them (``worker``), which does them in their order. A module's own thread waits for
    its write, and is told when it fails. On the daemon's loop, where waiting would stop every
    device, a write that fails is a line in the device's log.
    """

    def __init__(
        self,
        database: Database,
        device_id: str,
        worker: concurrent.futures.Executor | None = None,
        log: logging.Logger | logging.LoggerAdapter[logging.Logger] = logger,
    ) -> None:
        """
        :param worker: the thread the database is written in. None: written where it's assigned
        """
        self._database, self._device_id = database, device_id
        self._worker, self.log = worker, log
        with database.read() as session:
            rows = session.scalars(select(DeviceState).where(DeviceState.device_id == device_id))
            self._values: dict[str, Any] = {row.key: row.value for row in rows}

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self._wait_for(self.save(key, value))

    def __delitem__(self, key: str) -> None:
        if key not in self._values:
            raise KeyError(key)
        self._wait_for(self.save(key, None, gone=True))

    def hold(self, key: str, value: Any) -> None:
        """Set a value without having it written: for what changes all the time, and is saved once in a while."""
        self._values[key] = value

    def save(
        self, key: str, value: Any, gone: bool = False, changes: bool = False
    ) -> "concurrent.futures.Future[None]":
        """Set a value, or take it away with ``gone``, and have it written: for whoever wants to know
        when it is. Raises at once for a value that can't be saved.

        :param changes: only where one is saved: not when it was taken away meanwhile, as the device was deactivated
        """
        # As it is now: what's assigned can be changed before it's written
        written = json.loads(json.dumps(value))
        writing: concurrent.futures.Future[None] = concurrent.futures.Future()
        if self._worker is not None:
            writing = self._worker.submit(self._write, key, written, gone, changes)
        else:
            self._write(key, written, gone, changes)
            writing.set_result(None)
        if gone:
            self._values.pop(key, None)
        else:
            self._values[key] = value
        return writing

    def after(self, work: Callable[[], None]) -> None:
        """Have something else written to the database, after what's saved until now. Not waited for: when it fails
        that's a line in the device's log."""

        def done() -> None:
            try:
                work()
            except Exception as error:
                self.log.error("What happened in its run couldn't be logged: %s", error)

        if self._worker is None:
            done()
            return
        # The daemon is being stopped, and its database's thread is gone
        with contextlib.suppress(RuntimeError):
            self._worker.submit(done)

    def _write(self, key: str, value: Any, gone: bool, changes: bool) -> None:
        with self._database.write() as session:
            row = session.get(DeviceState, (self._device_id, key))
            if gone:
                if row is not None:
                    session.delete(row)
            elif row is not None:
                row.value = value
            elif not changes and session.get(DeviceRow, self._device_id) is not None:
                # Not for a device that was deleted meanwhile: nothing is saved for it any more
                session.add(DeviceState(device_id=self._device_id, key=key, value=value))

    def _wait_for(self, writing: "concurrent.futures.Future[None]") -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            writing.result()
        else:
            writing.add_done_callback(self.written)

    def written(self, writing: "concurrent.futures.Future[None]") -> None:
        if not writing.cancelled() and (error := writing.exception()) is not None:
            self.log.error("Its state couldn't be saved: %s: %s", type(error).__name__, error)

    def __iter__(self) -> Iterator[str]:
        return iter(dict(self._values))

    def __len__(self) -> int:
        return len(self._values)


class RunState(MutableMapping[str, Any]):
    """The part of a Function's saved state that ends when a user deactivates it: ``self.run_state``.

    The places it has in methods are in that part too, and aren't the module's: it doesn't find them here,
    and can't write one."""

    def __init__(self, state: SavedState) -> None:
        self._state = state
        # True once the Function was deactivated: what still runs of it, and its teardown(), save nothing any more
        self.ended = False

    def __getitem__(self, key: str) -> Any:
        if not self.is_its_own(key):
            raise KeyError(key)
        return self._state[RUN_KEY + key]

    def __setitem__(self, key: str, value: Any) -> None:
        if not self.is_its_own(key):
            raise ModuleError(MYCODOS_KEY)
        if self.ended:
            return
        self._state[RUN_KEY + key] = value

    def __delitem__(self, key: str) -> None:
        if not self.is_its_own(key):
            raise KeyError(key)
        del self._state[RUN_KEY + key]

    def __iter__(self) -> Iterator[str]:
        keys = (key.removeprefix(RUN_KEY) for key in self._state if key.startswith(RUN_KEY))
        return (key for key in keys if self.is_its_own(key))

    @staticmethod
    def is_its_own(key: str) -> bool:
        """Whether a key can be the module's, and isn't one of those Mycodo keeps the place in a method under."""
        return not f"{RUN_KEY}{key}".startswith((METHOD_KEY, f"{RUN_KEY}mycodo:"))

    def __len__(self) -> int:
        return sum(1 for _ in self)


class DeviceBus:
    """The buses and pins of one device, from its options."""

    def __init__(
        self,
        options: Any,
        system: Buses,
        log: logging.Logger | logging.LoggerAdapter[logging.Logger],
        on_the_loop: Callable[[], bool],
        pins: Pins | None = None,
        owner: tuple[str, str] = ("", "a device"),
        stopping: Callable[[], bool] | None = None,
    ) -> None:
        """
        :param pins: the system's pins, shared by every device
        :param owner: the device's ID and what it's called: whoever asks for one of its pins is told
        :param stopping: says whether the device is being stopped: a wait for a pin's edges ends then
        """
        self._options = options
        self._system, self._log = system, log
        self._on_the_loop = on_the_loop
        self._devices: dict[tuple[int, int, str | None], Device] = {}
        self._ports: dict[str, Port] = {}
        self._pins, self._owner, self._stopping = pins, owner, stopping
        self._held: list[InputPin | OutputPin | PwmPin] = []
        # For an Output whose module can end: its pins stay as they are until the next one takes them
        self.keeps_pins = False

    def i2c(self, option: Any = None) -> Device:
        if self._on_the_loop():
            raise ModuleError(I2C_ON_THE_LOOP)
        value = option if option is not None else getattr(self._options, "i2c", None)
        address, number = getattr(value, "address", None), getattr(value, "bus", None)
        if address is None or number is None:
            raise ModuleError(
                "self.bus.i2c() needs an option of type i2c: one with the id i2c, or the one that's given to it"
            )
        path = getattr(value, "path", None)
        key = (int(number), int(str(address), 16), path)
        device = self._devices.get(key) or Device(self._system, key[0], key[1], path, self._on_the_loop, self._moved)
        # Said at once, in setup(), when the bus isn't there
        device.find()
        self._devices[key] = device
        return device

    def uart(self, option: Any = None) -> Port:
        if self._on_the_loop():
            raise ModuleError(UART_ON_THE_LOOP)
        value = option if option is not None else getattr(self._options, "uart", None)
        name, baud = getattr(value, "device", None), getattr(value, "baud", None)
        if name is None or baud is None:
            raise ModuleError(
                "self.bus.uart() needs an option of type uart: one with the id uart, or the one that's given to it"
            )
        port = self._ports.get(name)
        if port is None or port.closed:
            port = Port(str(name), int(baud))
            # Said at once, in setup(), when it isn't there
            port.open()
            self._ports[name] = port
        return port

    def addresses(self) -> list[tuple[int, int]]:
        """The I2C buses and addresses the module has asked for. From any thread."""
        return [(device.bus, device.address) for device in list(self._devices.values())]

    def output_pin(self, option: Any = None, active_low: bool = False, on: bool | None = None) -> OutputPin:
        pin = self._system_pins().output(self._pin_name(option), self._owner, active_low=active_low, on=on)
        self._has(pin)
        return pin

    def input_pin(
        self,
        option: Any = None,
        pull: str | None = None,
        debounce: float | None = None,
        active_low: bool = False,
        edges: bool = False,
    ) -> InputPin:
        pin = self._system_pins().input(
            self._pin_name(option),
            self._owner,
            pull=pull,
            debounce=debounce,
            active_low=active_low,
            edges=edges,
            stopping=self._stopping,
            on_the_loop=self._on_the_loop,
        )
        self._has(pin)
        return pin

    def pwm(self, option: Any = None) -> PwmPin:
        pin = self._system_pins().pwm(self._pin_name(option), self._owner)
        self._has(pin)
        return pin

    def _has(self, pin: InputPin | OutputPin | PwmPin) -> None:
        self._held = [*(held for held in self._held if not held.closed), pin]

    def _system_pins(self) -> Pins:
        if self._pins is None:
            self._pins = Pins(choose(None))
        return self._pins

    def _pin_name(self, option: Any) -> str:
        value = option if option is not None else getattr(self._options, "pin", None)
        if not value or not isinstance(value, str):
            raise ModuleError(
                "A pin needs an option of type gpio_pin with a pin chosen: the one with the id pin, or the "
                "one that's given"
            )
        return value

    def let_go_of_ports(self) -> None:
        """Another device can have the serial ports. A read that's waiting for one ends."""
        # A thread of the module can ask for one just now
        for port in list(self._ports.values()):
            port.close()
        self._ports = {}

    def let_go(self) -> None:
        """The module has ended, or couldn't be set up. It asks again for what it uses."""
        if not self.keeps_pins or self._pins is None:
            self.close()
            return
        for device in self._devices.values():
            device.close()
        self._devices = {}
        self.let_go_of_ports()
        self._pins.leave(self._owner[0])

    def close(self) -> None:
        """The device has stopped: what its module still holds can't be used any more."""
        for device in self._devices.values():
            device.close()
        self._devices = {}
        self.let_go_of_ports()
        for pin in self._held:
            try:
                pin.close()
            except Exception as error:
                self._log.warning("Letting go of %s: %s", pin.name, error)
        self._held = []
        if self._pins is not None:
            self._pins.release(self._owner[0])

    def _moved(self, asked: int, now: int, path: str) -> None:
        self._log.warning("I2C bus %s has the number %s now (%s): using it", asked, now, path)


# Seconds a module waits for a channel to be switched before it's told it wasn't
OUTPUT_TIMEOUT = 30.0
ONLY_A_FUNCTION = "Only a Function has requests: another device's switch is done once"


# In a thread that asks for a module's process: whether that process has ended. What's asked for on the
# loop from such a thread knows it too, so it can look right before it changes something.
ASKER_ENDED: ContextVar[Callable[[], bool]] = ContextVar("asker_ended", default=lambda: False)


class DeviceOutputs:
    """Switching other devices' output channels, for one device: ``self.outputs`` in a module."""

    def __init__(
        self,
        switch: Callable[..., Any],
        state: Callable[[str], str | float | None],
        loop: asyncio.AbstractEventLoop,
        by: str,
        log: logging.Logger | logging.LoggerAdapter[logging.Logger],
    ) -> None:
        """
        :param switch: the daemon's coroutine that sets a channel, by the channel's ID
        :param state: what a channel is at, by its ID
        :param by: what the device is called where a channel says what switched it
        """
        self._switch, self._state, self._loop, self._by, self._log = switch, state, loop, by, log

    def set(
        self,
        channel: Any,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        going_on: bool = False,
        lapses: float | None = None,
    ) -> Answer:
        # Nothing it asks for lasts, so nothing takes it over: going_on and lapses change nothing
        asked = self._switch(_channel_id(channel), state=state, amount=amount, duration=duration, by=self._by)
        try:
            on_the_loop = asyncio.get_running_loop() is self._loop
        except RuntimeError:
            on_the_loop = False
        if on_the_loop:
            # From an async def method, which can't wait here: done in a moment, and what goes wrong
            # is the device's log line
            task = self._loop.create_task(asked)
            task.add_done_callback(self._seen)
            return Answer("waiting", "It's being switched")
        waiting = asyncio.run_coroutine_threadsafe(asked, self._loop)
        try:
            waiting.result(OUTPUT_TIMEOUT)
        except concurrent.futures.TimeoutError:
            waiting.cancel()
            raise ModuleError(f"The channel wasn't switched in {OUTPUT_TIMEOUT:g} seconds") from None
        except LookupError as error:
            raise ModuleError(str(error)) from None
        return Answer("done")

    def off(self, channel: Any) -> Answer:
        return self.set(channel, "off")

    def release(self, channel: Any) -> None:
        raise ModuleError(ONLY_A_FUNCTION)

    def keep_off(self, channel: Any, why: str, wait: bool = True) -> Answer:
        raise ModuleError(ONLY_A_FUNCTION)

    def free(self, channel: Any) -> None:
        raise ModuleError(ONLY_A_FUNCTION)

    def state(self, channel: Any) -> str | float | None:
        return self._state(_channel_id(channel))

    def _seen(self, task: "asyncio.Task[Any]") -> None:
        if not task.cancelled() and task.exception() is not None:
            self._log.error("A channel wasn't switched: %s", task.exception())


def _channel_id(channel: Any) -> str:
    """The ID in an option of type channel, or the ID itself."""
    return str(getattr(channel, "channel", channel))


class NoOutputs:
    """For a device that runs without a daemon to switch through."""

    def set(
        self,
        channel: Any,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        going_on: bool = False,
        lapses: float | None = None,
    ) -> Answer:
        raise ModuleError("There's nothing to switch outputs with here")

    def off(self, channel: Any) -> Answer:
        return self.set(channel, "off")

    def release(self, channel: Any) -> None:
        self.set(channel)

    def keep_off(self, channel: Any, why: str, wait: bool = True) -> Answer:
        return self.set(channel)

    def free(self, channel: Any) -> None:
        self.set(channel)

    def state(self, channel: Any) -> str | float | None:
        return None


NOT_CHOSEN = "A module activates and commands only the devices chosen in its own options"
DEVICES_ON_THE_LOOP = "self.devices is for a plain def method: it waits for the other device"
# Seconds a module's thread waits for the daemon to start its Actions
ASKED_TIMEOUT = 30.0


class OtherDevices:
    """``self.devices``: other devices are activated and commanded by the daemon, for those the device's
    own saved options name. What a module passes is only ever looked up among them."""

    def __init__(
        self,
        context: "DeviceContext",
        module: LoadedModule,
        activate: Callable[[DeviceInfo, str, bool], Any],
        command: Callable[[DeviceInfo, str, str, Mapping[str, Any]], Any],
        loop: asyncio.AbstractEventLoop,
        state: Callable[[str], str],
    ) -> None:
        """
        :param state: how a device is doing, by its ID
        :param activate: the daemon's coroutine that activates a device for another one, or deactivates it
        :param command: the daemon's coroutine that runs a device's command for another one
        """
        self._context, self._module, self._loop = context, module, loop
        self._activate, self._command, self._state = activate, command, state

    def state(self, device: Any) -> str:
        return self._state(self._chosen(device, to_read=True))

    def activate(self, device: Any, active: bool = True) -> bool:
        if not isinstance(active, bool):
            raise ModuleError("A device is activated or deactivated: active is True or False")
        return bool(self._wait_for(self._activate(self._context.device, self._chosen(device), active)))

    def command(self, device: Any, command: str, **fields: Any) -> str:
        return str(self._wait_for(self._command(self._context.device, self._chosen(device), str(command), fields)))

    def _chosen(self, device: Any, to_read: bool = False) -> str:
        if ASKER_ENDED.get()():
            raise ModuleError(ENDED_TEXT)
        if device is None:
            raise ModuleError("No device is chosen")
        device_id = str(getattr(device, "device", device))
        options = self._module.options
        used = {
            one.id
            for one in option_tools.references(options, self._context.device.options)
            if one.target == "device"
            and (to_read or not (option_tools.option_at(options, one.option) or {}).get("reads"))
        }
        if device_id not in used:
            raise ModuleError(NOT_CHOSEN)
        return device_id

    def _wait_for(self, asked: Any) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            asked.close()
            raise ModuleError(DEVICES_ON_THE_LOOP)
        try:
            waiting = asyncio.run_coroutine_threadsafe(asked, self._loop)
        except RuntimeError:
            asked.close()
            raise ModuleError("Mycodo is stopping") from None
        try:
            return waiting.result()
        except concurrent.futures.CancelledError:
            raise ModuleError("Mycodo is stopping") from None


class NoDevices:
    """For a context that nothing activates or commands other devices for: a module's check."""

    def state(self, device: Any) -> str:
        raise ModuleError("No device can be looked at here")

    def activate(self, device: Any, active: bool = True) -> None:
        raise ModuleError("No device can be activated here")

    def command(self, device: Any, command: str, **fields: Any) -> str:
        raise ModuleError("No device's command can be run here")


def _transform(measurement: MeasurementInfo) -> Callable[[float], float] | None:
    """The change a measurement applies to each value before it's stored, if it has one."""
    transform = measurement.transform
    if not transform:
        return None
    if transform.get("type") == "linear":
        (from_low, from_high), (to_low, to_high) = transform["from"], transform["to"]
        if transform.get("invert"):
            to_low, to_high = to_high, to_low
        scale = (to_high - to_low) / (from_high - from_low)
        return lambda value: to_low + (value - from_low) * scale
    if transform.get("type") == "equation":
        return Expression(transform["expression"])
    raise ValueError(f"The measurement {measurement.name or measurement.kind} has a transform of an unknown type")


class DeviceContext:
    """The surroundings of one running device."""

    def __init__(
        self,
        device: DeviceInfo,
        module: LoadedModule,
        database: Database,
        writer: MeasurementWriter,
        store: MeasurementStore,
        units: Units,
        loop: asyncio.AbstractEventLoop,
        on_stored: Callable[[list[Point], bool], None] | None = None,
        buses: Buses | None = None,
        pins: Pins | None = None,
        outputs: Callable[[Any], Any] | None = None,
        on_change: Callable[[str], bool] | None = None,
        holds: Callable[[str], bool] | None = None,
        state: SavedState | None = None,
        devices: Callable[[Any], Any] | None = None,
        clock_right: Callable[[], bool] | None = None,
        methods: Methods | None = None,
        stored_in: Callable[[str], str | None] | None = None,
        shown_in: Callable[[str], str | None] | None = None,
        name_of: Callable[[str], str] | None = None,
    ) -> None:
        """
        :param name_of: what a measurement, a channel or a device is called, by its ID
        :param shown_in: and the unit its user chose to have it shown in, or ""
        :param stored_in: the unit another device's measurement is stored in, by its ID
        :param methods: what the methods of all devices have in common: the daemon's
        :param devices: makes what the module activates and commands other devices with, given this context
        :param clock_right: says whether the system's clock is known to be right
        :param state: its saved state, read already: the daemon reads it in its database's thread
        :param device: the device with its passwords and keys, as the service gives it with ``secrets=True``
        :param on_change: says whether a measurement is stored only when it changes, so its value
            holds until the next point
        :param holds: says whether such a measurement's device is running, so its last value is
            what it is now, however old
        :param on_stored: told the points of every store() on the daemon's loop, and whether they came late
        :param buses: the system's buses, shared by every device, so two on one bus take turns
        :param outputs: makes what the module switches other devices' channels with, given this context
        """
        self.device = device
        self._module, self._stored_in = module, stored_in or (lambda measurement_id: None)
        self._shown_in = shown_in or self._stored_in
        self._name_of = name_of or (lambda chosen: "")
        self.options = module.validate(device.options)
        self.channels: Mapping[int, Any] = {
            channel.number: SimpleNamespace(
                id=channel.id, number=channel.number, name=channel.name, options=_channel_options(module, channel)
            )
            for channel in device.channels
        }
        self.measurements: Mapping[int, MeasurementInfo] = {
            number: measurement for number, measurement in _stored_by(module, device).items() if measurement.enabled
        }
        logger = logging.getLogger(f"mycodo.device.{device.id}")
        logger.setLevel(logging.DEBUG if device.log_level == "debug" else logging.INFO)
        self.log: logging.Logger | logging.LoggerAdapter[logging.Logger] = _Named(logger, {"device": device.name})
        self.state = state if state is not None else SavedState(database, device.id)
        self.state.log = self.log
        # For a Function: what it was in the middle of, the one line it says of what it's doing, why it
        # can't know yet what it wants, and the time it asked to be run again at. Its runner reads them.
        self.run_state = RunState(self.state)
        self.shown = self.waits = ""
        self.details: dict[str, Any] = {}
        self.again: float | datetime | None = None
        # Why it wants no say over its channels, and whether this run is its period's own
        self.stands_down = ""
        # Whether its module has called waiting(): "waits" can be the daemon's own word too, as for the clock
        self.said_it_waits = False
        self.on_time = True
        # Saves some of its own options, on the loop: its runner has them before this returns
        self.on_save_options: Callable[[dict[str, Any]], Coroutine[Any, Any, None]] | None = None
        # The methods that are picked in its options
        self.methods = DeviceMethods(
            methods or Methods(database),
            self.state,
            self.log,
            lambda: self.device.period,
            lambda: option_tools.methods_chosen(module.options, self.device.options, hidden=True),
            (lambda: (device.id, self.device.name, bool(getattr(self.options, WAIT_FOR_CLOCK))))
            if (module.kind, module.id) == ("function", RUN_MODULE)
            else None,
            keep=lambda: int(getattr(self.options, KEEP_RUNS, 0) or 0),
        )
        self.units = units
        self._loop = loop
        self.bus = DeviceBus(
            self.options,
            buses or Buses(),
            self.log,
            self._on_the_loop,
            pins,
            (device.id, device.name),
            # Looked up when it's asked: the device's stop is made further down
            lambda: self._stop.is_set() or self.halted,
        )
        # Whether the module's process has ended, for one that has its own: a wait for a pin's edges ends then
        self.halted = False
        # Whether the log has room for one more line of what the module says
        self.may_log: Callable[[], bool] = lambda: True
        self._writer = writer
        self._store = store
        self._stop = threading.Event()
        self._on_stored = on_stored
        self._is_on_change = on_change or (lambda measurement_id: False)
        # Told what a module says is wrong while it runs, on the loop: its runner's
        self.on_problem: Callable[[str], None] | None = None
        # Told, for each channel a module stored a value of, what's wrong with it ("": nothing)
        self.on_refused: Callable[[dict[int, str]], None] | None = None
        self._holds = holds or (lambda measurement_id: False)
        self.outputs: Any = outputs(self) if outputs is not None else NoOutputs()
        self.devices: Any = devices(self) if devices is not None else NoDevices()
        self._clock_right = clock_right or (lambda: True)
        # Starts the device's Actions, on the loop, and says whether they were started: its lists'
        self.on_actions: Callable[[str, Mapping[str, Any]], bool] | None = None
        # Has a message sent to the user, on the loop, and says how it's sent
        self.on_message: Callable[[str, str, Sequence[str], Sequence[str], str], str] | None = None
        # Starts lists of them one after the other
        self.on_actions_in_order: Callable[[Sequence[tuple[str, Mapping[str, Any]]]], None] | None = None
        self.on_end_actions: Callable[[], None] | None = None
        # Each recorded measurement's way from the value the module reports to the value that's stored
        self._steps: dict[int, list[Callable[[float], float]]] = {}
        for number, measurement in self.measurements.items():
            steps: list[Callable[[float], float]] = []
            changed = _transform(measurement)
            if changed is not None:
                steps.append(changed)
            if measurement.storage_unit != measurement.source_unit:
                steps.append(units.conversion(measurement.source_unit, measurement.storage_unit))
            self._steps[number] = steps

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> None:
        """Ask the module to stop: its sleep() returns and ``stopping`` is true from now on."""
        self._stop.set()

    def go_on(self) -> None:
        """For an Action that was asked to end its run: the next one begins."""
        self._stop.clear()

    @property
    def clock_right(self) -> bool:
        return self._clock_right()

    def close(self) -> None:
        """The device's module has stopped: its hardware isn't used any more."""
        self.bus.close()

    def sleep(self, seconds: float) -> None:
        if self._on_the_loop():
            raise ModuleError("sleep() is for a plain def method. In an async def one: await asyncio.sleep(seconds)")
        self._stop.wait(seconds)

    def _on_the_loop(self) -> bool:
        """Whether this is called from the daemon's loop (an async def method), where waiting stops every device."""
        try:
            return asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    def latest(self, measurement: Any, max_age: timedelta | float | None = None) -> float | None:
        newest = self.reading(measurement, max_age)
        return None if newest is None else newest.value

    def reading(self, measurement: Any, max_age: timedelta | float | None = None) -> Reading | None:
        age = timedelta(seconds=max_age) if isinstance(max_age, int | float) else max_age
        measurement_id = _measurement_id(measurement)
        found = self._writer.newest(measurement_id, age, holds=self._holds(measurement_id))
        if found is None or (found[0].value < 0 and self._is_on_change(measurement_id)):
            # Stored when it changes, and negative: from then on what it's at isn't known
            return None
        return Reading(found[0].value, found[0].time, found[1])

    def method(self, option: Any) -> MethodAnswer:
        return self.methods.answer(option)

    def tracked(self, name: str) -> MethodAnswer:
        declared = {option["id"]: option for option in self._module.options}
        if name not in declared or f"{name}_source" not in declared:
            raise ModuleError(f"There's no value {str(name)[:40]!r} to track: declare it with tracking.options()")
        controlled = getattr(self.options, declared[name]["of"])
        unit = self._stored_in(controlled.measurement) if controlled is not None else None

        def converted(value: float, given: str | None) -> float:
            if given is None or unit is None:
                raise UnitError("The measurement that it's for isn't chosen, or isn't there any more")
            return self.units.convert(value, given, unit)

        def of_method(value: float, which: str) -> float:
            picked = self.methods.picked.get(tracking.picked_in(self, name))
            method = picked.method if picked is not None else None
            if method is not None and method.difference:
                raise ValueError("The method gives differences, and a value of its own is needed")
            of = other_of(method, which) if which and isinstance(method, Program) else method
            return converted(value, self.units.values_in(of.kind)) if of is not None and of.kind else value

        def of_measurement(value: float) -> float:
            followed = getattr(self.options, f"{name}_measurement")
            return converted(value, self._stored_in(followed.measurement) if followed is not None else None)

        return tracking.read(self, name, of_method, of_measurement)

    def program(self, option: Any) -> Run:
        return Run(lambda do, given: self.asked_of_program(option, do, given))

    def asked_of_program(self, option: Any, do: str, given: Mapping[str, Any]) -> dict[str, Any]:
        """What a module asks of its program, with the values of the measurements that its steps wait for."""
        if do != "look":
            return self.methods.program(option, do, given)
        others = given.get("others")
        by = {"": given.get("measurement"), **(others if isinstance(others, Mapping) else {})}
        max_age = float(given.get("max_age") or 0.0)
        measured, back = {}, {}
        for value, kind in self.methods.waits_for(option).items():
            if not by.get(value):
                continue
            measurement_id = str(by[value])
            newest = self.reading(measurement_id, max_age)
            try:
                unit = self.units.values_in(kind) if kind else ""
                its = self._stored_in(measurement_id) or "" if kind else ""
                # What's on or off, and a plain number, are what they are
                back[value] = self.units.conversion(unit, its) if kind else float
                if newest is not None:
                    was = self.units.convert(newest.value, its, unit) if kind else newest.value
                    measured[value] = (was, newest.time.timestamp())
            except UnitError as error:
                raise ModuleError(f"The measurement can't be compared with the program's values: {error}") from None
        found: dict[str, Any] = self.methods.program(option, do, {"max_age": max_age, "measured": measured})
        stands = found["answer"].get("stands") or {}
        waited, goal = str(stands.get("by") or ""), stands.get("to")
        found["measured"] = waited in measured
        if stands.get("near") and isinstance(goal, float) and waited in back:
            found["goal"] = back[waited](goal)
        return found

    def run_again(self, when: float | datetime) -> None:
        if isinstance(when, datetime):
            if when.utcoffset() is None:
                raise ModuleError("The time given to run_again() needs a time zone: datetime.now(UTC), for example")
        elif isinstance(when, bool) or not isinstance(when, int | float) or not math.isfinite(when) or when < 0:
            raise ModuleError("run_again() takes the seconds from now, or a time")
        self.again = when

    def show(self, text: str, details: Mapping[str, Any] | None = None) -> None:
        self.shown = str(text)[:SHOWN_MOST]
        self.details = _plain(details or {})

    def waiting(self, why: str) -> None:
        self.waits = str(why)[:SHOWN_MOST] or "It can't know yet what it wants"
        self.said_it_waits = True

    def stand_down(self, why: str) -> None:
        self.stands_down = str(why)[:SHOWN_MOST] or "It stands down"

    def save_options(self, values: Mapping[str, Any]) -> Any:
        """Save some of a Function's own options. Returns all of them, as they are now."""
        if self.on_save_options is None:
            raise ModuleError("Only a Function changes options of its own")
        if self._on_the_loop():
            raise ModuleError("save_options() waits for the database, so it's for a plain def method")
        declared = {option["id"]: option for option in self._module.options}
        for name in values:
            if name not in declared:
                raise ModuleError(f"There's no option {str(name)[:40]!r}")
            if not declared[name].get("live") or declared[name]["type"] in NOT_ITS_OWN:
                raise ModuleError(f"The option {name} isn't one that a module can change itself")
        saving = self.on_save_options({name: _as_given(value) for name, value in values.items()})
        try:
            asyncio.run_coroutine_threadsafe(saving, self._loop).result()
        except RuntimeError:
            saving.close()
            raise ModuleError("Mycodo is stopping") from None
        except concurrent.futures.CancelledError:
            raise ModuleError("Mycodo is stopping") from None
        return self.options

    def stored_in(self, measurement: Any) -> str | None:
        return self._stored_in(_measurement_id(measurement))

    def name_of(self, chosen: Any) -> str:
        for kind in ("measurement", "channel", "device"):
            chosen = getattr(chosen, kind, chosen)
        return self._name_of(str(chosen))

    def with_unit(self, measurement: Any, value: float, difference: bool = False, per: bool = False) -> str:
        measurement_id = _measurement_id(measurement)
        stored, shown = self._stored_in(measurement_id), self._shown_in(measurement_id)
        if stored is None:
            return number_in_words(value)
        if not (difference or per) and automatic(stored, shown):
            return said(value, stored)
        how = in_unit({"difference": difference, "per": per}, self.units, stored, shown or stored)
        try:
            value = how.out(value)
        except (ArithmeticError, ValueError):
            how = in_unit({"difference": difference, "per": per}, self.units, stored, stored)
        return f"{number_in_words(value)} {how.said}".rstrip()

    @property
    def period(self) -> float | None:
        return self.device.period

    def history(
        self,
        measurement: Any,
        since: datetime,
        until: datetime | None = None,
        every: timedelta | None = None,
        limit: int | None = None,
    ) -> list[tuple[datetime, float]]:
        if self._on_the_loop():
            raise ModuleError(HISTORY_ON_THE_LOOP)
        measurement_id, end = _measurement_id(measurement), until or datetime.now(UTC)
        # One stored when it changes starts from its last point before ``since``: what it was then
        request = read_values(
            self._store,
            measurement_id,
            since,
            end,
            every=every,
            on_change=self._is_on_change(measurement_id),
            limit=limit,
        )
        asked = asyncio.run_coroutine_threadsafe(request, self._loop)
        try:
            points = asked.result(HISTORY_TIMEOUT)
        except concurrent.futures.TimeoutError:
            asked.cancel()
            raise ModuleError(f"The store didn't answer in {HISTORY_TIMEOUT:g} seconds") from None
        except StoreError as error:
            raise ModuleError(f"Past values couldn't be read: {error}") from None
        return [(point.time, point.value) for point in points]

    def store(self, values: Mapping[int, float], time: datetime | None = None, late: bool = False) -> None:
        """A module's own store(): what a sensor can't have measured is told to its runner, which shows it."""
        refused = self.take(values, time, late)
        told = self.on_refused
        if told is None:
            return
        said = {number: refused.get(number, "") for number in values}
        if self._on_the_loop():
            told(said)
        else:
            self._loop.call_soon_threadsafe(told, said)

    def take(self, values: Mapping[int, float], time: datetime | None = None, late: bool = False) -> dict[int, str]:
        """Record values by channel: skipped when the measurement isn't recorded or the value isn't a number.
        Returns the channels whose value is outside what its measurement can be, with what's wrong:
        those aren't recorded either."""
        own_time = time is not None
        if time is None:
            time = datetime.now(UTC)
        elif not isinstance(time, datetime) or time.utcoffset() is None:
            # Said here, to the module: the writer would refuse it later, where nobody is told
            raise ModuleError("The time given to store() needs a time zone: datetime.now(UTC), not datetime.now()")
        points = []
        refused: dict[int, str] = {}
        for number, value in values.items():
            measurement = self.measurements.get(number)
            if measurement is None or value is None:
                # Not recorded (the user turned it off), or the module had no value this time
                continue
            try:
                converted = float(value)
                if impossible := self._outside(measurement, converted):
                    refused[number] = impossible
                    continue
                for step in self._steps[number]:
                    converted = step(converted)
                if not math.isfinite(converted):
                    raise ValueError(f"{value!r} isn't a number")
            except (ValueError, TypeError, ArithmeticError, ExpressionError, UnitError) as error:
                if self.may_log():
                    self.log.warning("Channel %s: the value %.200r wasn't stored: %.200s", number, value, error)
                continue
            points.append(Point(measurement.id, time, converted))
        if points and self._on_the_loop():
            self._deliver(points, own_time, late)
        elif points:
            # From a module's thread: the writer belongs to the daemon's loop
            self._loop.call_soon_threadsafe(self._deliver_later, points, own_time, late)
        return refused

    def _outside(self, measurement: MeasurementInfo, value: float) -> str:
        """What's wrong with a value the sensor can't have measured, or nothing."""
        low, high = measurement.range or (None, None)
        if not ((low is not None and value < low) or (high is not None and value > high)):
            return ""
        name = measurement.name or self.units.kind(measurement.reported_kind).name
        symbol = measurement.reported_unit
        with contextlib.suppress(UnitError):
            symbol = self.units.unit(symbol).symbol
        if low is None or high is None:
            can = f"{high:g} {symbol} at most" if low is None else f"{low:g} {symbol} at least"
        else:
            can = f"{low:g} to {high:g} {symbol}"
        return f"{name}: {value:g} {symbol} isn't a value it can have ({can}), so it isn't stored"

    def record(self, measurement_id: str, value: float, time: datetime | None = None) -> None:
        """Record one value of one of the device's measurements as it is: for what Mycodo records
        itself, such as what a channel is set to. On the daemon's loop."""
        self._deliver([Point(measurement_id, time or datetime.now(UTC), float(value))])

    def renamed(self, device: DeviceInfo) -> None:
        """The device has another name or log level: its log lines say so from now on."""
        self.device = device
        logging.getLogger(f"mycodo.device.{device.id}").setLevel(
            logging.DEBUG if device.log_level == "debug" else logging.INFO
        )
        if isinstance(self.log, logging.LoggerAdapter) and isinstance(self.log.extra, dict):
            self.log.extra["device"] = device.name

    def _deliver(self, points: list[Point], own_time: bool = False, late: bool = False) -> None:
        for point in points:
            self._writer.add(point, own_time)
        if self._on_stored is not None:
            self._on_stored(points, late)

    def _deliver_later(self, points: list[Point], own_time: bool, late: bool) -> None:
        """For values from a module's thread: its store() has returned, so a failure is the device's log line."""
        try:
            self._deliver(points, own_time, late)
        except Exception as error:
            self.log.error("Values weren't stored: %s: %s", type(error).__name__, error)

    def run_actions(self, which: str, values: Mapping[str, Any]) -> bool:
        start = self.on_actions
        if start is None:
            raise ModuleError(f"{self.device.name} has no Actions to run")
        if not isinstance(which, str) or not all(isinstance(name, str) for name in values):
            raise ModuleError("run_actions() takes the list's id, and values by their names")
        return self._started(lambda: start(which, dict(values)))

    def run_actions_in_order(self, lists: Sequence[tuple[str, Mapping[str, Any]]]) -> None:
        start = self.on_actions_in_order
        if start is None:
            raise ModuleError(f"{self.device.name} has no Actions to run")
        if not all(isinstance(which, str) and all(isinstance(name, str) for name in values) for which, values in lists):
            raise ModuleError("run_actions_in_order() takes a list's id with its values, for each")
        self._started(lambda: start(lists))

    def end_actions(self) -> None:
        end = self.on_end_actions
        if end is None:
            raise ModuleError(f"{self.device.name} has no Actions to end")
        self._started(end)

    def send_message(
        self, text: str, title: str = "", by: Sequence[str] = (), to: Sequence[str] = (), needed: str = ""
    ) -> str:
        send = self.on_message
        if send is None:
            raise ModuleError("No message can be sent here")
        if isinstance(by, str) or isinstance(to, str):
            raise ModuleError('send_message() takes lists: by=["email"]')
        if needed not in ("", "now", "still", "soon"):
            raise ModuleError('send_message() has needed="now", needed="still" or needed="soon"')
        ways, recipients = [str(one) for one in by], [str(one) for one in to]
        return self._started(lambda: send(str(text), str(title), ways, recipients, str(needed)))

    def _started(self, start: Callable[[], T]) -> T:
        """Have the loop start Actions, or something else of a moment, and wait until it has."""
        if self._on_the_loop():
            return start()
        started: concurrent.futures.Future[T] = concurrent.futures.Future()

        def begin() -> None:
            try:
                started.set_result(start())
            except Exception as error:
                started.set_exception(error)

        try:
            self._loop.call_soon_threadsafe(begin)
            return started.result(ASKED_TIMEOUT)
        except (RuntimeError, TimeoutError):
            raise ModuleError("Mycodo is stopping") from None

    def problem(self, message: str) -> None:
        told = self.on_problem
        if told is None:
            return
        if self._on_the_loop():
            told(str(message))
        else:
            self._loop.call_soon_threadsafe(told, str(message))


def number_in_words(value: float) -> str:
    """A number for a line someone reads: 22.35, 0.0123."""
    return f"{round(value, 2):.10g}" if abs(value) >= 1 or not value else f"{value:.3g}"


def _as_given(value: Any) -> Any:
    """An option's value as it's saved, from one a module has: what it was given in a command's field."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Values):
        return dict(vars(value))
    return value.isoformat() if isinstance(value, date | clock_time) else value


def _stored_by(module: LoadedModule, device: DeviceInfo) -> dict[int, MeasurementInfo]:
    """The measurement a module's values of each channel go to, also one the user turned off. What an Output's channel
    is set to isn't among them, unless the module declares it: Mycodo records that itself."""
    own = {(one["channel"], one["kind"]) for one in module.declaration.get("measurements", [])}
    # Of any type: a channel that was on or off can be one with a duty cycle by now
    states = {kind for kind, _ in STATE_MEASUREMENTS.values()} if device.kind == DeviceKind.OUTPUT else set()
    there = [one for one in device.measurements if (one.channel, one.kind) in own or one.kind not in states]
    # One the module had on that channel before, and doesn't any more, comes before what it has now
    there.sort(key=lambda one: (one.channel, one.kind) in own)
    return {one.channel: one for one in there if one.channel is not None}


def _channel_options(module: LoadedModule, channel: Any) -> Any:
    """A channel's options as the module declares them now, checked, like the device's own."""
    declared = {option["id"] for option in module.declaration.get("channel_options", [])}
    saved = {key: value for key, value in channel.options.items() if key in declared}
    try:
        return option_tools.validate(module.channel_options_model, saved)
    except InvalidOptions as error:
        raise ModuleError(
            f"The saved options of channel {channel.number} don't fit the module any more: {error}"
        ) from None


def _measurement_id(measurement: Any) -> str:
    """The ID in an option of type measurement, or the ID itself."""
    return str(getattr(measurement, "measurement", measurement))
