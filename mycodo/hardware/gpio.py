"""Pins: the lines of the system's GPIO chips, and PWM through the kernel.

A pin is named as its board names it (mycodo.boards), or, on a system no board file describes,
as the kernel names the line. One device has a pin at a time: a second is told who has it.

Lines go through libgpiod's own Python bindings (``gpiod``, Linux only, imported when first
used). PWM goes through /sys/class/pwm, where the hardware PWM and the kernel's software PWM
(pwm-gpio, on any pin) look the same. Both need a line in the firmware's config.txt before the
kernel has them: what a pin is missing is said with that line.
"""

import contextlib
import struct
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from mycodo.boards import Board, Pin
from mycodo.module.hardware import NoSuchPin, PinError, PinInUse, PwmNotSetUp

SYS = Path("/sys")
DEV = Path("/dev")
ROOT = Path("/")
# What every line Mycodo holds is marked with in the kernel's list
CONSUMER = "mycodo"
# How long the files of a PWM channel that was just asked for are waited for: the system gives them
# to the gpio group a moment after they appear
PWM_FILES_WAIT = 2.0
SOFTWARE_PWM = "pwm-gpio"


@dataclass(frozen=True)
class LineInfo:
    """A line of a GPIO chip, as the kernel describes it."""

    chip: str
    offset: int
    name: str = ""
    used: bool = False
    consumer: str = ""


@dataclass(frozen=True)
class Edge:
    """A line going from one level to the other."""

    # True for off to on
    rising: bool
    # When, by the kernel's clock that never jumps: for the time between two edges
    seconds: float


class Line(Protocol):
    """A line this process holds."""

    def set(self, on: bool) -> None: ...

    def get(self) -> bool: ...

    def edges(self, timeout: float | None) -> list[tuple[bool, int]]:
        """The edges since the last call as (rising, nanoseconds), waiting up to ``timeout`` for a first."""

    def close(self) -> None: ...


class Chips(Protocol):
    """The system's GPIO chips. The real one is LinuxChips; tests play one."""

    def lines(self) -> list[LineInfo]: ...

    def request(
        self,
        chip: str,
        offset: int,
        *,
        output: bool,
        active_low: bool = False,
        on: bool = False,
        pull: str | None = None,
        debounce: float | None = None,
        edges: bool = False,
    ) -> Line: ...


class LinuxChips:
    """The GPIO chips of this system, through libgpiod."""

    def __init__(self, dev: Path = DEV) -> None:
        self._dev = dev

    def _paths(self) -> Iterator[Path]:
        # A link is another name for a chip that's listed anyway (gpiochip4 on a Raspberry Pi)
        return (path for path in sorted(self._dev.glob("gpiochip*")) if not path.is_symlink())

    def lines(self) -> list[LineInfo]:
        import gpiod

        found = []
        for path in self._paths():
            try:
                with gpiod.Chip(str(path)) as chip:
                    label = chip.get_info().label
                    for offset in range(chip.get_info().num_lines):
                        line = chip.get_line_info(offset)
                        found.append(LineInfo(label, offset, line.name or "", bool(line.used), line.consumer or ""))
            except OSError:
                # A chip that went away, or one this user may not open: its lines aren't offered
                continue
        return found

    def request(
        self,
        chip: str,
        offset: int,
        *,
        output: bool,
        active_low: bool = False,
        on: bool = False,
        pull: str | None = None,
        debounce: float | None = None,
        edges: bool = False,
    ) -> Line:
        from datetime import timedelta

        import gpiod
        from gpiod.line import Bias, Clock, Direction, Value
        from gpiod.line import Edge as Edges

        path = self._path(chip)
        settings: dict[str, Any] = {"active_low": active_low}
        if output:
            settings |= {"direction": Direction.OUTPUT, "output_value": Value.ACTIVE if on else Value.INACTIVE}
        else:
            settings |= {
                "direction": Direction.INPUT,
                "bias": {"up": Bias.PULL_UP, "down": Bias.PULL_DOWN, "none": Bias.DISABLED, None: Bias.AS_IS}[pull],
            }
            if edges:
                settings |= {"edge_detection": Edges.BOTH, "event_clock": Clock.MONOTONIC}
            if debounce:
                settings["debounce_period"] = timedelta(seconds=debounce)
        request = gpiod.request_lines(
            str(path),
            consumer=CONSUMER,
            config={offset: gpiod.LineSettings(**settings)},
            # Enough for a burst (a DHT22's answer is 84 edges) between two reads
            event_buffer_size=1024 if edges else None,
        )
        return _LinuxLine(request, offset)

    def _path(self, label: str) -> Path:
        import gpiod

        for path in self._paths():
            try:
                with gpiod.Chip(str(path)) as chip:
                    if chip.get_info().label == label:
                        return path
            except OSError:
                continue
        raise PinError(f"This system has no GPIO chip called {label}")


