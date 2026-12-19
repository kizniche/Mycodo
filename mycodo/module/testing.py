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

import logging
import sys
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from mycodo.module.base import Module, ModuleError
from mycodo.units import Units


class FakeOutputs:
    """Records what a module asks of output channels, in ``calls``, and answers ``state`` from ``states``."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.states: dict[str, str | float] = {}

    def set(
        self, channel: Any, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        self.calls.append(("set", _id(channel), state, amount, duration))
        if state is not None or amount is not None:
            self.states[_id(channel)] = state if state is not None else amount  # type: ignore[assignment]

    def off(self, channel: Any) -> None:
        self.calls.append(("off", _id(channel)))
        self.states[_id(channel)] = "off"

    def state(self, channel: Any) -> str | float | None:
        return self.states.get(_id(channel))


class FakeContext:
    """What a module under test gets in place of the daemon. Everything it does is recorded here."""

    def __init__(
        self,
        latest: Mapping[str, float] | None = None,
        history: Mapping[str, list[tuple[datetime, float]]] | None = None,
        state: Mapping[str, Any] | None = None,
        channels: Mapping[int, Any] | None = None,
        measurements: Mapping[int, Any] | None = None,
    ) -> None:
        """
        :param latest: other measurements' newest values, by measurement ID
        :param history: other measurements' past values, by measurement ID
        :param state: what the module saved before
        """
        self.options: Any = None
        self.channels: Mapping[int, Any] = channels or {}
        self.measurements: Mapping[int, Any] = measurements or {}
        self.log = logging.getLogger("mycodo.module.testing")
        self.state: dict[str, Any] = dict(state or {})
        self.outputs = FakeOutputs()
        self.units = Units()
        self.stopping = False
        self.latest_values = dict(latest or {})
        self.history_values = dict(history or {})
        # What the module recorded with store(), slept for, and passed to its Actions
        self.stored: list[tuple[dict[int, float], datetime | None]] = []
        self.slept: list[float] = []
        self.actions_run: list[dict[str, Any]] = []

    def latest(self, measurement: Any, max_age: timedelta | float | None = None) -> float | None:
        return self.latest_values.get(_id(measurement))

    def history(
        self, measurement: Any, since: datetime, until: datetime | None = None, every: timedelta | None = None
    ) -> list[tuple[datetime, float]]:
        return [
            (time, value)
            for time, value in self.history_values.get(_id(measurement), [])
            if time >= since and (until is None or time < until)
        ]

    def store(self, values: Mapping[int, float], time: datetime | None = None) -> None:
        if time is not None and (not isinstance(time, datetime) or time.utcoffset() is None):
            # As the daemon does
            raise ModuleError("The time given to store() needs a time zone: datetime.now(UTC), not datetime.now()")
        self.stored.append((dict(values), time))

    def sleep(self, seconds: float) -> None:
        """Doesn't wait: a test runs at once."""
        self.slept.append(seconds)

    def run_actions(self, values: Mapping[str, Any]) -> list[str]:
        self.actions_run.append(dict(values))
        return []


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

    try:
        loaded = from_namespace(sys.modules[cls.__module__], Units(), "test", cls.__module__)
    except ModuleLoadError as error:
        raise AssertionError(str(error)) from None
    context = context or FakeContext()
    context.options = loaded.validate(options or {})
    return loaded.cls(context)
