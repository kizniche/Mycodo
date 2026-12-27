"""Pins: the lines of the system's GPIO chips, and PWM through the kernel.

A pin is named as its board names it (mycodo.boards), or, on a system no board file describes,
as the kernel names the line. One device has a pin at a time: a second is told who has it.

Lines go through libgpiod's own Python bindings (``gpiod``, Linux only, imported when first
used). PWM goes through /sys/class/pwm, where the hardware PWM and the kernel's software PWM
(pwm-gpio, on any pin) look the same. Both need a line in the firmware's config.txt before the
kernel has them: what a pin is missing is said with that line.

A pin the hardware PWM comes out of is PWM's and nothing else's: taking it as a plain pin would
switch its function away from the PWM until the system is restarted, with nothing saying so.
"""

import contextlib
import math
import struct
import threading
import time
from collections.abc import Callable, Iterator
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
# Seconds a wait for edges lasts at most before it looks whether the device is stopping
EDGE_WAIT = 0.2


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
    # The kernel's count of the line's edges since it was asked for. One that's missing between two
    # edges was lost: the kernel keeps only so many between two reads.
    count: int = 0


class Line(Protocol):
    """A line this process holds."""

    def set(self, on: bool) -> None: ...

    def get(self) -> bool: ...

    def edges(self, timeout: float | None) -> list[tuple[bool, int, int]]:
        """The edges since the last call as (rising, nanoseconds, count), waiting up to ``timeout`` for a first."""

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
        on: bool | None = False,
        pull: str | None = None,
        debounce: float | None = None,
        edges: bool = False,
    ) -> Line:
        """Take a line. For an output, ``on`` None leaves it as it is where it's an output already
        (and off where it isn't), so taking it doesn't switch what's connected."""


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
        on: bool | None = False,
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
            if on is None:
                on = self._on_now(path, offset, active_low)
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
            # Enough for a burst between two reads
            event_buffer_size=1024 if edges else None,
        )
        return _LinuxLine(request, offset)

    @staticmethod
    def _on_now(path: Path, offset: int, active_low: bool) -> bool:
        """Whether a line that's an output now is on. False for one that isn't an output: its level
        is its resistor's, not something that was switched."""
        import gpiod
        from gpiod.line import Direction, Value

        # Looked at as it is: its direction and level aren't changed by this
        looked = gpiod.request_lines(
            str(path), consumer=CONSUMER, config={offset: gpiod.LineSettings(active_low=active_low)}
        )
        try:
            # Its direction is read while it's held: before that the kernel's list says what the line
            # was when it was last asked for, and a pin changed by another program isn't that
            with gpiod.Chip(str(path)) as chip:
                if chip.get_line_info(offset).direction != Direction.OUTPUT:
                    return False
            return bool(looked.get_value(offset) == Value.ACTIVE)
        finally:
            looked.release()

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
    """A line libgpiod has open. One thread at a time: letting go of it frees its memory, also under a
    thread that's reading it."""

    def __init__(self, request: Any, offset: int) -> None:
        self._request, self._offset = request, offset
        self._lock = threading.Lock()

    def set(self, on: bool) -> None:
        from gpiod.line import Value

        with self._lock:
            self._request.set_value(self._offset, Value.ACTIVE if on else Value.INACTIVE)

    def get(self) -> bool:
        from gpiod.line import Value

        with self._lock:
            return bool(self._request.get_value(self._offset) == Value.ACTIVE)

    def edges(self, timeout: float | None) -> list[tuple[bool, int, int]]:
        from gpiod import EdgeEvent

        if not self._request.wait_edge_events(timeout):
            return []
        with self._lock:
            # Once more: another thread may have taken them, and reading would wait for the next
            if not self._request.wait_edge_events(0):
                return []
            return [
                (event.event_type == EdgeEvent.Type.RISING_EDGE, event.timestamp_ns, event.line_seqno)
                for event in self._request.read_edge_events()
            ]

    def close(self) -> None:
        with self._lock:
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
    # pin of the hardware PWM, "software" for every other. A pin PWM is set up for is PWM's only.
    pwm: str | None = None
    pwm_possible: str = "software"


EDGES_ON_THE_LOOP = (
    "edges() with a wait is for a plain def method: it would hold up every other device from an "
    "async def one. There: edges(0), and await asyncio.sleep() between"
)


class _Handle:
    """What a module holds of a pin. Once it's closed it does nothing more: the pin may be another device's."""

    def __init__(self, name: str, close: Callable[[], None]) -> None:
        self.name = name
        self._close = close
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._close()

    @property
    def closed(self) -> bool:
        return self._closed

    def _open(self) -> None:
        if self._closed:
            raise PinError(f"{self.name} was let go of, and can't be used through this any more")