class _LinuxLine:
    def __init__(self, request: Any, offset: int) -> None:
        self._request, self._offset = request, offset

    def set(self, on: bool) -> None:
        from gpiod.line import Value

        self._request.set_value(self._offset, Value.ACTIVE if on else Value.INACTIVE)

    def get(self) -> bool:
        from gpiod.line import Value

        return bool(self._request.get_value(self._offset) == Value.ACTIVE)

    def edges(self, timeout: float | None) -> list[tuple[bool, int]]:
        from gpiod import EdgeEvent

        if not self._request.wait_edge_events(timeout):
            return []
        return [
            (event.event_type == EdgeEvent.Type.RISING_EDGE, event.timestamp_ns)
            for event in self._request.read_edge_events()
        ]

    def close(self) -> None:
        self._request.release()


@dataclass(frozen=True)
class PinState:
    """A pin as a page lists it: what it is, and who has it now."""

    name: str
    header: int | None = None
    also: str = ""
    # Not offered: the system needs it
    reserved: bool = False
    # Who has it: a device of Mycodo's, or the system. Empty when it's free.
    holder: str = ""
    # The ID of the device of Mycodo's that has it
    device_id: str | None = None
    # "hardware" or "software" where PWM is set up for it now, and what it could have: "hardware" for a
    # pin of the hardware PWM, "software" for every other
    pwm: str | None = None
    pwm_possible: str = "software"


class OutputPin:
    """A pin a module switches: ``self.bus.output_pin()``."""

    def __init__(self, name: str, line: Line, close: Any) -> None:
        self.name = name
        self._line, self._close = line, close

    def on(self) -> None:
        self.set(True)

    def off(self) -> None:
        self.set(False)

    def set(self, on: bool) -> None:
        with _said(self.name):
            self._line.set(bool(on))

    @property
    def value(self) -> bool:
        """Whether it's on, as the pin itself says."""
        with _said(self.name):
            return self._line.get()

    def close(self) -> None:
        self._close()


class InputPin:
    """A pin a module reads: ``self.bus.input_pin()``."""

    def __init__(self, name: str, line: Line, close: Any) -> None:
        self.name = name
        self._line, self._close = line, close

    def read(self) -> bool:
        with _said(self.name):
            return self._line.get()

    def edges(self, timeout: float | None = None) -> list[Edge]:
        """The changes of level since the last call, the oldest first, waiting up to ``timeout``
        seconds for a first one. Each has the kernel's own time: how long a module takes to ask
        doesn't change what it measures."""
        with _said(self.name):
            return [Edge(rising, nanoseconds / 1e9) for rising, nanoseconds in self._line.edges(timeout)]

    def close(self) -> None:
        self._close()


