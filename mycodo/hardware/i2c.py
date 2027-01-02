"""I2C on Linux: devices on ``/dev/i2c-N``, one lock per bus, and which bus is which.

A bus has a number, and for most buses the number is fixed: the system's device tree gives the
buses on the board theirs, and a software bus can be given one. A USB adapter or a multiplexer's
channel gets the next free number when it appears, which can be another one after a restart. So
a bus is also known by where it is in the system (``identity()``), which doesn't change.

A bus is opened for each transfer and closed again. That costs next to nothing, and a bus that
isn't held open can be unplugged or switched off without the system waiting for Mycodo.
"""

import contextlib
import errno
import os
import re
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mycodo.module.base import ModuleError
from mycodo.module.hardware import Bytes, I2CError, NoAnswer

SYS = Path("/sys")
DEV = Path("/dev")
_BUS = re.compile(r"i2c-(\d+)")
# What the kernel's bus drivers say when no device acknowledges its address. The second is
# "remote I/O error", which only Linux has a name for.
_NO_ANSWER = {errno.ENXIO, getattr(errno, "EREMOTEIO", 121)}
# What an adapter says that can't send just an address
_CANT_ASK = {errno.EOPNOTSUPP, errno.EINVAL}
# The addresses devices have, and those asked by reading a byte rather than by the address alone,
# which some memory chips take for a write: both as i2cdetect has them (i2c-tools)
ADDRESSES = range(0x08, 0x78)
READ_TO_ASK = frozenset((*range(0x30, 0x38), *range(0x50, 0x60)))
# Parts of a device's path that count up as devices are found, so they differ from one start
# to the next: the number at the end of a USB HID device (0003:04D8:00DD.0001), and of a
# device the kernel numbers itself (dln2-i2c.1.auto)
_HID = re.compile(r"^([0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4})\.[0-9A-Fa-f]{4}$")
_AUTO = re.compile(r"^(.+)\.(\d+)\.auto$")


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

    ``platform/soc/fe804000.i2c`` for a bus on the board and the USB port's path for an adapter.
    A multiplexer's channel is its parent bus, the multiplexer chip's address and the channel.

    What this returns is saved with a device's options. Changing how a bus is written here
    makes every saved one of that kind stop matching, and those devices are refused until their
    options are saved again.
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
        # A channel of a multiplexer. Its parent bus has a number too, so it's named by what
        # the parent is. Two chips on one bus have channels with the same numbers, so the chip
        # is named as well, by its address on the parent bus.
        parent = identity(int(parts[-1][4:]), sys)
        name = ""
        with contextlib.suppress(OSError):
            name = (entry / "name").read_text(encoding="utf-8").strip()
        channel = re.search(r"chan_id (\d+)", name)
        chip = ""
        with contextlib.suppress(OSError):
            # A link to the chip, named <parent's number>-<address>: 1-0070
            chip = os.readlink(entry / "mux_device").rsplit("/", 1)[-1].rsplit("-", 1)[-1]
        which = f"channel {channel.group(1) if channel else name}"
        return f"{parent}/multiplexer {chip} {which}" if chip else f"{parent}/{which}"
    stable = []
    folder = sys / "devices"
    for part in parts:
        numbered = _AUTO.fullmatch(part)
        if numbered:
            # Not its number, which counts up over the whole system, but which one it is among
            # the ones like it beside it: two of them stay two
            alike = []
            with contextlib.suppress(OSError):
                alike = sorted(
                    int(found.group(2))
                    for found in map(_AUTO.fullmatch, (entry.name for entry in folder.iterdir()))
                    if found and found.group(1) == numbered.group(1)
                )
            number = int(numbered.group(2))
            stable.append(f"{numbered.group(1)}.auto{alike.index(number) if number in alike else 0}")
        else:
            stable.append(_HID.sub(r"\1", part))
        folder = folder / part
    return "/".join(stable)


def for_hdmi(bus: int, sys: Path = SYS) -> bool:
    """Whether a bus is an HDMI port's own, which asks a monitor what it is and isn't for sensors."""
    try:
        made_for = (sys / "bus/i2c/devices" / f"i2c-{bus}" / "of_node" / "compatible").read_bytes()
    except OSError:
        return False
    return b"hdmi" in made_for


