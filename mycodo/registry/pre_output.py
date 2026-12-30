"""The options that Mycodo itself adds to every Input that measures by itself: an output that's switched on some
seconds before each measurement. A pump that brings the sample to the sensor, or a fan that moves the air past it.
Not the sensor's own power: its module's setup() runs once, and what that told the sensor goes with its power."""

from collections.abc import Mapping
from typing import Any

OUTPUT, DURATION, DURING = "pre_output", "pre_output_duration", "pre_output_during_measure"
SECTION = "Pre Output"
_WITH_ONE = {"option": OUTPUT, "types": ["on_off"]}

OPTIONS: list[Any] = [
    {
        "id": OUTPUT,
        "type": "channel",
        "types": ["on_off"],
        "label": "Pre Output",
        "section": SECTION,
        "help": "Switched on before each measurement: a pump that brings the sample, or a fan that moves the air "
        "past the sensor. Not for the sensor's own power: it's set up once, when the Input starts. Inputs with the "
        "same one take turns.",
    },
    {
        "id": DURATION,
        "type": "duration",
        "label": "Pre Out Duration",
        "section": SECTION,
        "min": 0.1,
        "max": 86400,
        "required": True,
        "show_if": _WITH_ONE,
        "help": "How long it's on before the measurement. Keep it shorter than the period: otherwise "
        "measurements are left out.",
    },
    {
        "id": DURING,
        "type": "boolean",
        "label": "Pre During Measure",
        "section": SECTION,
        "default": False,
        "show_if": _WITH_ONE,
        "help": "It stays on until the measurement is done. Otherwise it goes off before.",
    },
]


def has_it(declaration: Mapping[str, Any]) -> bool:
    """Whether a module is one that gets these options: an Input that measures by itself."""
    return declaration.get("kind") == "input" and not declaration.get("listens")


def added_to(declaration: Mapping[str, Any]) -> list[str]:
    """The IDs of the options that Mycodo adds to a module's own."""
    return [str(one["id"]) for one in OPTIONS] if has_it(declaration) else []


def options_of(declaration: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """A module's options: its own, as it declares them, and these after them. The declaration stays as the
    module wrote it: a user's module is asked for it again in a process of its own, and it has to be the same."""
    return [*declaration.get("options", []), *(OPTIONS if has_it(declaration) else [])]


def seconds(options: Mapping[str, Any]) -> float:
    """How long a measurement waits for its Pre Output, with these options."""
    return float(options.get(DURATION) or 0.0) if options.get(OUTPUT) else 0.0
