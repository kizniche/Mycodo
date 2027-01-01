"""Serial ports on Linux: the computer's own (``/dev/serial0``) and those of USB adapters (``/dev/ttyUSB0``).

One device has a port at a time, and it's kept open while that device is active. A port that went away, such as an
adapter that was unplugged, is opened again the next time it's used.
"""

import contextlib
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from mycodo.module.hardware import Bytes, UartError

# What a port raises that doesn't work. termios has an error of its own, which is no OSError, and is there on Linux
FAILS: tuple[type[Exception], ...] = (OSError,)
with contextlib.suppress(ImportError):
    import termios

    FAILS = (OSError, termios.error)
# It also refuses a baud rate that there isn't
CANT_OPEN: tuple[type[Exception], ...] = (*FAILS, ValueError)

DEV = Path("/dev")
# The names a port is offered by. The first ones stay the same when adapters are plugged in another order
_NAMES = ("serial/by-id/*", "serial[0-9]", "ttyAMA*", "ttyUSB*", "ttyACM*")
# Seconds of one wait, after which it's looked whether the port was let go of
STEP = 0.2
WRITE_TIMEOUT = 5.0
# Bytes of an answer that has no end
MOST = 65536


def ports(dev: Path = DEV) -> list[str]:
    """The serial ports there are, each of them once."""
    found: dict[Path, str] = {}
    with contextlib.suppress(OSError):
        for name in _NAMES:
            for path in sorted(dev.glob(name)):
                found.setdefault(path.resolve(), path.as_posix())
    return list(found.values())


class Port:
    """One serial port, for one device."""

    def __init__(self, device: str, baud: int) -> None:
        self.device, self.baud = device, baud
        self.closed = False
        self._port: Any = None
        # Between what uses it and close(), which ends a wait that's going on
        self._turn = threading.RLock()
        self._waiting = b""

    def write(self, data: Bytes) -> None:
        self._do(lambda port: port.write(bytes(data)))

    def read(self, count: int, timeout: float = 1.0) -> bytes:
        return self._read(lambda: len(self._waiting) >= count, lambda: count, timeout)

    def read_until(self, end: Bytes = b"\n", timeout: float = 1.0) -> bytes:
        ending = bytes(end)
        return self._read(
            lambda: ending in self._waiting, lambda: self._waiting.index(ending) + len(ending), timeout, whole=True
        )

    def clear(self) -> None:
        self._waiting = b""
        self._do(lambda port: port.reset_input_buffer())

    def open(self) -> None:
        """Open it, if it isn't. Raises UartError with what to do about it."""
        with self._turn:
            self._open()

    def _open(self) -> None:
        if self.closed:
            raise UartError("The serial port was let go of, and can't be used through this any more")
        if self._port is not None:
            return
        import serial

        try:
            self._port = serial.Serial(
                self.device, self.baud, timeout=STEP, write_timeout=WRITE_TIMEOUT, exclusive=True
            )
        except CANT_OPEN as error:
            # pyserial's own error is an OSError
            raise UartError(self._why(error)) from None
        self._waiting = b""

    def close(self) -> None:
        """Let go of it. A read that's waiting ends, and whoever uses it just now lets go of it when they're done:
        this is called from the daemon's loop, which can't wait for a port."""
        self.closed = True
        if self._turn.acquire(blocking=False):
            try:
                self._let_go()
            finally:
                self._turn.release()

    def _let_go(self) -> None:
        port, self._port = self._port, None
        if port is not None:
            with contextlib.suppress(*FAILS):
                port.close()

    def _read(
        self, enough: Callable[[], bool], length: Callable[[], int], timeout: float, whole: bool = False
    ) -> bytes:
        """What came, once it's enough. With less after the timeout, what there is, or nothing if only all of it
        counts: the rest may still be coming, and is kept with it."""
        until = time.monotonic() + timeout
        while not enough():
            left = until - time.monotonic()
            if left <= 0 or self.closed or len(self._waiting) >= MOST:
                break
            self._waiting += self._do(partial(self._next, left))
        count = len(self._waiting)
        if enough():
            count = length()
        elif whole and count < MOST:
            count = 0
        given, self._waiting = self._waiting[:count], self._waiting[count:]
        return given

    @staticmethod
    def _next(left: float, port: Any) -> bytes:
        port.timeout = min(STEP, left)
        # One byte is waited for, and what came with it is taken along
        came: bytes = port.read(max(1, port.in_waiting))
        return came

    def _do(self, what: Callable[[Any], Any]) -> Any:
        try:
            with self._turn:
                self._open()
                try:
                    return what(self._port)
                except FAILS as error:
                    # An adapter that was unplugged. It's opened again the next time
                    self._let_go()
                    raise UartError(f"The serial port {self.device} stopped working: {error}") from None
        finally:
            if self.closed:
                self.close()

    def _why(self, error: Exception) -> str:
        if not Path(self.device).exists():
            there = ", ".join(ports())
            return f"There's no serial port {self.device}. " + (
                f"There are: {there}"
                if there
                else "This computer shows none. A Raspberry Pi's own is turned on with raspi-config"
            )
        if isinstance(error, PermissionError) or "Permission" in str(error):
            return (
                f"Mycodo isn't allowed to use the serial port {self.device}. On a Raspberry Pi, turn the login shell "
                "over serial off with raspi-config, and leave the serial port itself on"
            )
        if "lock" in str(error):
            return f"Another device of Mycodo's or another program uses the serial port {self.device}"
        return f"The serial port {self.device} can't be opened: {error}"