def what(bus: int, sys: Path = SYS) -> str:
    """A bus in words a person can pick it by, beside its number. Empty when there are none.

    For a page only: nothing is matched against this, so its wording can change.
    """
    found = identity(bus, sys)
    if found is None:
        return ""
    chip = re.search(r"/multiplexer ([0-9a-f]+) channel (\S+)$", found)
    if chip:
        return f"channel {chip.group(2)} of the multiplexer at 0x{chip.group(1)[-2:]}"
    channel = re.search(r"/channel (\S+)$", found)
    if channel:
        return f"channel {channel.group(1)} of a bus the board switches"
    parts = found.split("/")
    if any(re.fullmatch(r"usb\d+", part) for part in parts):
        return "a USB adapter"
    entry = sys / "bus/i2c/devices" / f"i2c-{bus}"
    driver = ""
    with contextlib.suppress(OSError):
        # The bus is a folder in its device's folder, which links to the driver that runs it
        driver = os.path.basename(os.readlink(entry.resolve().parent / "driver"))
    if driver == "i2c-gpio":
        return "software I2C on GPIO pins"
    if for_hdmi(bus, sys):
        return "an HDMI port's own bus, not for sensors"
    if re.fullmatch(r"platform/soc/[0-9a-f]*804000\.i2c", found):
        # The Raspberry Pi's I2C bus for sensors, on every model up to the 4
        return "pins 3 and 5 of the 40-pin header"
    return "on the board" if parts[0] == "platform" else ""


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
        if write or not read:
            # With nothing to write and nothing to read, only the address is sent: the usual
            # way to ask whether a device is there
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

    def link(self, bus: int) -> str | None:
        """Where a bus's entry points, or None when there's no such bus: one quick look that
        says whether the number still means the same bus.

        For a multiplexer's channel, also where its chip is: two chips on one bus have
        channels whose entries read the same once their numbers have swapped.
        """
        entry = self.sys / "bus/i2c/devices" / f"i2c-{bus}"
        try:
            link = os.readlink(entry)
        except OSError:
            return None
        with contextlib.suppress(OSError):
            link += " on " + os.readlink(entry / "mux_device")
        return link

    def locate(self, bus: int, path: str | None) -> int:
        """The number a bus has now: the one it was saved with, or another when it has moved.

        ``path`` is what the bus is, as the option holds it. Without one, the number is all
        there is to go by. A number that has come to mean another bus isn't used: that would
        read some other sensor without saying so.
        """
        now = identity(bus, self.sys)
        if path is None or path == now:
            return bus
        for other in buses(self.sys):
            if identity(other, self.sys) == path:
                return other
        if now is None:
            raise I2CError(
                f"The I2C bus this device was set up on isn't there: it was bus {bus} ({path}). {self.describe()}"
            )
        raise I2CError(
            f"I2C bus {bus} isn't the bus this device was set up on any more: that was {path}, "
            f"and bus {bus} is {now} now. If the device is on this bus, save its options again"
        )


@dataclass(frozen=True)
class Answers:
    """What answers on a bus."""

    # The number the bus has now
    bus: int
    # The addresses that answered
    found: tuple[int, ...]
    # Addresses a driver of the system has, with its name: those aren't asked
    drivers: dict[int, str]
    # Addresses this bus's adapter can't ask safely
    unasked: tuple[int, ...] = ()
    # Addresses that weren't asked because something of Mycodo's is using them
    in_use: tuple[int, ...] = ()
    # Every address answers, also those that are read: nothing does, and the data line is held low
    held_low: bool = False


def ask(system: Buses, bus: int, path: str | None = None, in_use: Iterable[tuple[int, int]] = ()) -> Answers:
    """Ask every address of a bus whether anything is there, as i2cdetect does: with its address and
    nothing after it, or by reading a byte where memory chips are, which a write could change.

    :param path: what the bus is, as an option holds it, so it's found under another number
    :param in_use: the bus and address of what's being read now. Those aren't asked: many sensors measure
        between a command and a read, and lose the measurement when their address is sent in between.
    """
    number = system.locate(bus, path)
    busy = {address for on, address in in_use if on == number}
    drivers = {}
    for entry in (system.sys / "bus/i2c/devices").glob(f"{number}-*"):
        with contextlib.suppress(OSError, ValueError):
            drivers[int(entry.name.split("-")[1], 16)] = os.path.basename(os.readlink(entry / "driver"))
    asked = [address for address in ADDRESSES if address not in drivers and address not in busy]
    found, unasked = [], []
    with system.lock(number):
        opened = system.open(number)
        try:
            for address in asked:
                try:
                    opened.transfer(address, b"", 1 if address in READ_TO_ASK else 0)
                except OSError as error:
                    if error.errno == errno.ETIMEDOUT:
                        # Each of the others would take as long to say the same
                        raise I2CError(
                            f"I2C bus {number} didn't respond in time: a line of the bus is held, or its pins "
                            "aren't set up for I2C"
                        ) from None
                    if error.errno in _CANT_ASK:
                        unasked.append(address)
                else:
                    found.append(address)
        finally:
            with contextlib.suppress(OSError):
                opened.close()
    by_address = [address for address in asked if address not in READ_TO_ASK]
    held_low = found == asked
    if not held_low and set(by_address) <= set(found):
        # An adapter that says yes to every address sent alone (the Raspberry Pi's HDMI ports' do) and
        # not to every read: its yes says nothing
        found = [address for address in found if address in READ_TO_ASK]
        unasked = sorted({*unasked, *by_address})
    return Answers(number, tuple(found), drivers, tuple(unasked), tuple(sorted(busy)), held_low)