class OutputPin(_Handle):
    """A pin a module switches: ``self.bus.output_pin()``."""

    def __init__(self, name: str, line: Line, close: Callable[[], None]) -> None:
        super().__init__(name, close)
        self._line = line

    def on(self) -> None:
        self.set(True)

    def off(self) -> None:
        self.set(False)

    def set(self, on: bool) -> None:
        self._open()
        with _said(self.name):
            self._line.set(bool(on))

    @property
    def value(self) -> bool:
        """Whether it's on, as the pin itself says."""
        self._open()
        with _said(self.name):
            return self._line.get()


class InputPin(_Handle):
    """A pin a module reads: ``self.bus.input_pin()``."""

    def __init__(
        self,
        name: str,
        line: Line,
        close: Callable[[], None],
        watched: bool = False,
        stopping: Callable[[], bool] | None = None,
        on_the_loop: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(name, close)
        self._line, self._watched, self._stopping, self._on_the_loop = line, watched, stopping, on_the_loop

    def read(self) -> bool:
        self._open()
        with _said(self.name):
            return self._line.get()

    def edges(self, timeout: float | None = None) -> list[Edge]:
        """The changes of level since the last call, the oldest first, waiting up to ``timeout``
        seconds for a first one: without a time, until there is one or the device is stopping.
        Each has the kernel's own time, so how long a module takes to ask doesn't change what it
        measures. Returns nothing when the device is stopping."""
        self._open()
        if not self._watched:
            raise PinError(f"{self.name} wasn't asked for with edges=True, so its edges aren't kept")
        if (timeout is None or timeout > 0) and self._on_the_loop is not None and self._on_the_loop():
            raise PinError(EDGES_ON_THE_LOOP)
        until = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            # In pieces, so a wait for a switch nobody presses ends when the device is stopped
            piece = EDGE_WAIT if until is None else min(EDGE_WAIT, max(0.0, until - time.monotonic()))
            try:
                with _said(self.name):
                    found = self._line.edges(piece)
            except PinError:
                if self._closed:
                    # Let go of while it waited: there's nothing more to wait for
                    return []
                raise
            if found:
                return [Edge(rising, nanoseconds / 1e9, count) for rising, nanoseconds, count in found]
            if self._closed or (self._stopping is not None and self._stopping()):
                return []
            if until is not None and time.monotonic() >= until:
                return []


class PwmPin(_Handle):
    """A pin whose share of the time on is set: ``self.bus.pwm()``."""

    def __init__(self, name: str, directory: Path, kind: str, close: Callable[[], None]) -> None:
        """
        :param directory: the channel's folder in /sys/class/pwm, which exists and can be written
        """
        super().__init__(name, close)
        self.kind = kind
        self._directory = directory
        self.duty, self.frequency = 0.0, 0.0

    def set(self, duty: float, frequency: float | None = None) -> None:
        """
        :param duty: the share of the time on, 0 to 100
        :param frequency: cycles per second. The one it has when left out.
        """
        self._open()
        if isinstance(duty, bool) or not isinstance(duty, int | float) or not 0 <= duty <= 100:
            raise PinError(f"A duty cycle is from 0 to 100, not {duty}")
        frequency = frequency if frequency is not None else self.frequency
        if isinstance(frequency, bool) or not isinstance(frequency, int | float):
            raise PinError(f"A frequency is a number of cycles per second, not {frequency!r}")
        if not frequency or not math.isfinite(frequency) or frequency <= 0:
            raise PinError("PWM needs a frequency above 0")
        period = max(1, round(1e9 / frequency))
        on_for = round(period * duty / 100)
        if (0 < duty < 100) and on_for in (0, period):
            # A cycle this short has no room for the share asked for: it would be all off or all on
            raise PinError(f"{self.name} can't do {duty:g} % at {frequency:g} Hz: a cycle is only {period} ns")
        with _said(self.name):
            if period != self._number("period"):
                # The time on can't be longer than a cycle, also not for a moment
                self._write("duty_cycle", 0)
                self._write("period", period)
            self._write("duty_cycle", on_for)
            if self._number("enable") != 1:
                self._write("enable", 1)
        self.duty, self.frequency = float(duty), float(frequency)

    def off(self) -> None:
        if self.frequency:
            self.set(0)

    def close(self) -> None:
        """Lets go of the pin, which stays as it was last set: Mycodo switches a channel to its
        shutdown state before this, and what's on the pin shouldn't jump after it."""
        super().close()

    def _number(self, name: str) -> int:
        return int((self._directory / name).read_text().strip() or 0)

    def _write(self, name: str, value: int) -> None:
        (self._directory / name).write_text(str(value))


class _Hold:
    """One device having one pin. The handle it was given is what frees the pin again."""

    def __init__(self, owner: tuple[str, str]) -> None:
        self.owner = owner
        self.handle: _Handle | None = None
        # The device's module ended: the pin stays as it is until the device asks for it again
        self.left = False
        # The PWM chip and channel, for a pin taken with PWM: two pins can be one channel
        self.channel: tuple[Path, int] | None = None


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
        # Who has each pin, by the pin's name
        self._held: dict[str, _Hold] = {}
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
            held = {name: hold.owner for name, hold in self._held.items()}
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

    def output(self, name: str, owner: tuple[str, str], active_low: bool = False, on: bool | None = None) -> OutputPin:
        """A pin to switch, for one device.

        :param owner: the device's ID and what it's called, which whoever asks for the pin next is told
        :param active_low: True for something that's on while the pin is low, as many relay boards are
        :param on: what it starts as. None leaves it as it is where it's an output already, and off
            where it isn't: what's connected isn't switched by Mycodo taking the pin.
        """
        pin, hold = self._take(name, owner)
        try:
            self._not_pwms(pin)
            line = self._request(pin, output=True, active_low=active_low, on=on)
        except BaseException:
            self._let_go(pin.name, hold)
            raise
        handle = OutputPin(pin.name, line, lambda: self._closed(pin.name, hold, line))
        hold.handle = handle
        return handle

    def input(
        self,
        name: str,
        owner: tuple[str, str],
        pull: str | None = None,
        debounce: float | None = None,
        active_low: bool = False,
        edges: bool = False,
        stopping: Callable[[], bool] | None = None,
        on_the_loop: Callable[[], bool] | None = None,
    ) -> InputPin:
        """A pin to read, for one device.

        :param pull: "up", "down" or "none" for the pin's own resistor, or None to leave it as it is
        :param debounce: seconds a level has to last to count, for a switch that bounces
        :param edges: True to have the kernel keep the pin's changes of level, for ``edges()``
        :param stopping: says whether the device is being stopped: a wait for edges ends then
        :param on_the_loop: says whether it's asked from the daemon's loop, where a wait isn't allowed
        """
        if pull not in (None, "up", "down", "none"):
            raise PinError(f'A pull is "up", "down" or "none", not {pull!r}')
        if debounce is not None and (
            isinstance(debounce, bool)
            or not isinstance(debounce, int | float)
            or not math.isfinite(debounce)
            or debounce < 0
        ):
            raise PinError(f"A debounce is a number of seconds, 0 or more, not {debounce!r}")
        pin, hold = self._take(name, owner)
        try:
            self._not_pwms(pin)
            line = self._request(pin, output=False, active_low=active_low, pull=pull, debounce=debounce, edges=edges)
        except BaseException:
            self._let_go(pin.name, hold)
            raise
        handle = InputPin(pin.name, line, lambda: self._closed(pin.name, hold, line), edges, stopping, on_the_loop)
        hold.handle = handle
        return handle

    def pwm(self, name: str, owner: tuple[str, str]) -> PwmPin:
        """A pin whose share of the time on is set, for one device. Raises PwmNotSetUp, which says
        what the system needs, when the kernel has no PWM for this pin."""
        pin, hold = self._take(name, owner)
        try:
            found = find_pwm(pin, self.board, self._sys, self._root)
            if found is None:
                raise PwmNotSetUp(pin.name, pwm_line(pin, self.board))
            chip, channel, kind = found
            with self._lock:
                same = next(
                    (
                        (other, held)
                        for other, held in self._held.items()
                        if held.channel == (chip, channel) and held is not hold
                    ),
                    None,
                )
                if same is not None:
                    # Two pins the firmware's settings give to one channel
                    raise PinInUse(
                        f"{pin.name} and {same[0]} are one PWM channel, which {same[1].owner[1]} has: "
                        "what's set on one is on both"
                    )
                hold.channel = (chip, channel)
            directory = _exported(chip, channel, pin.name)
        except BaseException:
            self._let_go(pin.name, hold)
            raise
        handle = PwmPin(pin.name, directory, kind, lambda: self._let_go(pin.name, hold))
        hold.handle = handle
        return handle

    def leave(self, device_id: str) -> None:
        """A device's module ended, and is started again: its pins stay as they are, and nobody else's."""
        with self._lock:
            for hold in self._held.values():
                if hold.owner[0] == device_id and hold.handle is not None:
                    hold.left = True

    def release(self, device_id: str) -> None:
        """A device has stopped: what it still holds is let go of."""
        with self._lock:
            left = [hold for hold in self._held.values() if hold.owner[0] == device_id]
        for hold in left:
            if hold.handle is not None:
                with contextlib.suppress(Exception):
                    hold.handle.close()

    def _lines(self) -> list[LineInfo]:
        try:
            return self._chips.lines()
        except ImportError:
            # Not a system with libgpiod's bindings (they're for Linux): one without pins
            return []

    def _take(self, name: str, owner: tuple[str, str]) -> tuple[Pin, _Hold]:
        board = self.board
        pin = board.pin(str(name))
        if pin is None:
            if not board.pins:
                raise NoSuchPin(f"This system has no pins Mycodo can use, so there's no {name}")
            raise NoSuchPin(f"{board.name} has no pin called {name}")
        if pin.reserved:
            raise PinInUse(f"{pin.name} is the system's ({pin.also}) and can't be used")
        hold = _Hold(owner)
        with self._lock:
            holder = self._held.get(pin.name)
            if holder is not None and holder.owner[0] != owner[0]:
                raise PinInUse(f"{pin.name} is used by {holder.owner[1]}: one device has a pin at a time")
            if holder is not None and not holder.left:
                raise PinInUse(f"{pin.name} is taken twice by {owner[1]}: a device asks for a pin once")
            self._held[pin.name] = hold
        if holder is not None and holder.handle is not None:
            # The line is let go of for a moment, as when a device is started again
            with contextlib.suppress(Exception):
                holder.handle.close()
        return pin, hold

    def _let_go(self, name: str, hold: _Hold) -> None:
        """Free a pin, if this is still what has it: a handle closed late doesn't free the next one's."""
        with self._lock:
            if self._held.get(name) is hold:
                del self._held[name]

    def _closed(self, name: str, hold: _Hold, line: Line) -> None:
        try:
            line.close()
        finally:
            self._let_go(name, hold)

    def _not_pwms(self, pin: Pin) -> None:
        """Refuse a pin the hardware PWM comes out of: as a plain pin it would stop being the PWM's
        until the system is restarted."""
        found = find_pwm(pin, self.board, self._sys, self._root)
        if found is not None and found[2] == "hardware":
            raise PinInUse(
                f"{pin.name} is set up for hardware PWM (the line {pwm_line(pin, self.board)} in the firmware's "
                "config.txt) and is only used with PWM: take that line out and restart the system to use it otherwise"
            )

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
                if holder.startswith("pwm_gpio"):
                    raise PinInUse(
                        f"{pin.name} is set up for software PWM and is only used with PWM: take its line out of "
                        "the firmware's config.txt and restart the system to use it otherwise"
                    ) from None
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
    # On a system no board file describes, a line is known by its number only where there's one chip
    one_chip = not pin.chip or len({one.chip for one in board.pins}) == 1
    for chip in sorted((sys / "class/pwm").glob("pwmchip*")):
        node = chip / "device/of_node"
        said = _names(node / "compatible")
        if SOFTWARE_PWM in said:
            # gpios = <the GPIO chip, the line, flags>
            wired = _words(node / "gpios")
            mine = _words(root / board.gpio_node / "phandle") if board.gpio_node else []
            if mine and wired[:1] != mine:
                # On another GPIO chip's line of the same number: an expander's
                continue
            if len(wired) >= 2 and wired[1] == pin.line and one_chip:
                return chip, 0, "software"
        elif pin.pwm_channel is not None and board.pwm_compatible in said:
            # A system can have two controllers of one kind: the board's is the one at its address
            if board.pwm_reg is not None and _words(node / "reg")[:1] != [board.pwm_reg]:
                continue
            routed = _words(root / board.pwm_routed) if board.pwm_routed else []
            if pin.line in routed:
                return chip, pin.pwm_channel, "hardware"
    return None


def pwm_line(pin: Pin, board: Board) -> str | None:
    """The line the firmware's config.txt needs for PWM on a pin. None where the system isn't one
    whose firmware Mycodo knows: a board without a file."""
    if board.id == "generic":
        return None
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
    except Exception as error:
        # libgpiod's own word for a line that was let go of under whoever was using it
        if type(error).__name__ in ("RequestReleasedError", "ChipClosedError"):
            raise PinError(f"{name} was let go of, and can't be used through this any more") from None
        raise
