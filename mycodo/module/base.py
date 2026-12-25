"""The classes a module subclasses, and what a running module can use.

A module gets everything through ``self``: its options, its saved state, a logger, other
devices' values, the store. It never opens the database or reaches into the daemon. What's
listed here is the whole API, so anything else in Mycodo can change without breaking a module.

A method that takes time can be a plain ``def`` (Mycodo runs it in a thread) or an ``async def``
(run on the daemon's event loop).
"""

import logging
from collections.abc import Awaitable, Mapping, MutableMapping
from datetime import datetime, timedelta
from typing import Any, ClassVar, Protocol

from mycodo.module import calc as calculations

API_VERSION = 1


class ModuleError(Exception):
    """Something the module wants the user to read: shown as the device's error."""


class SetupError(ModuleError):
    """The device can't start, with the reason: ``SetupError("No BME280 at 0x76")``."""


class Outputs(Protocol):
    """Switching other devices' output channels. A channel is an option of type ``channel``."""

    def set(
        self, channel: Any, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        """Turn a channel "on" or "off", or set an amount (a duty cycle, a volume), optionally for some seconds."""

    def off(self, channel: Any) -> None: ...

    def state(self, channel: Any) -> str | float | None:
        """ "on", "off", an amount, or None when it isn't known."""


class Context(Protocol):
    """What Mycodo gives a running module. The daemon has one; mycodo.module.testing has one for tests."""

    @property
    def options(self) -> Any: ...

    @property
    def channels(self) -> Mapping[int, Any]: ...

    @property
    def measurements(self) -> Mapping[int, Any]: ...

    @property
    def log(self) -> logging.Logger | logging.LoggerAdapter[logging.Logger]: ...

    @property
    def state(self) -> MutableMapping[str, Any]: ...

    @property
    def outputs(self) -> Outputs: ...

    @property
    def units(self) -> Any: ...

    @property
    def bus(self) -> Any: ...

    @property
    def stopping(self) -> bool: ...

    def latest(self, measurement: Any, max_age: timedelta | float | None = None) -> float | None: ...

    def history(
        self, measurement: Any, since: datetime, until: datetime | None = None, every: timedelta | None = None
    ) -> list[tuple[datetime, float]]: ...

    def store(self, values: Mapping[int, float], time: datetime | None = None) -> None: ...

    def sleep(self, seconds: float) -> None: ...

    def problem(self, message: str) -> None: ...

    def run_actions(self, values: Mapping[str, Any]) -> list[str]: ...


class Module:
    """What every kind of module has."""

    # The module's declaration, set when Mycodo loads the file
    declaration: ClassVar[Mapping[str, Any]]

    def __init__(self, context: Context) -> None:
        self._context = context

    @property
    def options(self) -> Any:
        """The device's options, checked against the declaration: ``self.options.i2c.address``."""
        return self._context.options

    @property
    def channels(self) -> Mapping[int, Any]:
        """The device's channels by number, each with its ``name`` and ``options`` (checked like the device's own)."""
        return self._context.channels

    @property
    def measurements(self) -> Mapping[int, Any]:
        """The device's measurements that are recorded, by channel number."""
        return self._context.measurements

    @property
    def log(self) -> logging.Logger | logging.LoggerAdapter[logging.Logger]:
        """The device's logger: every line names the device. ``self.log.debug()`` shows when the
        device's log level is set to debug."""
        return self._context.log

    @property
    def state(self) -> MutableMapping[str, Any]:
        """What the module saves for itself (calibration points, counters, totals), kept between restarts.

        A value is saved when it's assigned: ``self.state["points"] = points``. Changing a list
        or dict that's in it (``self.state["points"].append(x)``) saves nothing. Saving writes to
        the database, which takes a moment: in an ``async def`` method, do it sparingly.
        """
        return self._context.state

    @property
    def outputs(self) -> Outputs:
        return self._context.outputs

    @property
    def units(self) -> Any:
        """Converting between units: ``self.units.convert(value, "fahrenheit", "celsius")``."""
        return self._context.units

    @property
    def bus(self) -> Any:
        """The device's hardware: ``self.bus.i2c()`` is the I2C device its options name (mycodo.module.hardware)."""
        return self._context.bus

    @property
    def calc(self) -> Any:
        """Shared calculations: ``self.calc.dewpoint(temperature, humidity)``."""
        return calculations

    @property
    def stopping(self) -> bool:
        """True once the device is asked to stop: a method that loops returns when it is."""
        return self._context.stopping

    def latest(self, measurement: Any, max_age: timedelta | float | None = None) -> float | None:
        """Another measurement's newest value, in its storage unit, or None when there is none that new.

        ``measurement`` is an option of type ``measurement``. ``max_age`` is in seconds.
        """
        return self._context.latest(measurement, max_age)

    def history(
        self, measurement: Any, since: datetime, until: datetime | None = None, every: timedelta | None = None
    ) -> list[tuple[datetime, float]]:
        """Past values of a measurement as (time, value), averaged over windows of ``every`` when given."""
        return self._context.history(measurement, since, until, every)

    def store(self, values: Mapping[int, float], time: datetime | None = None) -> None:
        """Record values by channel, in the units the declaration states, now or at ``time``.

        A time needs its time zone: ``datetime.now(UTC)``, not ``datetime.now()``.
        """
        self._context.store(values, time)

    def problem(self, message: str = "") -> None:
        """Say what's wrong while the device keeps running (no message for a while, a sensor that
        answers nonsense): the device is shown in error with it. An empty message when it's right
        again. For something it can't go on with, raise ModuleError instead.
        """
        self._context.problem(message)

    def sleep(self, seconds: float) -> None:
        """Wait, but return at once when the device is asked to stop.

        For a plain ``def`` method. In an ``async def`` one, use ``await asyncio.sleep(seconds)``.
        """
        self._context.sleep(seconds)

    # Each method a module writes returns an awaitable when it's an async def: the types say so
    def setup(self) -> Awaitable[None] | None:
        """Open the hardware. Import the module's libraries here, not at the top of the file."""

    def teardown(self) -> Awaitable[None] | None:
        """Release what setup() opened."""

    @classmethod
    def validate(cls, options: Any) -> None:
        """Check options against each other. Raise ModuleError with what to change.

        An option that has no value yet is None, also a required one: this runs when a device
        is added with the defaults, before the user has set anything.
        """

    @classmethod
    def upgrade_options(cls, version: int, options: dict[str, Any]) -> dict[str, Any]:
        """Convert options saved by ``options_version`` ``version`` of this module to the current ones."""
        return options


class Input(Module):
    """Measures something.

    Mycodo calls ``measure()`` every period. An Input declared with ``listens`` has ``listen()``
    called once instead: it records with ``self.store()`` and returns when ``self.stopping`` is set.
    """

    def measure(self) -> Mapping[int, float] | Awaitable[Mapping[int, float]]:
        """The values by channel, in the units the declaration states."""
        raise NotImplementedError

    def listen(self) -> Awaitable[None] | None:
        raise NotImplementedError


class Output(Module):
    """Switches something. Mycodo does the timing (on for a duration, startup and shutdown states).

    A plain ``def set`` is called for one channel at a time. An ``async def`` one is called for a
    channel while it's still busy with another, so one that doesn't answer doesn't hold up the
    rest: only calls for the same channel wait for each other. A ``set`` that fails raises: an off
    whose time has come is then tried again until it works.
    """

    def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> Awaitable[None] | None:
        raise NotImplementedError

    def get(self, channel: int) -> str | float | None | Awaitable[str | float | None]:
        """The channel's state as the hardware reports it, or None when it can't be read."""
        return None


class Function(Module):
    """Works with other devices: a PID, a Conditional, a Trigger.

    Has ``run()``, called every period, or ``start()`` and ``stop()`` to run on its own.
    """

    def run(self) -> None:
        raise NotImplementedError

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def run_actions(self, **values: Any) -> list[str]:
        """Run this Function's Actions in order, passing them the values. Returns what each one reported."""
        return self._context.run_actions(values)


class Action(Module):
    """Does one thing when its Function or Input says so: switch an output, send an email."""

    def run(self, values: Mapping[str, Any]) -> str:
        """Do it, and return a line for the log."""
        raise NotImplementedError
