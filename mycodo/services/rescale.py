"""Rescaling a measurement: each value a device reports is changed before it's recorded, and can be of another
kind and in another unit then. An analog sensor's volts become a pH.

What's kept beside the measurement (``transform``)::

    {"type": "linear", "from": [0, 3.3], "to": [0, 14], "invert": false, "of": {"kind": .., "unit": ..}}
    {"type": "equation", "expression": "(x - 2) * 5", "of": {"kind": .., "unit": ..}}

``of`` is what the device reports. The measurement's own kind and unit are those of the rescaled values.
"""

import math
from collections.abc import Mapping
from typing import Any

from mycodo.expressions import Expression, ExpressionError
from mycodo.registry import InvalidOptions
from mycodo.units import UnitError, Units

NONE, LINEAR, EQUATION = "none", "linear", "equation"
POINTS = ("from_min", "from_max", "to_min", "to_max")


def _point(option: str, label: str, **more: Any) -> dict[str, Any]:
    when = {"option": "method", "equals": LINEAR}
    return {"id": option, "type": "number", "label": label, "required": True, "show_if": when, **more}


# Its fields, declared as a module's options are
OPTIONS: list[Any] = [
    {
        "id": "method",
        "type": "select",
        "label": "Rescale Method",
        "choices": [
            {"value": NONE, "label": "Do Not Rescale"},
            {"value": LINEAR, "label": "Linear"},
            {"value": EQUATION, "label": "Equation"},
        ],
        "default": NONE,
    },
    _point("from_min", "Unscaled Unit Min", help="A value as it's reported, such as 0 V."),
    _point("from_max", "Unscaled Unit Max", help="Another one, such as 3.3 V. Values beyond the two are rescaled too."),
    _point("to_min", "Rescaled Unit Min", help="What the first one is, such as a pH of 0."),
    _point("to_max", "Rescaled Unit Max", help="What the second one is, such as a pH of 14."),
    {
        "id": "invert",
        "type": "boolean",
        "label": "Invert Scale",
        "default": False,
        "show_if": {"option": "method", "equals": LINEAR},
        "help": "The first one is the Rescaled Unit Max then, and the second one the Rescaled Unit Min.",
    },
    {
        "id": "equation",
        "type": "text",
        "label": "Equation",
        "required": True,
        "max_length": 500,
        "show_if": {"option": "method", "equals": EQUATION},
        "help": "x is the value as it's reported: (x - 2) * 5, or 0.0061 * x ** 2 + 1.2.",
    },
    {
        "id": "kind",
        "type": "kind",
        "label": "Rescaled Measurement",
        "required": True,
        "show_if": {"option": "method", "in": [LINEAR, EQUATION]},
        "help": "What the rescaled value is of.",
    },
    {
        "id": "unit",
        "type": "unit",
        "label": "Rescaled Unit",
        "required": True,
        "show_if": {"option": "method", "in": [LINEAR, EQUATION]},
        "help": "The unit the rescaled value is in.",
    },
]


def as_options(kind: str, unit: str, transform: Mapping[str, Any] | None) -> dict[str, Any]:
    """A measurement's rescaling as the fields' values. For one that isn't rescaled, what it is by itself."""
    values: dict[str, Any] = {"method": NONE, "invert": False, "kind": kind, "unit": unit}
    values |= dict.fromkeys((*POINTS, "equation"))
    if transform and transform.get("type") == LINEAR:
        values |= dict(zip(POINTS, (*transform["from"], *transform["to"]), strict=True))
        values |= {"method": LINEAR, "invert": bool(transform.get("invert"))}
    elif transform and transform.get("type") == EQUATION:
        values |= {"method": EQUATION, "equation": transform["expression"]}
    return values


def from_options(values: Mapping[str, Any], units: Units) -> dict[str, Any] | None:
    """What's kept for these values, without what the device reports. None: it isn't rescaled. Raises
    InvalidOptions with what's wrong, by field."""
    method, errors = values.get("method"), dict[str, str]()
    unknown = set(values) - {option["id"] for option in OPTIONS}
    if unknown:
        raise InvalidOptions(dict.fromkeys(sorted(unknown), "There's no such setting"))
    if method == NONE:
        return None
    if method not in (LINEAR, EQUATION):
        raise InvalidOptions({"method": f"method is one of {NONE}, {LINEAR}, {EQUATION}"})
    found: dict[str, Any] = {"type": method}
    if method == LINEAR:
        points = [values.get(name) for name in POINTS]
        for name, value in zip(POINTS, points, strict=True):
            if not _is_number(value):
                errors[name] = "Enter a number" if value is not None else "A value is needed"
        if not errors and points[0] == points[1]:
            errors["from_max"] = "The two unscaled values have to be different"
        invert = values.get("invert", False)
        if not isinstance(invert, bool):
            errors["invert"] = "invert is true or false"
        found |= {"from": points[:2], "to": points[2:], "invert": invert}
    else:
        text = values.get("equation")
        found["expression"] = text = text.strip() if isinstance(text, str) else ""
        if not text:
            errors["equation"] = "An equation is needed"
        else:
            try:
                Expression(text)
            except ExpressionError as error:
                errors["equation"] = str(error)
    kind, unit = values.get("kind"), values.get("unit")
    try:
        allowed = units.reported_in(str(kind or ""))
    except UnitError:
        errors["kind"] = "Choose a kind of measurement"
    else:
        if unit not in allowed:
            errors["unit"] = "Choose a unit"
    if errors:
        raise InvalidOptions(errors)
    return found


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def in_words(transform: Mapping[str, Any]) -> str:
    """0 to 3.3 becomes 0 to 14, or the equation."""
    if transform["type"] == EQUATION:
        return str(transform["expression"])
    low, high = reversed(transform["to"]) if transform.get("invert") else transform["to"]
    return f"{transform['from'][0]:g} to {transform['from'][1]:g} becomes {low:g} to {high:g}"