class Device:
    """One device on a bus: what ``self.bus.i2c()`` gives a module."""

    def __init__(
        self,
        system: Buses,
        bus: int,
        address: int,
        path: str | None = None,
        on_the_loop: Callable[[], bool] | None = None,
        moved: Callable[[int, int, str], None] | None = None,
    ) -> None:
        """
        :param bus: the bus's number, as the option has it
        :param path: what the bus is, as the option has it: the bus is found by this when its number changes
        :param on_the_loop: says whether the caller is on the daemon's loop, where waiting for a bus isn't allowed
        :param moved: told the number in the option, the number the bus has now, and what the bus is,
            each time the bus is found under another number
        """
        # The number the bus has now, which is the option's until the bus is found elsewhere
        self.bus, self.address = bus, address
        self._asked, self._path = bus, path
        self._system = system
        self._on_the_loop = on_the_loop
        self._moved = moved
        # Where the bus's entry pointed when it was last found
        self._link: str | None = None
        # The open bus, while a transfer or a held() is under way. Only touched with the lock held.
        self._open: Transport | None = None
        self._closed = False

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
        if self._closed:
            raise I2CError("The device has stopped, and its bus with it")
        if self._on_the_loop is not None and self._on_the_loop():
            raise ModuleError(
                "An I2C device is for a plain def method: talking to it waits for the bus, "
                "which holds up every other device from an async def one"
            )
        lock, opened = self._take()
        try:
            if opened is None:
                # Already held by this thread, further out
                yield
                return
            self._open = opened
            try:
                yield
            finally:
                self._open = None
                with contextlib.suppress(OSError):
                    opened.close()
        finally:
            lock.release()

    def _take(self) -> tuple[threading.RLock, Transport | None]:
        """The bus's lock, taken, and the bus opened (None when this thread has it open already).

        The bus is found, opened, and then looked at once more. An open bus can't be given
        away, so if it's still the one that was found, it stays that for as long as it's open.
        """
        for _ in range(3):
            number = self.find()
            lock = self._system.lock(number)
            lock.acquire()
            try:
                if self._open is not None:
                    return lock, None
                opened = self._system.open(number)
                if self._path is None or self._system.link(number) == self._link:
                    return lock, opened
                # It changed in the moment between finding and opening it
                with contextlib.suppress(OSError):
                    opened.close()
            except BaseException:
                lock.release()
                raise
            lock.release()
        raise I2CError(f"I2C bus {self.bus} kept changing while it was being opened")

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """The device has stopped: nothing more goes over its bus."""
        self._closed = True

    def find(self) -> int:
        """The number the bus has now. Raises I2CError when the bus is gone or the number means another bus.

        Looked at before every transfer: nothing holds a bus between two of them, so an
        adapter can go and another can take its number while the device runs.
        """
        if self._path is None:
            return self.bus
        link = self._system.link(self.bus)
        if link is not None and link == self._link:
            return self.bus
        number = self._system.locate(self._asked, self._path)
        if number not in (self.bus, self._asked) and self._moved is not None:
            self._moved(self._asked, number, self._path)
        self.bus, self._link = number, self._system.link(number)
        return number

    def _transfer(self, write: bytes, read: int) -> bytes:
        where = f"0x{self.address:02x} on I2C bus {self.bus}"
        with self.held():
            assert self._open is not None
            try:
                return self._open.transfer(self.address, write, read)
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
