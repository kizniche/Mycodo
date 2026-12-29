"""The options that Mycodo itself adds to every Input that measures by itself: an output that's switched on some
seconds before each measurement. A pump that brings the sample to the sensor, a fan that moves the air past it, or
the sensor's own power."""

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
        "help": "Switched on before each measurement: a pump that brings the sample, a fan that moves the air past "
        "the sensor, or the sensor's own power. Inputs with the same one take turns.",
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


def with_it(declaration: Mapping[str, Any]) -> Mapping[str, Any]:
    """A module's declaration with these options after its own. As it is for one that isn't an Input, that listens,
    or that has an option of the same name."""
    if declaration.get("kind") != "input" or declaration.get("listens"):
        return declaration
    own = declaration.get("options", [])
    if {option["id"] for option in own} & {option["id"] for option in OPTIONS}:
        return declaration
    return {**declaration, "options": [*own, *OPTIONS]}


def seconds(options: Mapping[str, Any]) -> float:
    """How long a measurement waits for its Pre Output, with these options."""
    return float(options.get(DURATION) or 0.0) if options.get(OUTPUT) else 0.0
