"""Testing a module without hardware and without a running Mycodo.

::

    from mycodo.module.testing import FakeContext, create

    def test_reads_the_sensor():
        context = FakeContext(latest={"...": 21.5})
        module = create(MyModule, {"offset": 2}, context)
        assert module.measure() == {0: 23.5}
        assert context.stored == []

``create`` checks the module's declaration and the options as Mycodo does, so a test also
catches a declaration that wouldn't load.
"""

import contextlib
import logging
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from mycodo.hardware.gpio import Edge
from mycodo.methods import Answer as MethodAnswer
from mycodo.methods import Is, Passed
from mycodo.module import tracking
from mycodo.module.base import About, Answer, Module, ModuleError, Reading
from mycodo.module.hardware import Bytes, PinError, PinInUse, PwmNotSetUp
from mycodo.module.program import Missed, Run
from mycodo.module.values import Values
from mycodo.units import Units


class FakeOutputs:
    """Records what a module asks of output channels, in ``calls``, and answers ``state`` from ``states``."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.states: dict[str, str | float] = {}
        # What about() says of each channel, by its ID: on or off without limits for one that isn't here
        self.channels: dict[str, About] = {}
        # What the next set(), off() and keep_off() answer
        self.answer = Answer("done")
        # The ``lapses`` of each set()
        self.lapses: list[float | None] = []
        # What took each channel over, by its ID: what set() with going_on answers
        self.taken: dict[str, str] = {}
        # What was asked of and counts still, which about() says too: a test empties it as time passes
        self.asked: set[str] = set()

    def set(
        self,
        channel: Any,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        going_on: bool = False,
        lapses: float | None = None,
    ) -> Answer:
        if going_on and (other := self.taken.get(_id(channel), "")):
            return Answer("taken_over", other)
        self.calls.append(("set", _id(channel), state, amount, duration))
        self.lapses.append(lapses)
        if state is not None or amount is not None:
            self.states[_id(channel)] = state if state is not None else amount  # type: ignore[assignment]
        self.asked.add(_id(channel))
        return self.answer

    def off(self, channel: Any) -> Answer:
        self.calls.append(("off", _id(channel)))
        self.asked.add(_id(channel))
        self.states[_id(channel)] = "off"
        return self.answer

    def release(self, channel: Any) -> None:
        self.calls.append(("release", _id(channel)))
        self.asked.discard(_id(channel))

    def keep_off(self, channel: Any, why: str, wait: bool = True) -> Answer:
        self.calls.append(("keep_off", _id(channel), why))
        self.states[_id(channel)] = "off"
        return self.answer

    def free(self, channel: Any) -> None:
        self.calls.append(("free", _id(channel)))

    def state(self, channel: Any) -> str | float | None:
        return self.states.get(_id(channel))

    def about(self, channel: Any) -> About:
        about = self.channels.get(_id(channel), About("on_off"))
        return replace(about, asked=about.type != "amount" and _id(channel) in self.asked)


class FakeDevices:
    """Records what a module asks of other devices: ``activated`` has each device's ID with True or False,
    ``commands`` each device's ID with the command and its fields. ``says`` is what a command answers,
    ``active`` which devices are active, and ``states`` how each is doing: a test sets what they are before."""

    def __init__(self) -> None:
        self.activated: list[tuple[str, bool]] = []
        self.active: dict[str, bool] = {}
        self.commands: list[tuple[str, str, dict[str, Any]]] = []
        self.says: dict[str, str] = {}
        self.states: dict[str, str] = {}

    def state(self, device: Any) -> str:
        return self.states.get(_id(device), "running" if self.active.get(_id(device)) else "inactive")

    def activate(self, device: Any, active: bool = True) -> bool:
        self.activated.append((_id(device), active))
        was = self.active.get(_id(device))
        self.active[_id(device)] = active
        return was is not active

    def command(self, device: Any, command: str, **fields: Any) -> str:
        self.commands.append((_id(device), command, dict(fields)))
        return self.says.get(command, "")


class FakeI2C:
    """A device on an I2C bus that a test plays: it answers from what the test gives it.

    ``registers`` holds what a register read answers, by register. Anything else the module
    reads comes from ``replies``, in order: bytes, or an exception to raise (``NoAnswer`` for a
    sensor that's still busy). ``written`` is everything the module sent.
    """

    def __init__(self, bus: int = 1, address: int = 0) -> None:
        self.bus, self.address = bus, address
        self.registers: dict[int, bytes] = {}
        self.replies: list[bytes | Exception] = []
        self.written: list[bytes] = []

    def write(self, data: Bytes) -> None:
        self.written.append(bytes(data))

    def read(self, count: int) -> bytes:
        return self._reply(count)

    def write_read(self, data: Bytes, count: int) -> bytes:
        sent = bytes(data)
        self.written.append(sent)
        if len(sent) == 1 and sent[0] in self.registers:
            return bytes(self.registers[sent[0]][:count])
        return self._reply(count)

    def read_register(self, register: int, count: int = 1) -> bytes:
        return self.write_read([register], count)

    def write_register(self, register: int, data: Bytes) -> None:
        self.written.append(bytes([register, *bytes(data)]))

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        yield

    def _reply(self, count: int) -> bytes:
        if not self.replies:
            raise AssertionError("The module read from the device, and the test has no reply for it")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return bytes(reply[:count])


class FakeUart:
    """A serial port that a test plays. ``written`` is everything the module sent, and ``replies`` what each of its
    reads gets, in order: bytes, or an exception to raise. Without one, nothing came in time."""

    def __init__(self, device: str = "/dev/serial0", baud: int = 9600) -> None:
        self.device, self.baud = device, baud
        self.replies: list[bytes | Exception] = []
        self.written: list[bytes] = []
        self.cleared = 0

    def write(self, data: Bytes) -> None:
        self.written.append(bytes(data))

    def read(self, count: int, timeout: float = 1.0) -> bytes:
        return self._reply()[:count]

    def read_until(self, end: Bytes = b"\n", timeout: float = 1.0) -> bytes:
        return self._reply()

    def clear(self) -> None:
        self.cleared += 1

    def _reply(self) -> bytes:
        reply = self.replies.pop(0) if self.replies else b""
        if isinstance(reply, Exception):
            raise reply
        return bytes(reply)


class FakeOutputPin:
    """A pin a module switches, played by a test: ``on`` is what it is now, ``switched`` everything it was set to."""

    def __init__(self, name: str, active_low: bool = False, on: bool | None = None) -> None:
        self.name, self.active_low = name, active_low
        # Left as it is when nothing is said: off, on a pin that was never switched
        self.is_on = bool(on)
        self.switched: list[bool] = []
        self.closed = False

    def on(self) -> None:
        self.set(True)

    def off(self) -> None:
        self.set(False)

    def set(self, on: bool) -> None:
        self.is_on = bool(on)
        self.switched.append(self.is_on)

    @property
    def value(self) -> bool:
        return self.is_on

    def close(self) -> None:
        self.closed = True


class FakeInputPin:
    """A pin a module reads, played by a test: set ``level`` for what ``read()`` gives, and ``play()`` edges."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.level = False
        self.pull: str | None = None
        self.debounce: float | None = None
        self.active_low = False
        self.watched = False
        self.closed = False
        self._edges: list[Edge] = []
        self._count = 0

    def play(self, rising: bool, seconds: float) -> None:
        """An edge the module gets from its next ``edges()``: ``seconds`` is the kernel's time of it."""
        self._count += 1
        self._edges.append(Edge(rising, seconds, self._count))
        self.level = rising

    def read(self) -> bool:
        return self.level

    def edges(self, timeout: float | None = None) -> list[Edge]:
        """Doesn't wait: a test runs at once."""
        if not self.watched:
            raise PinError(f"{self.name} wasn't asked for with edges=True, so its edges aren't kept")
        played, self._edges = self._edges, []
        return played

    def close(self) -> None:
        self.closed = True


class FakePwm:
    """A pin with PWM, played by a test: ``duty`` and ``frequency`` are what the module last set."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.duty, self.frequency = 0.0, 0.0
        self.sets: list[tuple[float, float]] = []
        self.closed = False

    def set(self, duty: float, frequency: float | None = None) -> None:
        if not 0 <= duty <= 100:
            raise PinError(f"A duty cycle is from 0 to 100, not {duty}")
        frequency = frequency if frequency is not None else self.frequency
        if not frequency or frequency <= 0:
            raise PinError("PWM needs a frequency above 0")
        self.duty, self.frequency = float(duty), float(frequency)
        self.sets.append((self.duty, self.frequency))

    def off(self) -> None:
        if self.frequency:
            self.set(0)

    def close(self) -> None:
        self.closed = True


class FakeBus:
    """The buses and pins of a module under test.

    ``context.bus.device(0x40)`` is what ``self.bus.i2c()`` gives the module, and ``context.bus.port()`` what
    ``self.bus.uart()`` does. ``context.bus.outputs``,
    ``.inputs`` and ``.pwms`` hold the pins the module asked for, by name; ``context.bus.input("GPIO4")``
    gives one before the module runs, to set its level or play edges. A name in ``pwm_missing`` is a
    pin the system has no PWM for.
    """

    def __init__(self, context: "FakeContext") -> None:
        self._context = context
        self.devices: dict[tuple[int, int], FakeI2C] = {}
        self.ports: dict[str, FakeUart] = {}
        self.outputs: dict[str, FakeOutputPin] = {}
        self.inputs: dict[str, FakeInputPin] = {}
        self.pwms: dict[str, FakePwm] = {}
        self.pwm_missing: set[str] = set()
        self._taken: set[str] = set()

    def input(self, name: str) -> FakeInputPin:
        """The input pin of that name, to give it a level or edges before the module asks for it."""
        return self.inputs.setdefault(name, FakeInputPin(name))

    def output_pin(self, option: Any = None, active_low: bool = False, on: bool | None = None) -> FakeOutputPin:
        name = self._take(option)
        self.outputs[name] = FakeOutputPin(name, active_low, on)
        return self.outputs[name]

    def input_pin(
        self,
        option: Any = None,
        pull: str | None = None,
        debounce: float | None = None,
        active_low: bool = False,
        edges: bool = False,
    ) -> FakeInputPin:
        if pull not in (None, "up", "down", "none"):
            raise PinError(f'A pull is "up", "down" or "none", not {pull!r}')
        if debounce is not None and debounce < 0:
            raise PinError(f"A debounce is a number of seconds, 0 or more, not {debounce!r}")
        pin = self.input(self._take(option))
        pin.pull, pin.debounce, pin.active_low, pin.watched = pull, debounce, active_low, edges
        return pin

    def pwm(self, option: Any = None) -> FakePwm:
        name = self._take(option)
        if name in self.pwm_missing:
            self._taken.discard(name)
            raise PwmNotSetUp(name, f"dtoverlay=pwm-gpio,gpio={name.removeprefix('GPIO')}")
        self.pwms[name] = FakePwm(name)
        return self.pwms[name]

    def _take(self, option: Any) -> str:
        value = option if option is not None else getattr(self._context.options, "pin", None)
        if not value or not isinstance(value, str):
            raise ModuleError(
                "A pin needs an option of type gpio_pin with a pin chosen: the one with the id pin, or the "
                "one that's given"
            )
        if value in self._taken:
            # As the daemon does
            raise PinInUse(f"{value} is taken twice by this device: a device asks for a pin once")
        self._taken.add(value)
        return value

    def device(self, address: int, bus: int = 1) -> FakeI2C:
        """The device at an address, to give it its registers and replies before the module runs."""
        return self.devices.setdefault((bus, address), FakeI2C(bus, address))

    def port(self, device: str = "/dev/serial0") -> FakeUart:
        """The serial port of a name, to give it its replies before the module runs."""
        return self.ports.setdefault(device, FakeUart(device))

    def uart(self, option: Any = None) -> FakeUart:
        value = option if option is not None else getattr(self._context.options, "uart", None)
        if value is None:
            raise ModuleError(
                "self.bus.uart() needs an option of type uart: one with the id uart, or the one that's given to it"
            )
        port = self.port(str(value.device))
        port.baud = int(value.baud)
        return port

    def i2c(self, option: Any = None) -> FakeI2C:
        value = option if option is not None else getattr(self._context.options, "i2c", None)
        if value is None:
            raise ModuleError(
                "self.bus.i2c() needs an option of type i2c: one with the id i2c, or the one that's given to it"
            )
        return self.device(int(str(value.address), 16), int(value.bus))


class FakeContext:
    """What a module under test gets in place of the daemon. Everything it does is recorded here."""

    def __init__(
        self,
        latest: Mapping[str, float] | None = None,
        history: Mapping[str, list[tuple[datetime, float]]] | None = None,
        state: Mapping[str, Any] | None = None,
        channels: Mapping[int, Any] | None = None,
        measurements: Mapping[int, Any] | None = None,
        methods: Mapping[str, MethodAnswer | float | bool | None] | None = None,
    ) -> None:
        """
        :param methods: what the methods give, by the option each is picked in or by its ID: an answer, a
            value, or None for "nothing from here"
        :param latest: other measurements' newest values, by measurement ID
        :param history: other measurements' past values, by measurement ID
        :param state: what the module saved before
        """
        self.options: Any = None
        self.channels: Mapping[int, Any] = channels or {}
        self.measurements: Mapping[int, Any] = measurements or {}
        self.log = logging.getLogger("mycodo.module.testing")
        self.state: dict[str, Any] = dict(state or {})
        # What a Function was in the middle of, what it says it's doing or waits for, and the time it
        # asked to be run again at
        self.run_state: dict[str, Any] = {}
        self.shown = self.waits = ""
        self.details: dict[str, Any] = {}
        self.again: float | datetime | None = None
        # Why it wants no say over its channels, whether a run is its period's own, and the options it saved
        self.stands_down = ""
        self.on_time = True
        self.period: float | None = 60.0
        self.saved_options: list[dict[str, Any]] = []
        self.outputs = FakeOutputs()
        self.devices = FakeDevices()
        # Whether the system's clock is known to be right, and what run_actions() answers: whether they
        # were started
        self.clock_right = True
        self.actions_start = True
        self.units = Units()
        self.bus = FakeBus(self)
        self.stopping = False
        self.latest_values = dict(latest or {})
        # The unit each measurement is stored in, by its ID, for stored_in()
        self.stored_units: dict[str, str] = {}
        # What a measurement, a channel or a device is called, by its ID, for name_of(): the ID for one that isn't here
        self.names: dict[str, str] = {}
        self.history_values = dict(history or {})
        self.method_values = dict(methods or {})
        # What was done with a program, in order, and the steps it passed that weren't asked for yet
        self.program_asked: list[tuple[str, dict[str, Any]]] = []
        self.program_passed: list[Passed] = []
        self.program_over_in: Passed | None = None
        # The step of a program that was picked instead, by the ID of the one it goes on as
        self.program_carried: dict[str, str] = {}
        # The value its step waits for, and whether the measurement it was given has one that's new enough
        self.program_goal: float | None = None
        # The measurements it was given last, by the ID of the program's value that each is for
        self.program_given: dict[str, str] = {}
        self.program_measured = True
        # What was to do in the steps before and wasn't done
        self.program_missed: list[Missed] = []
        # What the module recorded with store(), slept for, and passed to its Actions
        self.stored: list[tuple[dict[int, float], datetime | None]] = []
        # Those of them that the module said are late
        self.stored_late: list[tuple[dict[int, float], datetime | None]] = []
        self.slept: list[float] = []
        self.actions_run: list[dict[str, Any]] = []
        # How often the module ended them
        self.actions_ended = 0
        # Which list each of them was for: "" where a Function has one
        self.lists_run: list[str] = []
        self.problems: list[str] = []
        # The messages it had sent, each with its text, title, by and to. ``cant_send`` is why none can be.
        self.messages: list[dict[str, Any]] = []
        self.cant_send = ""

    def latest(self, measurement: Any, max_age: timedelta | float | None = None) -> float | None:
        return self.latest_values.get(_id(measurement))

    def reading(self, measurement: Any, max_age: timedelta | float | None = None) -> Reading | None:
        """The value in ``latest_values``, as one that came just now."""
        value = self.latest_values.get(_id(measurement))
        return None if value is None else Reading(value, datetime.now(UTC), 0.0)

    def method(self, option: Any) -> MethodAnswer:
        """What ``method_values`` has for it. It has no value when that has nothing."""
        named = _id(option)
        if option is None or named not in self.method_values:
            return MethodAnswer(Is.NO_VALUE, why="No method is picked" if option is None else f"No answer for {named}")
        given = self.method_values[named]
        if isinstance(given, MethodAnswer):
            return given
        return MethodAnswer(Is.NOTHING if given is None else Is.VALUE, given)

    def tracked(self, name: str) -> MethodAnswer:
        """As in Mycodo, from the options, ``method_values`` and ``latest_values``. Nothing is converted: the
        values given for a test are in the unit of the measurement that's controlled."""
        return tracking.read(self, name)

    def program(self, option: Any) -> Run:
        """What ``method_values`` has for it, whatever is done with it: that's noted in ``program_asked``. The
        steps in ``program_passed`` are given once, when it's known where it stands."""

        def ask(do: str, given: Mapping[str, Any]) -> Mapping[str, Any]:
            if do == "look":
                own = {"": given["measurement"]} if given.get("measurement") else {}
                self.program_given = {**own, **(given.get("others") or {})}
                answer = self.method(option)
                if answer.stands is None:
                    return {"answer": answer.plain()}
                passed, self.program_passed = self.program_passed, []
                carried, self.program_carried = self.program_carried, {}
                found: dict[str, Any] = {
                    "answer": answer.plain(),
                    "passed": [one.plain() for one in passed],
                    "carried": carried,
                }
                found |= {
                    "goal": self.program_goal,
                    "measured": answer.stands.by in self.program_given and self.program_measured,
                    "missed": [one.plain() for one in self.program_missed],
                }
                over_in = self.program_over_in
                return found | ({"over_in": over_in.plain()} if over_in is not None else {})
            if do != "answer":
                self.program_asked.append((do, dict(given)))
            return {"answer": self.method(option).plain()}

        return Run(ask)

    def run_again(self, when: float | datetime) -> None:
        self.again = when

    def show(self, text: str, details: Mapping[str, Any] | None = None) -> None:
        self.shown, self.details = text, dict(details or {})

    def waiting(self, why: str) -> None:
        self.waits = why

    def stand_down(self, why: str) -> None:
        self.stands_down = why

    def save_options(self, values: Mapping[str, Any]) -> Any:
        """The options with these, not checked: noted in ``saved_options``."""
        self.saved_options.append(dict(values))
        return Values({**vars(self.options), **values})

    def stored_in(self, measurement: Any) -> str | None:
        """What ``stored_units`` has for it, by its ID."""
        return self.stored_units.get(_id(measurement))

    def name_of(self, chosen: Any) -> str:
        return self.names.get(_id(chosen), _id(chosen))

    def with_unit(self, measurement: Any, value: float, difference: bool = False, per: bool = False) -> str:
        return f"{round(value, 2):g}"

    def history(
        self, measurement: Any, since: datetime, until: datetime | None = None, every: timedelta | None = None
    ) -> list[tuple[datetime, float]]:
        return [
            (time, value)
            for time, value in self.history_values.get(_id(measurement), [])
            if time >= since and (until is None or time < until)
        ]

    def store(self, values: Mapping[int, float], time: datetime | None = None, late: bool = False) -> None:
        if time is not None and (not isinstance(time, datetime) or time.utcoffset() is None):
            # As the daemon does
            raise ModuleError("The time given to store() needs a time zone: datetime.now(UTC), not datetime.now()")
        self.stored.append((dict(values), time))
        if late:
            self.stored_late.append((dict(values), time))

    def sleep(self, seconds: float) -> None:
        """Doesn't wait: a test runs at once."""
        self.slept.append(seconds)

    def send_message(
        self, text: str, title: str = "", by: Sequence[str] = (), to: Sequence[str] = (), needed: str = ""
    ) -> str:
        if self.cant_send:
            raise ModuleError(self.cant_send)
        said = {"text": text, "title": title, "by": list(by), "to": list(to)}
        self.messages.append(said | ({"needed": needed} if needed else {}))
        return "To be sent"

    def run_actions(self, which: str, values: Mapping[str, Any]) -> bool:
        self.actions_run.append(dict(values))
        self.lists_run.append(which)
        return self.actions_start

    def run_actions_in_order(self, lists: Sequence[tuple[str, Mapping[str, Any]]]) -> None:
        for which, values in lists:
            self.run_actions(which, values)

    def end_actions(self) -> None:
        self.actions_ended += 1

    def problem(self, message: str) -> None:
        """What the module said is wrong, the newest last: "" when it was right again."""
        self.problems.append(message)


def _id(reference: Any) -> str:
    """The ID in an option that points at a measurement or a channel, or the ID itself."""
    for name in ("measurement", "channel", "device", "method"):
        if hasattr(reference, name):
            return str(getattr(reference, name))
    return str(reference)


def create(cls: type[Module], options: Mapping[str, Any] | None = None, context: FakeContext | None = None) -> Module:
    """An instance of a module's class with these options, as Mycodo would make it.

    Raises AssertionError listing what's wrong with the module's declaration, and InvalidOptions
    for options the module doesn't accept.
    """
    # Imported here: a module file imports mycodo.module, which this package is part of
    from mycodo.registry.loader import ModuleLoadError, from_namespace
    from mycodo.registry.options import finished

    try:
        loaded = from_namespace(sys.modules[cls.__module__], Units(), "test", cls.__module__)
    except ModuleLoadError as error:
        raise AssertionError(str(error)) from None
    context = context or FakeContext()
    context.options = finished(loaded.validate(options or {}))
    assert loaded.cls is not None
    return loaded.cls(context)
