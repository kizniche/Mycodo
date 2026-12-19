"""I2C on Linux: devices on ``/dev/i2c-N``, one lock per bus, and which bus is which.

A bus has a number, and for most buses the number is fixed: the system's device tree gives the
buses on the board theirs, and a software bus can be given one. A USB adapter or a multiplexer's
channel gets the next free number when it appears, which can be another one after a restart. So
a bus is also known by where it is in the system (``identity()``), which doesn't change.
"""

import contextlib
import errno
import os
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

from mycodo.module.hardware import Bytes, I2CError, NoAnswer

SYS = Path("/sys")
DEV = Path("/dev")
_BUS = re.compile(r"i2c-(\d+)")
# What the kernel's bus drivers say when no device acknowledges its address. The second is
# "remote I/O error", which only Linux has a name for.
_NO_ANSWER = {errno.ENXIO, getattr(errno, "EREMOTEIO", 121)}


def buses(sys: Path = SYS) -> list[int]:
    """The numbers of the I2C buses this system has."""
    found = []
    with contextlib.suppress(OSError):
        for entry in (sys / "bus/i2c/devices").iterdir():
            match = _BUS.fullmatch(entry.name)
            if match:
                found.append(int(match.group(1)))
    return sorted(found)


def identity(bus: int, sys: Path = SYS) -> str | None:
    """Where a bus is in the system, which stays the same when its number doesn't. None when there's no such bus.

    ``platform/soc/fe804000.i2c`` for a bus on the board, the USB port's path for an adapter,
    and the parent bus with the channel for a multiplexer's channel.
    """
    entry = sys / "bus/i2c/devices" / f"i2c-{bus}"
    try:
        real = entry.resolve(strict=True)
    except OSError:
        return None
    try:
        parts = list(real.relative_to((sys / "devices").resolve()).parts)
    except ValueError:
        parts = list(real.parts)
    parts.pop()
    if parts and _BUS.fullmatch(parts[-1]):
        # A channel of a multiplexer: its parent bus has a number too, so it's named by what
        # the parent is, and the channel by what the kernel calls it
        parent = identity(int(parts[-1][4:]), sys)
        name = ""
        with contextlib.suppress(OSError):
            name = (entry / "name").read_text(encoding="utf-8").strip()
        channel = re.search(r"chan_id (\d+)", name)
        return f"{parent}/channel {channel.group(1) if channel else name}"
    return "/".join(parts)


class Transport(Protocol):
    """One open bus: what actually moves the bytes."""

    def transfer(self, address: int, write: bytes, read: int) -> bytes:
        """Write, then read, as one transfer. Either part can be empty."""

    def close(self) -> None: ...


class LinuxBus:
    """A bus opened through the kernel's i2c-dev (``/dev/i2c-N``)."""

    def __init__(self, bus: int, dev: Path = DEV) -> None:
        # Imported here: it needs Linux, and Mycodo is also developed elsewhere
        from smbus2 import SMBus

        self._bus = SMBus(str(dev / f"i2c-{bus}"))

    def transfer(self, address: int, write: bytes, read: int) -> bytes:
        from smbus2 import i2c_msg

        messages = []
        if write:
            messages.append(i2c_msg.write(address, write))
        answer = None
        if read:
            answer = i2c_msg.read(address, read)
            messages.append(answer)
        self._bus.i2c_rdwr(*messages)
        return bytes(answer) if answer is not None else b""

    def close(self) -> None:
        self._bus.close()


class Buses:
    """The buses of the system, shared by every device: one lock for each, so two devices on a bus take turns."""

    def __init__(self, sys: Path = SYS, dev: Path = DEV) -> None:
        self.sys, self.dev = sys, dev
        self._locks: dict[int, threading.RLock] = {}
        self._guard = threading.Lock()

    def lock(self, bus: int) -> threading.RLock:
        with self._guard:
            return self._locks.setdefault(bus, threading.RLock())

    def open(self, bus: int) -> Transport:
        """Open a bus. Raises I2CError saying what's in the way."""
        try:
            return LinuxBus(bus, self.dev)
        except FileNotFoundError:
            raise I2CError(f"There's no I2C bus {bus} on this system. {self.describe()}") from None
        except PermissionError:
            raise I2CError(
                f"Mycodo isn't allowed to use I2C bus {bus} ({self.dev}/i2c-{bus}): "
                "the mycodo user has to be in the i2c group"
            ) from None
        except (OSError, ImportError) as error:
            raise I2CError(f"I2C bus {bus} can't be opened: {error}") from None

    def describe(self) -> str:
        found = buses(self.sys)
        return f"Its buses: {', '.join(str(bus) for bus in found)}" if found else "It has no I2C bus switched on"


class Device:
    """One device on a bus: what ``self.bus.i2c()`` gives a module."""

    def __init__(self, transport: Transport, lock: threading.RLock, bus: int, address: int, system: Buses) -> None:
        self.bus, self.address = bus, address
        self._transport = transport
        self._lock = lock
        self._system = system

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
        with self._lock:
            yield

    def close(self) -> None:
        self._transport.close()

    def _transfer(self, write: bytes, read: int) -> bytes:
        where = f"0x{self.address:02x} on I2C bus {self.bus}"
        with self._lock:
            try:
                return self._transport.transfer(self.address, write, read)
            except OSError as error:
                if error.errno in _NO_ANSWER:
                    raise NoAnswer(
                        f"Nothing answers at {where}. Check the device's power and wiring, its address, "
                        f"and that it's on this bus. {self._system.describe()}"
                    ) from None
                if error.errno == errno.ETIMEDOUT:
                    raise I2CError(
                        f"I2C bus {self.bus} didn't respond in time: a line of the bus is held, or its pins "
                        "aren't set up for I2C"
                    ) from None
                # Some bus drivers say only this much, also when it's a device that isn't there
                raise I2CError(
                    f"Talking to {where} failed ({os.strerror(error.errno or 0) or error}). "
                    "Check the device's power and wiring, and that it's on this bus"
                ) from None