class PwmPin:
    """A pin whose share of the time on is set: ``self.bus.pwm()``."""

    def __init__(self, name: str, directory: Path, kind: str, close: Any) -> None:
        """
        :param directory: the channel's folder in /sys/class/pwm, which exists and can be written
        """
        self.name, self.kind = name, kind
        self._directory, self._close = directory, close
        self.duty, self.frequency = 0.0, 0.0

    def set(self, duty: float, frequency: float | None = None) -> None:
        """
        :param duty: the share of the time on, 0 to 100
        :param frequency: cycles per second. The one it has when left out.
        """
        if not 0 <= duty <= 100:
            raise PinError(f"A duty cycle is from 0 to 100, not {duty}")
        frequency = frequency if frequency is not None else self.frequency
        if not frequency or frequency <= 0:
            raise PinError("PWM needs a frequency above 0")
        period = max(1, round(1e9 / frequency))
        with _said(self.name):
            if period != self._number("period"):
                # The time on can't be longer than a cycle, also not for a moment
                self._write("duty_cycle", 0)
                self._write("period", period)
            self._write("duty_cycle", round(period * duty / 100))
            if self._number("enable") != 1:
                self._write("enable", 1)
        self.duty, self.frequency = float(duty), float(frequency)

    def off(self) -> None:
        if self.frequency:
            self.set(0)

    def close(self) -> None:
        """Lets go of the pin, which stays as it was last set: Mycodo switches a channel to its
        shutdown state before this, and what's on the pin shouldn't jump after it."""
        self._close()

    def _number(self, name: str) -> int:
        return int((self._directory / name).read_text().strip() or 0)

    def _write(self, name: str, value: int) -> None:
        (self._directory / name).write_text(str(value))


