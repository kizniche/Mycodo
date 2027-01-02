"""The boards Mycodo knows: which pins each has, and what a pin can do.

A board is a TOML file in this folder. It says how the board is recognized (the names its
device tree gives it), the GPIO chip its pins are on (by the chip's label: a chip's number can
differ from one kernel to the next), and its pins: the name a user sees, the line on the chip,
the number on the header, and what else the pin is for.

A system that no file describes still has its pins: mycodo.hardware.gpio lists the lines the
kernel names.
"""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
ROOT = Path("/")


class BoardError(Exception):
    """A board file that can't be used, or a board that isn't one Mycodo knows, with what to change."""


@dataclass(frozen=True)
class Pin:
    """One pin of a board."""

    # What a user sees and what an option of type gpio_pin holds: GPIO17
    name: str
    # Its line on the board's GPIO chip
    line: int
    # Its number on the header, where it has one
    header: int | None = None
    # What else it's for, in a few words: "I2C1 SDA"
    also: str = ""
    # True for a pin that isn't offered: the system needs it
    reserved: bool = False
    # Its channel of the board's hardware PWM, and the pin function that selects it, where it has one
    pwm_channel: int | None = None
    pwm_function: int | None = None
    # The label of its GPIO chip, where that isn't the board's: only on a system no board file describes
    chip: str | None = None


@dataclass(frozen=True)
class Board:
    id: str
    name: str
    # The names its device tree gives it, any of which says it's this board
    compatible: tuple[str, ...]
    # The label of the GPIO chip its pins are on
    chip: str
    pins: tuple[Pin, ...]
    # What the hardware PWM's device says it is, where the board has one Mycodo knows how to use
    pwm_compatible: str | None = None
    # The device tree property that lists the pins the hardware PWM comes out of now, from the
    # system's root: which of a channel's two pins has it is the firmware's settings' choice
    pwm_routed: str | None = None
    # The hardware PWM's address, as its device tree node's reg begins: a system can have a second
    # controller of the same kind
    pwm_reg: int | None = None
    # The GPIO chip's device tree node, from the system's root: a software PWM that names another
    # chip's line isn't one of this board's pins
    gpio_node: str | None = None
    # The model filters of the firmware's config.txt this board reads ([pi4], [cm4]), and the ones only
    # some boards of the file read ([pi400] is read on a Pi 400, not on a Pi 4 B)
    filters: tuple[str, ...] = ()
    maybe_filters: tuple[str, ...] = ()
    # False for a board file written from documentation, that nobody has run Mycodo on
    tested: bool = True
    # The header's pins that are no GPIOs, by their number: "3.3 V", "5 V" or "Ground"
    power: Mapping[int, str] = field(default_factory=dict)

    def pin(self, name: str) -> Pin | None:
        wanted = name.strip().upper()
        return next((pin for pin in self.pins if pin.name.upper() == wanted), None)


@cache
def boards() -> Mapping[str, Board]:
    """Every board there's a file for, by its ID (the file's name)."""
    found = {}
    for file in sorted(HERE.glob("*.toml")):
        found[file.stem] = _load(file)
    return found


def recognize(root: Path = ROOT) -> Board | None:
    """The board this system is, from what its device tree calls it. None when no file describes it."""
    try:
        names = (root / "proc/device-tree/compatible").read_bytes().split(b"\0")
    except OSError:
        # Not a system with a device tree: a PC
        return None
    said = {name.decode("ascii", "replace") for name in names if name}
    return next((board for board in boards().values() if said & set(board.compatible)), None)


def choose(wanted: str | None, root: Path = ROOT) -> Board | None:
    """The board the settings name, or the one the system is recognized as.

    :param wanted: a board's ID from [hardware] board in the settings, "none" for no board, or None
    """
    if wanted is None:
        return recognize(root)
    if wanted == "none":
        return None
    known = boards()
    if wanted not in known:
        raise BoardError(f"There's no board called {wanted}. The boards: {', '.join(sorted(known))}, or none")
    return known[wanted]


def _load(file: Path) -> Board:
    data = _read(file)
    try:
        pins_file = HERE / "pins" / f"{data['pins']}.toml"
        layout = _read(pins_file)
        pwm = data.get("pwm", {})
        channels: Mapping[str, Any] = pwm.get("pins", {})
        pins = []
        for entry in layout["pin"]:
            routed = channels.get(entry["name"])
            pins.append(
                Pin(
                    name=entry["name"],
                    line=entry["line"],
                    header=entry.get("header"),
                    also=entry.get("also", ""),
                    reserved=entry.get("reserved", False),
                    pwm_channel=routed["channel"] if routed else None,
                    pwm_function=routed["function"] if routed else None,
                )
            )
        unknown = set(channels) - {pin.name for pin in pins}
        if unknown:
            raise BoardError(f"{file.name}: [pwm.pins] names pins the board doesn't have: {', '.join(sorted(unknown))}")
        return Board(
            id=file.stem,
            name=data["name"],
            compatible=tuple(data["compatible"]),
            chip=data["gpio_chip"],
            pins=tuple(pins),
            pwm_compatible=pwm.get("compatible"),
            pwm_routed=pwm.get("routed"),
            pwm_reg=pwm.get("reg"),
            gpio_node=data.get("gpio_node"),
            filters=tuple(data.get("filters", ())),
            maybe_filters=tuple(data.get("maybe_filters", ())),
            tested=data.get("tested", True),
            power={number: name for name, numbers in layout.get("power", {}).items() for number in numbers},
        )
    except (KeyError, TypeError) as error:
        raise BoardError(f"{file.name} isn't a board file Mycodo can use: {error!r}") from None


def _read(file: Path) -> dict[str, Any]:
    try:
        with file.open("rb") as opened:
            return tomllib.load(opened)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise BoardError(f"{file.name} can't be read: {error}") from None
