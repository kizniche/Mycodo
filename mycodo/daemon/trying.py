"""Trying an Input before it's added: it's set up as it would be, measures once, and is let go of. Nothing of it is
stored, and no Output is switched for it."""

import asyncio
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from mycodo.daemon.context import SavedState
from mycodo.daemon.runner import ERROR, InputRunner, reason
from mycodo.measurements import MeasurementWriter, Point
from mycodo.registry import LoadedModule
from mycodo.registry.options import shown_options
from mycodo.services import DeviceInfo

# Seconds one waits for its turn, a try can take in all, and one that listens is given for a first value. With the
# time a module gets to stop, that's less than the minute after which a web server in front gives a request up
TURN_TIMEOUT = 10.0
TRY_TIMEOUT = 30.0
LISTENS_FOR = 8.0
# Options that name a piece of hardware two devices can't have at once. Pins are looked after by themselves
_HARDWARE = ("i2c", "spi", "uart", "bluetooth")


@dataclass
class Tried:
    works: bool
    # Why it doesn't, or what's to be known about it
    said: str = ""
    # What it measured, by measurement ID, in the units it's stored in
    values: dict[str, float] = field(default_factory=dict)


@dataclass
class Trial:
    """The Input that's tried now."""

    runner: InputRunner
    module: LoadedModule
    # The device that starts with the same hardware meanwhile: it comes first
    gives_way_to: str = ""
    # Letting go of it. It's done once, whoever asks for it: the try itself, a device that starts, or Mycodo's stop
    ending: "asyncio.Task[None] | None" = None

    @property
    def device(self) -> DeviceInfo:
        return self.runner.device


class Heard:
    """Takes the place of what writes measurements: it only notes them."""

    def __init__(self, writer: MeasurementWriter) -> None:
        self._writer = writer
        self.values: dict[str, float] = {}
        self.any = asyncio.Event()

    def add(self, point: Point, own_time: bool = False) -> None:
        self.values[point.measurement_id] = point.value
        self.any.set()

    def newest(self, measurement_id: str, age: timedelta | None = None, holds: bool = False) -> Any:
        return self._writer.newest(measurement_id, age, holds=holds)


class Forgetful(SavedState):
    """The saved state of a device that isn't one: it's there for as long as the module runs."""

    def _write(self, key: str, value: Any, gone: bool, changes: bool) -> None:
        return


def taken(module: LoadedModule, device: DeviceInfo, others: Iterable[tuple[LoadedModule, DeviceInfo]]) -> str:
    """The name of one of the other devices that has the hardware this one is set to, or nothing."""
    return next((other.name for of, other in others if same_hardware(module, device, of, other)), "")


def same_hardware(module: LoadedModule, device: DeviceInfo, of: LoadedModule, other: DeviceInfo) -> bool:
    return bool(_hardware(module, device) & _hardware(of, other))


def _hardware(module: LoadedModule, device: DeviceInfo) -> set[tuple[str, str]]:
    found = set()
    # One that's connected in another way still has the address of the way that wasn't selected
    shown = shown_options(module.options, device.options)
    for option in module.options:
        value = device.options.get(option["id"]) if option["id"] in shown else None
        if option["type"] in _HARDWARE and isinstance(value, Mapping):
            # Not a bus's place, nor a port's speed: it's the same piece of hardware
            names = {"i2c": ("bus", "address"), "uart": ("device",), "bluetooth": ("address",)}
            parts = names.get(option["type"], tuple(value))
            found.add((option["type"], repr([value.get(part) for part in parts])))
    return found


async def try_out(runner: InputRunner, heard: Heard, listens: bool) -> Tried:
    """Have it measure once, or listen for a moment. It's stopped by the caller."""
    try:
        async with asyncio.timeout(TRY_TIMEOUT):
            if not listens:
                await runner.measure_now()
                # A module's own thread gives its values to the loop
                await asyncio.sleep(0)
                wrong = runner.status.message if runner.status.state == ERROR else ""
                return Tried(True, wrong, heard.values)
            runner.start()
            await _until(lambda: heard.any.is_set() or runner.status.state == ERROR, LISTENS_FOR)
            if runner.status.state == ERROR:
                return Tried(False, runner.status.message)
            if not heard.values:
                return Tried(True, f"It's set up, and no value came in {LISTENS_FOR:g} seconds")
            return Tried(True, "", heard.values)
    except TimeoutError:
        return Tried(False, f"It wasn't done after {TRY_TIMEOUT:g} seconds")
    except Exception as error:
        return Tried(False, reason(error))


async def _until(holds: Callable[[], bool], seconds: float) -> None:
    loop = asyncio.get_running_loop()
    ends = loop.time() + seconds
    while not holds() and loop.time() < ends:
        await asyncio.sleep(0.05)


def found_of(said: Any) -> list[dict[str, str]]:
    """What a module's find() gave, as a page can show it."""
    found = []
    for one in list(said or ())[:200]:
        value, shown = one
        found.append({"value": str(value)[:1000], "label": str(shown)[:200]})
    return found