class Pins:
    """The pins of this system, shared by every device: who has which, and how each is reached."""

    def __init__(self, board: Board | None, chips: Chips | None = None, sys: Path = SYS, root: Path = ROOT) -> None:
        """
        :param board: the board this system is, or None for one no board file describes
        :param chips: the GPIO chips, when not this system's own
        """
        self._given = board
        self._chips: Chips = chips if chips is not None else LinuxChips()
        self._sys, self._root = sys, root
        self._lock = threading.Lock()
        # Who has each pin, by the pin's name: a device's ID and what the device is called
        self._held: dict[str, tuple[str, str]] = {}
        self._generic: Board | None = None

    @property
    def board(self) -> Board:
        """The board, or every line the kernel names where no file describes the system."""
        if self._given is not None:
            return self._given
        if self._generic is None:
            self._generic = _as_the_kernel_names_them(self._lines())
        return self._generic

    def states(self) -> list[PinState]:
        """Every pin with who has it, for a page to offer."""
        board = self.board
        kernel = {(line.chip, line.offset): line for line in self._lines()}
        ready = self._pwm_ready(board)
        with self._lock:
            held = dict(self._held)
        listed = []
        for pin in board.pins:
            line = kernel.get((pin.chip or board.chip, pin.line))
            holder, device_id = "", None
            if pin.name in held:
                device_id, holder = held[pin.name]
            elif line is not None and line.used and not line.consumer.startswith("pwm_gpio"):
                # Held by the kernel for something else (an I2C bus on these pins), or by another program
                holder = f"the system ({line.consumer})" if line.consumer else "the system"
            listed.append(
                PinState(
                    name=pin.name,
                    header=pin.header,
                    also=pin.also,
                    reserved=pin.reserved,
                    holder=holder,
                    device_id=device_id,
                    pwm=ready.get(pin.name),
                    pwm_possible="hardware" if pin.pwm_channel is not None else "software",
                )
            )
        return listed

    def output(self, name: str, owner: tuple[str, str], active_low: bool = False, on: bool = False) -> OutputPin:
        """A pin to switch, for one device.

        :param owner: the device's ID and what it's called, which whoever asks for the pin next is told
        :param active_low: True for something that's on while the pin is low, as many relay boards are
        :param on: what it starts as
        """
        pin = self._take(name, owner)
        try:
            line = self._request(pin, output=True, active_low=active_low, on=on)
        except BaseException:
            self._let_go(pin.name, owner)
            raise
        return OutputPin(pin.name, line, lambda: self._closed(pin.name, owner, line))

    def input(
        self,
        name: str,
        owner: tuple[str, str],
        pull: str | None = None,
        debounce: float | None = None,
        active_low: bool = False,
        edges: bool = True,
    ) -> InputPin:
        """A pin to read, for one device.

        :param pull: "up", "down" or "none" for the pin's own resistor, or None to leave it as it is
        :param debounce: seconds a level has to last to count, for a switch that bounces
        """
        if pull not in (None, "up", "down", "none"):
            raise PinError(f'A pull is "up", "down" or "none", not {pull!r}')
        pin = self._take(name, owner)
        try:
            line = self._request(pin, output=False, active_low=active_low, pull=pull, debounce=debounce, edges=edges)
        except BaseException:
            self._let_go(pin.name, owner)
            raise
        return InputPin(pin.name, line, lambda: self._closed(pin.name, owner, line))

    def pwm(self, name: str, owner: tuple[str, str]) -> PwmPin:
        """A pin whose share of the time on is set, for one device. Raises PwmNotSetUp, with the
        line config.txt needs, when the kernel has no PWM for this pin."""
        pin = self._take(name, owner)
        try:
            found = find_pwm(pin, self.board, self._sys, self._root)
            if found is None:
                raise PwmNotSetUp(pin.name, pwm_line(pin))
            chip, channel, kind = found
            directory = _exported(chip, channel, pin.name)
        except BaseException:
            self._let_go(pin.name, owner)
            raise
        return PwmPin(pin.name, directory, kind, lambda: self._let_go(pin.name, owner))

    def release(self, device_id: str) -> None:
        """A device has stopped: nothing is held for it any more."""
        with self._lock:
            for name in [name for name, (holder, _) in self._held.items() if holder == device_id]:
                del self._held[name]

    def _lines(self) -> list[LineInfo]:
        try:
            return self._chips.lines()
        except ImportError:
            # Not a system with libgpiod's bindings (they're for Linux): one without pins
            return []

    def _take(self, name: str, owner: tuple[str, str]) -> Pin:
        board = self.board
        pin = board.pin(str(name))
        if pin is None:
            if not board.pins:
                raise NoSuchPin(f"This system has no pins Mycodo can use, so there's no {name}")
            raise NoSuchPin(f"{board.name} has no pin called {name}")
        if pin.reserved:
            raise PinInUse(f"{pin.name} is the system's ({pin.also}) and can't be used")
        with self._lock:
            holder = self._held.get(pin.name)
            if holder is not None and holder[0] != owner[0]:
                raise PinInUse(f"{pin.name} is used by {holder[1]}: one device has a pin at a time")
            if holder is not None:
                raise PinInUse(f"{pin.name} is taken twice by {owner[1]}: a device asks for a pin once")
            self._held[pin.name] = owner
        return pin

    def _let_go(self, name: str, owner: tuple[str, str]) -> None:
        with self._lock:
            if self._held.get(name, ("", ""))[0] == owner[0]:
                del self._held[name]

    def _closed(self, name: str, owner: tuple[str, str], line: Line) -> None:
        try:
            line.close()
        finally:
            self._let_go(name, owner)

    def _request(self, pin: Pin, **how: Any) -> Line:
        chip = pin.chip or self.board.chip
        try:
            return self._chips.request(chip, pin.line, **how)
        except ImportError:
            raise PinError("Pins need libgpiod's Python bindings (gpiod), which this system doesn't have") from None
        except PermissionError:
            raise PinError(
                f"Mycodo may not use {pin.name}: its user has to be in the group the GPIO chips belong to (gpio)"
            ) from None
        except OSError as error:
            if getattr(error, "errno", None) == 16:
                holder = next(
                    (line.consumer for line in self._lines() if (line.chip, line.offset) == (chip, pin.line)), ""
                )
                by = f" ({holder})" if holder else ""
                raise PinInUse(f"{pin.name} is used by the system or another program{by}") from None
            raise PinError(f"{pin.name} can't be used: {error.strerror or error}") from None

    def _pwm_ready(self, board: Board) -> dict[str, str]:
        ready = {}
        for pin in board.pins:
            found = find_pwm(pin, board, self._sys, self._root)
            if found is not None:
                ready[pin.name] = found[2]
        return ready


