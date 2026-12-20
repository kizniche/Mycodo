"""Hardware a module reaches through Mycodo: ``self.bus``.

A module doesn't open ``/dev/i2c-1`` itself. It asks for the device its options name::

    def setup(self):
        self.sensor = self.bus.i2c()            # the option with the id "i2c"
        if self.sensor.read_register(0xFF, 2) != b"\\x00\\x67":
            raise SetupError("That isn't a TMP006")

Mycodo opens the bus, keeps two devices on one bus from talking at the same moment, closes it
when the device stops, and turns what goes wrong into a message the user can act on.
"""

from collections.abc import Sequence
from contextlib import AbstractContextManager
from typing import Any, Protocol

from mycodo.module.base import ModuleError

Bytes = bytes | bytearray | Sequence[int]


class I2CError(ModuleError):
    """The bus or the device on it couldn't be used, with what to check."""


class NoAnswer(I2CError):
    """Nothing answered at the address.

    A device that isn't there, has no power or is wired to another bus looks like this. So does
    one that's busy: some sensors don't answer while they measure, and a module asks again.
    """


class I2C(Protocol):
    """One device on an I2C bus."""

    @property
    def bus(self) -> int:
        """The number of the bus it's on."""

    @property
    def address(self) -> int: ...

    def write(self, data: Bytes) -> None:
        """Send bytes to the device."""

    def read(self, count: int) -> bytes:
        """Read ``count`` bytes from the device."""

    def write_read(self, data: Bytes, count: int) -> bytes:
        """Send bytes and read the answer in one go, with nothing else on the bus in between."""

    def read_register(self, register: int, count: int = 1) -> bytes:
        """Read ``count`` bytes starting at a register."""

    def write_register(self, register: int, data: Bytes) -> None:
        """Write bytes starting at a register."""

    def held(self) -> AbstractContextManager[None]:
        """Keep the bus to this device for several steps: ``with sensor.held(): ...``.

        Each call above already has the bus to itself. This is for a sequence other devices
        mustn't get in between, such as choosing a channel of a multiplexer and then reading.
        """


class Bus(Protocol):
    """The buses a module's options name."""

    def i2c(self, option: Any = None) -> I2C:
        """The device an option of type ``i2c`` names: the one with the id ``i2c`` when none is given.

        For a plain ``def`` method: talking to a bus waits for the device, which would hold up
        every other device from an ``async def`` one.
        """
