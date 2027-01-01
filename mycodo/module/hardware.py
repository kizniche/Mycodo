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


class UartError(ModuleError):
    """A serial port couldn't be used, with what to check."""


class PinError(ModuleError):
    """A pin couldn't be used, with what to check."""


class NoSuchPin(PinError):
    """The board has no pin of that name."""


class PinInUse(PinError):
    """Another device, the system or another program has the pin."""


class PwmNotSetUp(PinError):
    """The kernel has no PWM for the pin: the firmware's config.txt needs a line, and a restart."""

    def __init__(self, pin: str, line: str | None) -> None:
        """
        :param line: the line config.txt needs, or None on a system whose firmware Mycodo doesn't know
        """
        if line is None:
            said = (
                f"No PWM was found for {pin}. Mycodo has no description of this board, so it can't say how to "
                "set it up: the system needs a PWM device for that line (the kernel's pwm-gpio does it on any "
                "pin). Where the system has several GPIO chips, Mycodo can't tell which one such a device is on"
            )
        else:
            said = (
                f"PWM isn't set up for {pin}. Run: sudo mycodo-admin hardware pwm {pin} (it adds the line "
                f"{line} to the firmware's config.txt), then restart the system"
            )
        super().__init__(said)
        self.pin, self.line = pin, line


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


class Uart(Protocol):
    """A serial port, which is this device's alone while it's active."""

    @property
    def device(self) -> str:
        """Its name, such as ``/dev/serial0``."""

    @property
    def baud(self) -> int: ...

    def write(self, data: Bytes) -> None: ...

    def read(self, count: int, timeout: float = 1.0) -> bytes:
        """The next ``count`` bytes. Fewer, or none, when no more came within ``timeout`` seconds."""

    def read_until(self, end: Bytes = b"\n", timeout: float = 1.0) -> bytes:
        """What came up to ``end``, and that with it: a line. Nothing when ``end`` didn't come within ``timeout``
        seconds. What did come is there for the next call."""

    def clear(self) -> None:
        """Forget what came and wasn't read, such as the rest of an earlier answer."""


class OutputPin(Protocol):
    """A pin a module switches."""

    def on(self) -> None: ...

    def off(self) -> None: ...

    def set(self, on: bool) -> None: ...

    @property
    def value(self) -> bool:
        """Whether it's on, as the pin itself says."""


class InputPin(Protocol):
    """A pin a module reads."""

    def read(self) -> bool: ...

    def edges(self, timeout: float | None = None) -> Sequence[Any]:
        """The changes of level since the last call, the oldest first, waiting up to ``timeout``
        seconds for a first one: without a time, until there is one. For a pin asked for with
        ``edges=True``. Returns nothing when the device is stopping, so a loop over it ends.

        Each has ``rising`` (off to on), ``seconds`` (the kernel's own time of it, for the time
        between two) and ``count`` (the kernel's count of the pin's edges: a number missing
        between two of them is an edge that was lost)."""


class Pwm(Protocol):
    """A pin whose share of the time on is set."""

    def set(self, duty: float, frequency: float | None = None) -> None:
        """``duty`` is 0 to 100. ``frequency`` is in cycles per second, and stays when left out."""

    def off(self) -> None: ...


class Bus(Protocol):
    """The buses and pins a module's options name."""

    def i2c(self, option: Any = None) -> I2C:
        """The device an option of type ``i2c`` names: the one with the id ``i2c`` when none is given.

        For a plain ``def`` method: talking to a bus waits for the device, which would hold up
        every other device from an ``async def`` one.
        """

    def uart(self, option: Any = None) -> Uart:
        """The serial port an option of type ``uart`` names: the one with the id ``uart`` when none is given. For a
        plain ``def`` method, as ``i2c()`` is."""

    def output_pin(self, option: Any = None, active_low: bool = False, on: bool | None = None) -> OutputPin:
        """The pin an option of type ``gpio_pin`` names, to switch: the option with the id ``pin`` when
        none is given. ``active_low`` is for something that's on while the pin is low. ``on`` is
        what it starts as: left out, a pin that's an output already stays as it is, so what's
        connected isn't switched when Mycodo starts. One device has a pin at a time, and a pin
        that's set up for PWM is only used with PWM."""

    def input_pin(
        self,
        option: Any = None,
        pull: str | None = None,
        debounce: float | None = None,
        active_low: bool = False,
        edges: bool = False,
    ) -> InputPin:
        """The pin an option names, to read. ``pull`` is "up", "down" or "none" for the pin's own
        resistor; ``debounce`` is the seconds a level has to last to count; ``edges`` has the
        kernel keep the pin's changes of level, for ``edges()``."""

    def pwm(self, option: Any = None) -> Pwm:
        """The pin an option names, with PWM. Raises PwmNotSetUp, which says what to run, when the
        system has no PWM for that pin."""