def find_pwm(pin: Pin, board: Board, sys: Path = SYS, root: Path = ROOT) -> tuple[Path, int, str] | None:
    """The PWM chip and channel the kernel has for a pin now, and whether it's "hardware" or "software".

    A chip is known by what its device says it is, never by its number, which depends on the
    order things were loaded in.
    """
    for chip in sorted((sys / "class/pwm").glob("pwmchip*")):
        node = chip / "device/of_node"
        said = _names(node / "compatible")
        if SOFTWARE_PWM in said:
            # gpios = <the GPIO chip, the line, flags>
            wired = _words(node / "gpios")
            if len(wired) >= 2 and wired[1] == pin.line and not pin.chip:
                return chip, 0, "software"
        elif pin.pwm_channel is not None and board.pwm_compatible in said:
            routed = _words(root / board.pwm_routed) if board.pwm_routed else []
            if pin.line in routed:
                return chip, pin.pwm_channel, "hardware"
    return None


def pwm_line(pin: Pin) -> str:
    """The line the firmware's config.txt needs for PWM on a pin."""
    if pin.pwm_channel is not None:
        return f"dtoverlay=pwm,pin={pin.line},func={pin.pwm_function}"
    return f"dtoverlay=pwm-gpio,gpio={pin.line}"


def _exported(chip: Path, channel: int, name: str) -> Path:
    directory = chip / f"pwm{channel}"
    try:
        if not directory.exists():
            (chip / "export").write_text(str(channel))
        # Its files are root's when they appear, and the gpio group's a moment later
        until = time.monotonic() + PWM_FILES_WAIT
        while True:
            try:
                with (directory / "period").open("r+"):
                    return directory
            except (PermissionError, FileNotFoundError):
                if time.monotonic() >= until:
                    raise
                time.sleep(0.01)
    except PermissionError:
        raise PinError(
            f"Mycodo may not use PWM on {name}: its user has to be in the group /sys/class/pwm belongs to (gpio)"
        ) from None
    except OSError as error:
        raise PinError(f"PWM on {name} can't be used: {error.strerror or error}") from None


def _as_the_kernel_names_them(lines: list[LineInfo]) -> Board:
    """A board made of every line the kernel has, for a system no board file describes."""
    names = [line.name for line in lines if line.name]
    pins = []
    for line in lines:
        # A name the kernel gives twice, or not at all, doesn't say which line is meant
        unique = line.name and names.count(line.name) == 1
        pins.append(Pin(name=line.name if unique else f"{line.chip}:{line.offset}", line=line.offset, chip=line.chip))
    return Board(id="generic", name="This system", compatible=(), chip="", pins=tuple(pins), tested=False)


def _names(file: Path) -> set[str]:
    try:
        return {name.decode("ascii", "replace") for name in file.read_bytes().split(b"\0") if name}
    except OSError:
        return set()


def _words(file: Path) -> list[int]:
    """A device tree property that is a list of numbers."""
    try:
        data = file.read_bytes()
    except OSError:
        return []
    return list(struct.unpack(f">{len(data) // 4}I", data[: len(data) // 4 * 4]))


@contextlib.contextmanager
def _said(name: str) -> Iterator[None]:
    """What the system says goes wrong with a pin in use, as something a user can read."""
    try:
        yield
    except PinError:
        raise
    except OSError as error:
        raise PinError(f"{name} couldn't be used: {error.strerror or error}") from None
