"""A module's options: checking how they're declared, and checking the values a user gives.

Each module's option list becomes a pydantic model, made once when the module loads. The model
checks saved values (types, ranges, choices, unknown keys refused), gives a module
``self.options`` with real types, and describes the options to the pages and the API.
"""

import datetime
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    create_model,
)
from pydantic_core import SchemaError

from mycodo.methods.types import YEARS
from mycodo.module.loading import Problem
from mycodo.module.program import GOES_ON_WITHIN, RUN_MODULE
from mycodo.module.values import Values

ID_PATTERN = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# pydantic keeps names that start with model_ for itself
OPTION_ID = re.compile("(?!model_)[a-z][a-z0-9_]*")

_Id = Annotated[str, StringConstraints(pattern=f"^{ID_PATTERN}$")]


class _Value(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MeasurementRef(_Value):
    """A measurement another device records, chosen in an option."""

    measurement: _Id


class ChannelRef(_Value):
    """An output channel chosen in an option."""

    channel: _Id


class DeviceRef(_Value):
    device: _Id


class MethodRef(_Value):
    method: _Id


class I2C(_Value):
    bus: int = Field(default=1, ge=0)
    address: Annotated[str, StringConstraints(pattern="^0x[0-9a-f]{2}$")]
    # What the bus is, beside its number, which a USB adapter or a multiplexer's channel doesn't
    # always keep. Filled in when the option is saved.
    path: str | None = None


class SPI(_Value):
    bus: int = Field(default=0, ge=0)
    # The chip select line on that bus
    device: int = Field(default=0, ge=0)


class UART(_Value):
    device: Annotated[str, StringConstraints(pattern=r"^/dev/[\w./-]+$")]
    baud: int = Field(default=9600, gt=0)


class Bluetooth(_Value):
    address: Annotated[str, StringConstraints(pattern="^([0-9A-F]{2}:){5}[0-9A-F]{2}$")]
    adapter: str = "hci0"


# What an option of each reference type points at, and the model its value is checked with
REFERENCES: dict[str, tuple[str, type[_Value]]] = {
    "measurement": ("measurement", MeasurementRef),
    "measurements": ("measurement", MeasurementRef),
    "channel": ("channel", ChannelRef),
    "device": ("device", DeviceRef),
    "method": ("method", MethodRef),
}

#: What a duration can be typed in on the pages instead of seconds, and how many of those it has
TYPED_IN = {"min": 60, "h": 3600}

_COMMON = {"id", "type", "label", "help", "default", "required", "section", "advanced", "private", "show_if", "live"}
# The fields each type of option can have besides the common ones
TYPES: dict[str, set[str]] = {
    "text": {
        "min_length",
        "max_length",
        "pattern",
        "command_of",
        "value_of",
        "values_in",
        "drives",
        "below_0",
        "only_on_off",
        "finds",
    },
    "multiline_text": {"min_length", "max_length"},
    "secret": {"min_length", "max_length"},
    "integer": {"min", "max", "step", "unit"},
    "number": {"min", "max", "step", "unit"},
    "boolean": set(),
    "select": {"choices"},
    "multi_select": {"choices"},
    "duration": {"min", "max", "typed_in"},
    "time_of_day": set(),
    "date": set(),
    "measurement": {"kinds", "device_kinds", "converts_to"},
    "measurements": {"kinds", "device_kinds", "min_items", "max_items"},
    "measurement_value": {
        "of",
        "difference",
        "per",
        "unit",
        "min",
        "max",
        "holds_within",
        "goes_past",
        "side",
    },
    "channel": {"types", "controls", "holds", "keeps_off", "reads"},
    "device": {"kinds", "modules", "reads"},
    "method": {
        "kinds",
        "values_of",
        "values_in",
        "day_begins",
        "starts_on",
        "keeps_place",
        "by",
        "in_step",
        "measured_by",
        "others_by",
        "goes_on_within",
    },
    "gpio_pin": {"can"},
    "i2c": {"addresses"},
    "spi": set(),
    "uart": set(),
    "bluetooth": set(),
    # What a user types in and Mycodo runs: Python, or a shell command. A module with one is isolated.
    "code": {"language"},
    # item_label: what one of its items is called, for the button that adds one
    "group_list": {"options", "min_items", "max_items", "item_label"},
    # A kind of measurement and a unit, for a list whose items are measurements the user chooses
    "kind": set(),
    "unit": set(),
    # As #257de0
    "color": set(),
}
_LISTS = {"multi_select", "measurements", "group_list"}
# Names every pydantic model has (copy, json, dict...): an option with one would hide it
_TAKEN = frozenset(name for name in dir(BaseModel) if not name.startswith("_"))
# Until each item of a group_list has an ID of its own, a saved password or code can't be matched
# to its item once items are removed or reordered, so these aren't allowed in one
_NOT_IN_GROUPS = {"secret", "code"}
# What an item of a group_list keeps its own ID in
ITEM_ID = "id"


def _number(value: Any) -> Any:
    """True and False aren't numbers a user means."""
    if isinstance(value, bool):
        raise ValueError("A number is needed, not true or false")
    return value


def _text_only(value: Any) -> Any:
    """A time or a date is given as text: 3600 isn't one o'clock."""
    if value is not None and not isinstance(value, str | datetime.time | datetime.date):
        raise ValueError("Text is needed, such as 06:30 or 2026-12-01")
    return value


_SMALL_OBJECTS: dict[str, type[_Value]] = {"i2c": I2C, "spi": SPI, "uart": UART, "bluetooth": Bluetooth}


@dataclass(frozen=True, slots=True)
class Reference:
    """One thing a device's options use: the option's path, and the kind and ID of what it points at."""

    option: str
    target: str
    id: str


class InvalidOptions(ValueError):
    """Values that don't fit the module's options, by option: ``{"period": "Must be at least 1"}``."""

    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("; ".join(f"{option}: {message}" for option, message in errors.items()))
        self.errors = errors


def _meant(day: datetime.date) -> datetime.date:
    """A date in a year someone means: a browser takes "26" for the year 26."""
    first, last = YEARS
    if not first <= day.year <= last:
        raise ValueError(f"The year {day.year} can't be meant: it has to be from {first} to {last}")
    return day


def _choice_values(choices: Sequence[Any]) -> list[Any]:
    return [choice["value"] if isinstance(choice, Mapping) else choice for choice in choices]


def check_options(
    options: Any, field: str, top_level: bool = True, around: Any = (), above: Sequence[Any] = ()
) -> list[Problem]:
    """Everything wrong with how a list of options is declared.

    :param around: for the fields of a command: the module's options, whose measurement a value can belong to
    :param above: for the options in a group_list: those the list is one of, whose method a value can be of
    """
    outside = [one for one in around if isinstance(one, Mapping)] if isinstance(around, list) else []
    if not isinstance(options, list):
        return [Problem(field, "This is a list of options, each a dict with an id and a type")]
    problems: list[Problem] = []
    seen: set[str] = set()
    for index, option in enumerate(options):
        where = f"{field}[{index}]"
        if not isinstance(option, Mapping):
            problems.append(Problem(where, "An option is a dict with an id and a type"))
            continue
        option_id, option_type = option.get("id"), option.get("type")
        if isinstance(option_id, str):
            where = f"{field}.{option_id}"
        if not isinstance(option_id, str) or not OPTION_ID.fullmatch(option_id):
            problems.append(
                Problem(where, "An option's id is lowercase letters, digits and _, starts with a letter, not model_")
            )
            continue
        if option_id in _TAKEN:
            problems.append(Problem(where, f"An option can't have the id {option_id}: choose another name"))
            continue
        if option_id in seen:
            problems.append(Problem(where, "Two options have this id"))
        seen.add(option_id)
        if not isinstance(option_type, str) or option_type not in TYPES:
            known = ", ".join(sorted(TYPES))
            problems.append(Problem(where, f"Unknown option type {option_type!r}. The types: {known}"))
            continue
        if not top_level and option_type in _NOT_IN_GROUPS:
            problems.append(Problem(where, f"A {option_type} option can't be inside a group_list"))
        if not top_level and option_id == ITEM_ID:
            problems.append(Problem(where, "An option in a group_list can't have the id id: that's the item's own"))
        unknown = set(option) - _COMMON - TYPES[option_type]
        if unknown:
            problems.append(Problem(where, f"A {option_type} option has no {', '.join(sorted(unknown))}"))
        if option_type not in _SMALL_OBJECTS and not isinstance(option.get("label"), str):
            problems.append(Problem(where, "Add a label: the text shown next to the field"))
        problems += _check_type(option, option_type, where, top_level, options)
    for index, option in enumerate(options):
        if not isinstance(option, Mapping):
            continue
        show_if = option.get("show_if")
        if show_if is not None:
            others = {known for known in seen if known != option.get("id")}
            named = show_if.get("option") if isinstance(show_if, Mapping) else None
            if not isinstance(named, str) or named not in others:
                problems.append(
                    Problem(f"{field}[{index}].show_if", "show_if names another option of this list in 'option'")
                )
            elif "types" in show_if:
                by = next(o for o in options if isinstance(o, Mapping) and o.get("id") == named)
                types = show_if["types"]
                if set(show_if) != {"option", "types"} or not types or not _texts(types) or by["type"] != "channel":
                    problems.append(
                        Problem(
                            f"{field}[{index}].show_if",
                            "show_if with 'types' is {'option': id of a channel option, 'types': ['pwm']}",
                        )
                    )
                elif option.get("required"):
                    problems.append(
                        Problem(
                            f"{field}[{index}].show_if",
                            "An option that's shown for some types of channel can't be required: look at it in setup()",
                        )
                    )
            elif set(show_if) not in ({"option", "equals"}, {"option", "in"}, {"option", "given"}) or (
                ("in" in show_if and not isinstance(show_if["in"], list)) or show_if.get("given", True) is not True
            ):
                problems.append(
                    Problem(
                        f"{field}[{index}].show_if",
                        "show_if is {'option': id, 'equals': value}, {'option': id, 'in': [values]}, "
                        "{'option': id, 'given': True} for any value or, for a channel, {'option': id, 'types': "
                        "[types]}",
                    )
                )
        keeps_off = option.get("keeps_off")
        if keeps_off is not None and not (
            isinstance(keeps_off, Mapping)
            and set(keeps_off) in ({"option", "equals"}, {"option", "in"})
            and any(isinstance(o, Mapping) and o is not option and o.get("id") == keeps_off["option"] for o in options)
            and isinstance(keeps_off.get("in", []), list)
        ):
            said = "'keeps_off' is {'option': id, 'equals': value} or {'option': id, 'in': [values]}"
            problems.append(Problem(f"{field}.{option.get('id')}", said))
        if "command_of" in option:
            target = next(
                (o for o in options if isinstance(o, Mapping) and o.get("id") == option.get("command_of")), None
            )
            if target is None or target.get("type") != "device":
                problems.append(
                    Problem(f"{field}.{option.get('id')}", "'command_of' names the device option whose command it is")
                )
        if "value_of" in option:
            near = [o for o in (*options, *above) if isinstance(o, Mapping) and o.get("id") == option["value_of"]]
            if not near or near[0].get("type") != "method":
                problems.append(
                    Problem(f"{field}.{option.get('id')}", "'value_of' names the method option whose value it is")
                )
        elif option.get("type") == "text" and "values_in" in option:
            problems.append(Problem(f"{field}.{option.get('id')}", "'values_in' goes with 'value_of'"))
        if "drives" in option or "below_0" in option:
            named = [*(option.get("drives") or ()), option.get("below_0")]
            channels = {o.get("id") for o in options if isinstance(o, Mapping) and o.get("type") == "channel"}
            if not named[:-1] or not {one for one in named if one is not None} <= channels:
                said = "'drives' lists the channel options that get so much, and 'below_0' names one for less than 0"
                problems.append(Problem(f"{field}.{option.get('id')}", said))
        if option.get("type") == "measurement_value":
            here = [o for o in options if isinstance(o, Mapping)]
            target = next((o for o in (*here, *outside) if o.get("id") == option.get("of")), None)
            if target is None or target.get("type") != "measurement":
                problems.append(
                    Problem(f"{field}.{option.get('id')}", "'of' names the measurement option its value belongs to")
                )
            if "holds_within" in option and not any(
                o.get("id") == option["holds_within"] and o.get("type") == "method" for o in here
            ):
                said = "'holds_within' names the method option it's a distance from"
                problems.append(Problem(f"{field}.{option.get('id')}", said))
            past = option.get("goes_past")
            if past is not None and not (
                isinstance(past, Mapping)
                and set(past) in ({"option", "equals"}, {"option", "in"})
                and any(o.get("id") == past["option"] for o in here)
            ):
                said = "'goes_past' is {'option': id, 'equals': value} or {'option': id, 'in': [values]}"
                problems.append(Problem(f"{field}.{option.get('id')}", said))
            if option.get("side", "below") not in ("below", "above"):
                problems.append(Problem(f"{field}.{option.get('id')}", "side is 'below' or 'above', or left out"))
            if option.get("per") and option.get("difference"):
                problems.append(
                    Problem(f"{field}.{option.get('id')}", "It's a difference or something per unit, and not both")
                )
        for key, what in (("values_of", "its values are for"), ("converts_to", "it's converted to")):
            if key in option:
                rest = [o for o in options if isinstance(o, Mapping) and o is not option]
                target = next((o for o in rest if o.get("id") == option.get(key)), None)
                if target is None or target.get("type") != "measurement":
                    problems.append(
                        Problem(f"{field}.{option.get('id')}", f"'{key}' names the measurement option {what}")
                    )
        for key, wanted, what in (
            ("day_begins", "time_of_day", "the time a new day begins at"),
            ("starts_on", "date", "the date it begins on"),
            ("by", "device", "the run it's read by"),
            ("measured_by", "measurement", "the measurement its steps can wait for"),
            ("others_by", "group_list", "the measurements for its other values"),
            ("goes_on_within", "duration", "how long Mycodo can have been off for it to go on by itself"),
        ):
            if option.get("type") == "method" and key in option:
                target = next((o for o in options if isinstance(o, Mapping) and o.get("id") == option[key]), None)
                if target is None or target.get("type") != wanted:
                    problems.append(
                        Problem(f"{field}.{option.get('id')}", f"'{key}' names the {wanted} option with {what}")
                    )
                elif key == "others_by" and not _measures_others(target, option["id"]):
                    problems.append(
                        Problem(
                            f"{field}.{option.get('id')}",
                            "'others_by' names a list of items with a text option whose value_of is this option, and "
                            "a measurement option called measurement",
                        )
                    )
                elif key == "by" and (target.get("modules") != [RUN_MODULE] or not target.get("reads")):
                    problems.append(
                        Problem(
                            f"{field}.{option.get('id')}",
                            f"'by' names a device option with modules [{RUN_MODULE!r}] and reads True",
                        )
                    )
    return problems


def _measures_others(listed: Mapping[str, Any], method: Any) -> bool:
    inside = [one for one in listed.get("options") or () if isinstance(one, Mapping)]
    return any(one.get("value_of") == method for one in inside) and any(
        one.get("id") == "measurement" and one.get("type") == "measurement" for one in inside
    )


def _holds_a_channel(option: Mapping[str, Any]) -> bool:
    """Whether an option is for a channel, or a list with one in it."""
    inside = option.get("options")
    return option.get("type") == "channel" or (
        isinstance(inside, list) and any(isinstance(one, Mapping) and _holds_a_channel(one) for one in inside)
    )


def _texts(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(one, str) for one in value)


def _whole(pattern: str) -> str:
    """A pattern for the whole text, not a part of it."""
    return rf"^(?:{pattern})\z"


def _bad_pattern(pattern: Any) -> str:
    """What's wrong with a pattern, or nothing."""
    if not isinstance(pattern, str):
        return "it's text"
    try:
        # By itself too: "a)|(b" is one only with what's put around it
        for tried in (pattern, _whole(pattern)):
            TypeAdapter(Annotated[str, StringConstraints(pattern=tried)])
    except SchemaError:
        return "it has a mistake, or looks ahead or refers back, which can be checked in validate() instead"
    return ""


def runs_code(options: Any) -> bool:
    """Whether one of these options is for code a user types in."""
    return any(option["type"] == "code" or runs_code(option.get("options", ())) for option in options)


def _bad_step(step: Any, whole: bool) -> bool:
    """A step that is a number, and one that can't be used. What isn't a number is reported elsewhere."""
    if isinstance(step, bool) or not isinstance(step, int | float):
        return False
    return not step > 0 or (whole and step != int(step))


def _check_type(
    option: Mapping[str, Any], option_type: str, where: str, top_level: bool, beside: Sequence[Any] = ()
) -> list[Problem]:
    problems = []
    if option_type in ("select", "multi_select"):
        choices = option.get("choices")
        if not isinstance(choices, list) or not choices:
            problems.append(Problem(where, "Add choices: a list of values, or of {'value': ..., 'label': ...}"))
        elif any(isinstance(choice, Mapping) and "value" not in choice for choice in choices):
            problems.append(Problem(where, "Each choice given as a dict needs a 'value'"))
    for name in ("min", "max", "step", "min_length", "max_length", "min_items", "max_items"):
        if name in option and (isinstance(option[name], bool) or not isinstance(option[name], int | float)):
            problems.append(Problem(where, f"{name} is a number"))
    for name in (
        "controls",
        "holds",
        "live",
        "difference",
        "per",
        "keeps_place",
        "reads",
        "finds",
        "private",
        "only_on_off",
    ):
        if name in option and not isinstance(option[name], bool):
            problems.append(Problem(where, f"{name} is True or False"))
    if option.get("finds") and not top_level:
        problems.append(Problem(where, "finds is for an option of the module itself, not for one in a group_list"))
    if option.get("live") and not top_level:
        problems.append(Problem(where, "live is for the group_list itself, not for an option in it"))
    if option_type == "channel" and option.get("reads") and any(map(option.get, ("controls", "holds", "keeps_off"))):
        problems.append(Problem(where, "A channel that's only read isn't one to control, to hold or to keep off"))
    if option.get("controls") and option.get("holds"):
        problems.append(
            Problem(where, "A channel is one it 'controls' or one it 'holds' for a time: either of the two")
        )
    if option.get("live") and _holds_a_channel(option):
        # What was asked of the one before would go on
        problems.append(Problem(where, "An option for a channel can't be live: another one starts it again"))
    step = option.get("step")
    if _bad_step(step, whole=option_type == "integer"):
        whole = "a whole number " if option_type == "integer" else ""
        problems.append(Problem(where, f"step is {whole}above 0"))
    if "pattern" in option:
        wrong = _bad_pattern(option["pattern"])
        if wrong:
            problems.append(Problem(where, f"pattern isn't a regular expression that can be used: {wrong}"))
    if "typed_in" in option and option["typed_in"] not in list(TYPED_IN):
        problems.append(Problem(where, 'typed_in is "min" or "h": what the time is typed in on the pages'))
    if option.get("language", "python") not in ("python", "shell"):
        problems.append(Problem(where, 'language is "python" or "shell"'))
    for name in ("kinds", "device_kinds", "modules", "types", "addresses"):
        if name in option and not (isinstance(option[name], list) and all(isinstance(v, str) for v in option[name])):
            problems.append(Problem(where, f"{name} is a list of text values"))
    types = option.get("types", [])
    listed = isinstance(types, list) and all(isinstance(value, str) for value in types)
    if option_type == "channel" and listed and not set(types) <= {"on_off", "pwm", "amount"}:
        problems.append(Problem(where, "types can hold on_off, pwm and amount"))
    kinds = option.get("kinds", [])
    if option_type == "method" and _texts(kinds) and not set(kinds) <= {"schedule", "program"}:
        problems.append(Problem(where, "kinds of a method can hold schedule and program"))
    if option_type == "gpio_pin" and "can" in option and option["can"] != "pwm":
        problems.append(Problem(where, 'can is "pwm" or left out'))
    if option_type == "group_list":
        if not isinstance(option.get("item_label", ""), str):
            problems.append(Problem(where, "item_label is a text: what one of the items is called"))
        if not top_level:
            problems.append(Problem(where, "A group_list can't be inside another group_list"))
        else:
            problems += check_options(option.get("options"), f"{where}.options", top_level=False, above=beside)
    return problems


def _field(option: Mapping[str, Any]) -> tuple[Any, Any]:
    """The type a value of this option has, and the value it has when none is given."""
    option_type = option["type"]
    constraints: dict[str, Any] = {}
    annotation: Any
    if option_type in ("text", "multiline_text", "secret", "code", "gpio_pin", "kind", "unit"):
        strings: dict[str, Any] = {}
        if "min_length" in option:
            strings["min_length"] = int(option["min_length"])
        if "max_length" in option:
            strings["max_length"] = int(option["max_length"])
        if "pattern" in option:
            strings["pattern"] = _whole(option["pattern"])
        if option_type == "gpio_pin":
            strings["min_length"] = 1
        annotation = Annotated[str, StringConstraints(**strings)]
    elif option_type == "color":
        annotation = Annotated[str, StringConstraints(pattern="^#[0-9a-fA-F]{6}$")]
    elif option_type in ("integer", "number", "duration", "measurement_value"):
        if "min" in option:
            constraints["ge"] = option["min"]
        elif option_type == "duration":
            constraints["ge"] = 0
        if "max" in option:
            constraints["le"] = option["max"]
        if option_type == "integer" and "step" in option:
            constraints["multiple_of"] = int(option["step"])
        constraints["allow_inf_nan"] = False
        number: type = int if option_type == "integer" else float
        annotation = Annotated[number, BeforeValidator(_number)]
    elif option_type == "boolean":
        annotation = bool
    elif option_type == "select":
        annotation = Literal[tuple(_choice_values(option["choices"]))]
    elif option_type == "multi_select":
        annotation = list[Literal[tuple(_choice_values(option["choices"]))]]  # type: ignore[misc]
    elif option_type == "time_of_day":
        annotation = Annotated[datetime.time, BeforeValidator(_text_only)]
    elif option_type == "date":
        annotation = Annotated[datetime.date, BeforeValidator(_text_only), AfterValidator(_meant)]
    elif option_type == "measurements":
        annotation = list[MeasurementRef]
    elif option_type in REFERENCES:
        annotation = REFERENCES[option_type][1]
    elif option_type in _SMALL_OBJECTS:
        annotation = _SMALL_OBJECTS[option_type]
    else:
        assert option_type == "group_list"
        annotation = list[build_model(f"{option['id']}_item", option["options"], item=True)]  # type: ignore[misc]
    if option_type in _LISTS:
        # min_items is checked when the device is activated (missing_required), not here: a new
        # device starts with an empty list
        if "max_items" in option:
            constraints["max_length"] = int(option["max_items"])
        default = option.get("default", [])
        return annotation, Field(default_factory=lambda: list(default), **constraints)
    # No value yet is allowed while a device is being set up: missing_required() says what's still needed
    return annotation | None, Field(default=option.get("default"), **constraints)


def build_model(name: str, options: Sequence[Mapping[str, Any]], item: bool = False) -> type[BaseModel]:
    """The model that checks values for these options. Unknown options are refused.

    :param item: for an item of a group_list, which has an ID of its own besides its options, given
        when it's first saved and kept when items are reordered
    """
    fields: dict[str, Any] = {option["id"]: _field(option) for option in options}
    if item:
        fields[ITEM_ID] = (
            Annotated[str, StringConstraints(pattern=r"^[0-9a-f-]{32,36}\z")] | None,
            Field(default=None),
        )
    # Not Python's own regular expressions: with those, a user's module could stop the whole process with a
    # pattern like (a+)+b. The time this engine takes grows with the text, whatever the pattern is.
    config = ConfigDict(extra="forbid", frozen=True, validate_default=True, regex_engine="rust-regex")
    model: type[BaseModel] = create_model(name, __config__=config, **fields)
    return model


def validate(model: type[BaseModel], values: Mapping[str, Any]) -> BaseModel:
    """The values as the model, or InvalidOptions saying what's wrong with each option."""
    try:
        return model.model_validate(dict(values))
    except ValidationError as error:
        errors: dict[str, str] = {}
        for detail in error.errors(include_url=False):
            path = ".".join(str(part) for part in detail["loc"])
            message = "No such option" if detail["type"] == "extra_forbidden" else detail["msg"]
            errors.setdefault(path, message)
        raise InvalidOptions(errors) from None


def finished(value: Any) -> Any:
    """Checked options as a module's own process is given them: the same values, without pydantic."""
    if isinstance(value, BaseModel):
        return Values({name: finished(getattr(value, name)) for name in type(value).model_fields})
    return [finished(one) for one in value] if isinstance(value, list) else value


def to_stored(values: BaseModel) -> dict[str, Any]:
    """The values as they're saved: plain JSON."""
    return values.model_dump(mode="json")


def _shown(option: Mapping[str, Any], options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> bool:
    """Whether an option is shown: its show_if holds, and the option that names is shown itself."""
    seen: set[str] = set()
    while True:
        show_if = option.get("show_if")
        if not show_if:
            return True
        value = values.get(show_if["option"])
        if "types" in show_if:
            # Which type the channel has is known to the pages only: they leave out what isn't for it
            holds = bool(value)
        else:
            holds = value in show_if["in"] if "in" in show_if else value == show_if.get("equals")
            if "given" in show_if:
                holds = value not in (None, "", [])
        other = next((found for found in options if found["id"] == show_if["option"]), None)
        # Two options that each wait for the other are never shown
        if not holds or other is None or option["id"] in seen:
            return False
        seen.add(option["id"])
        option = other


def shown_options(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> set[str]:
    """The IDs of the options a form shows for these values: the ones whose show_if holds."""
    return {option["id"] for option in options if _shown(option, options, values)}


def holds(show_if: Mapping[str, Any] | None, options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> bool:
    """Whether the condition of something that goes with these options holds, such as a command's."""
    return _shown({"id": "", "show_if": show_if}, options, values)


def follows_a_method(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> bool:
    """Whether a method is chosen in an option that's shown, which isn't a program that goes by a run."""
    return any(
        option["type"] == "method" and value and shown and not option.get("by")
        for _, option, value, shown in _walk(options, values)
    )


def chosen(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any], option_type: str) -> list[Any]:
    """What the options of a type are set to, also those in a group_list. Not one that's hidden: its value is
    only kept for when it's shown again."""
    return [
        value for _, option, value, shown in _walk(options, values) if option["type"] == option_type and value and shown
    ]


def _walk(
    options: Sequence[Mapping[str, Any]], values: Mapping[str, Any], prefix: str = "", shown: bool = True
) -> Iterator[tuple[str, Mapping[str, Any], Any, bool]]:
    """Every option with its path, its value and whether it's shown, including those in each item of a group_list."""
    for option in options:
        value = values.get(option["id"])
        path = prefix + option["id"]
        option_shown = shown and _shown(option, options, values)
        yield path, option, value, option_shown
        if option["type"] == "group_list" and isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, Mapping):
                    yield from _walk(option["options"], item, f"{path}.{index}.", option_shown)


def controlled(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> list[str]:
    """The IDs of the channels chosen in options declared with ``controls``. Not in one that's hidden."""
    found = [
        str(value["channel"])
        for _, option, value, shown in _walk(options, values)
        if option["type"] == "channel" and option.get("controls") and value and shown
    ]
    return list(dict.fromkeys(found))


def held(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> list[str]:
    """The IDs of the channels chosen in options declared with ``holds``. Not in one that's hidden."""
    found = [
        str(value["channel"])
        for _, option, value, shown in _walk(options, values)
        if option["type"] == "channel" and option.get("holds") and value and shown
    ]
    return list(dict.fromkeys(found))


def kept_off(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> list[str]:
    """The IDs of the channels chosen in options declared with ``keeps_off``, where that says so now. Of saved
    values that may not fit the options any more, those that do."""
    found = []
    for beside, given in _levels(options, values):
        for option in beside:
            chosen = given.get(option["id"])
            if option["type"] != "channel" or not option.get("keeps_off") or not isinstance(chosen, Mapping):
                continue
            if isinstance(chosen.get("channel"), str) and holds(option["keeps_off"], beside, given):
                found.append(chosen["channel"])
    return list(dict.fromkeys(found))


# What a Function does with a channel it has chosen: asks for it, keeps it off, or only looks at it
ASKS, KEEPS_OFF, READS = "asks", "keeps_off", "reads"


def part_of(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any], path: str) -> str:
    """What's done with the channel or the device that's chosen at a path such as ``outputs.1.output``."""
    option: Mapping[str, Any] | None = None
    for part in path.split("."):
        if part.isdigit():
            items = values.get(option["id"]) if option is not None else None
            item = items[int(part)] if isinstance(items, list) and int(part) < len(items) else None
            values = item if isinstance(item, Mapping) else {}
            options = option.get("options", []) if option is not None else []
            continue
        option = next((one for one in options if one["id"] == part), None)
        if option is None:
            return ASKS
    if option is None or option.get("reads"):
        return READS
    return KEEPS_OFF if option.get("keeps_off") and holds(option["keeps_off"], options, values) else ASKS


def _levels(
    options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]
) -> Iterator[tuple[Sequence[Mapping[str, Any]], Mapping[str, Any]]]:
    """The options with their values, and those of each item of a group_list with the item's."""
    yield options, values
    for option in options:
        items = values.get(option["id"])
        if option["type"] == "group_list" and isinstance(items, list) and _shown(option, options, values):
            yield from ((option["options"], item) for item in items if isinstance(item, Mapping))


def references(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> list[Reference]:
    """Everything the saved values point at, each with the path of its option."""
    found = []
    for path, option, value, _ in _walk(options, values):
        if option["type"] not in REFERENCES or not value:
            continue
        target = REFERENCES[option["type"]][0]
        if option["type"] == "measurements":
            found += [Reference(f"{path}.{index}", target, item[target]) for index, item in enumerate(value)]
        else:
            found.append(Reference(path, target, value[target]))
    return found


@dataclass(frozen=True, slots=True)
class Chosen:
    """A method that's picked in an option, with what the options beside it say of how it's gone by."""

    method: str
    # For its program: the time of day a new day begins at, and the date it begins on
    day_begins: datetime.time | None = None
    starts_on: datetime.date | None = None
    # Whether another program that's picked goes on at the place of the one before
    keeps_place: bool = False
    # The ID of the run it's read by. Without one it's at a place of its own.
    by: str = ""
    # For a program with steps that wait for the measurement: the ID of the one they wait for, and for how many
    # seconds Mycodo can have been off for it to go on by itself
    measured_by: str = ""
    goes_on_within: float = GOES_ON_WITHIN
    # Which of its program's values are gone by, by their IDs, where that's not its own: each with the path of the
    # option that says so. And for one that measures: what's measured for them, by the ID of each.
    values: tuple[tuple[str, str], ...] = ()
    others_by: tuple[tuple[str, str], ...] = ()

    @property
    def other_values(self) -> set[str]:
        """The IDs of the program's values that are gone by beside its own."""
        return {value for _, value in self.values}


def _chosen(
    option: Mapping[str, Any], method: str, beside: Sequence[Mapping[str, Any]], values: Mapping[str, Any]
) -> Chosen:
    shown = shown_options(beside, values)

    def given(key: str) -> Any:
        return values.get(option[key]) if option.get(key) in shown else None

    begins, on, by = given("day_begins"), given("starts_on"), given("by")
    measured_by, within = given("measured_by"), given("goes_on_within")
    values_of = [
        (str(one["id"]), str(values[one["id"]]))
        for one in beside
        if one.get("value_of") == option["id"] and one["id"] in shown and values.get(one["id"])
    ]
    others = []
    listed = next((one for one in beside if one["id"] == option.get("others_by")), None)
    named = next((one["id"] for one in (listed or {}).get("options", ()) if one.get("value_of") == option["id"]), "")
    for index, item in enumerate(given("others_by") or ()):
        if item.get(named):
            values_of.append((f"{option['others_by']}.{index}.{named}", str(item[named])))
            if item.get("measurement"):
                others.append((str(item[named]), str(item["measurement"]["measurement"])))
    return Chosen(
        method,
        datetime.time.fromisoformat(begins) if begins else None,
        datetime.date.fromisoformat(on) if on else None,
        bool(option.get("keeps_place")),
        str(by["device"]) if by else "",
        str(measured_by["measurement"]) if measured_by else "",
        float(within) if isinstance(within, int | float) else GOES_ON_WITHIN,
        tuple(values_of),
        tuple(others),
    )


def fill_programs(
    options: Sequence[Mapping[str, Any]], values: dict[str, Any], runs: Callable[[str], Sequence[str]]
) -> None:
    """Fill in the programs that go by a run (``by``), in place: what was chosen where the run has that, and else the
    run's own program. None without a run.

    :param runs: the IDs of the programs that a run has, by its ID: its own, and those in step with it
    """
    for option in options:
        if option["type"] == "group_list":
            for item in values.get(option["id"]) or ():
                if isinstance(item, dict):
                    fill_programs(option["options"], item, runs)
        if option["type"] != "method" or not option.get("by"):
            continue
        run, had = values.get(option["by"]), values.get(option["id"])
        has = list(runs(str(run.get("device")))) if isinstance(run, Mapping) else []
        if not isinstance(had, Mapping) or had.get("method") not in has:
            values[option["id"]] = {"method": has[0]} if has else None


def goes_by(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any], run: str) -> dict[str, str]:
    """The options with a program that goes by a run, as ``methods_chosen()`` names them, and the ID of each program,
    or nothing where it has none yet. Not one that's hidden."""
    found = {}
    for path, option, value, shown in _walk(options, values):
        if option["type"] != "method" or not option.get("by") or not shown:
            continue
        parts, among = path.split("."), values
        if len(parts) == 3:
            among = values[parts[0]][int(parts[1])]
            parts[1] = str(among.get(ITEM_ID) or parts[1])
        by = among.get(option["by"])
        if isinstance(by, Mapping) and by.get("device") == run:
            found[".".join(parts)] = str(value["method"]) if value else ""
    return found


def methods_chosen(
    options: Sequence[Mapping[str, Any]], values: Mapping[str, Any], hidden: bool = False
) -> dict[str, Chosen]:
    """The methods that are picked, by the option. Not in one that's hidden: it isn't in use. Nor one that's only
    listed beside a program (``in_step``), which what goes by that reads.

    :param hidden: also in those

    An option in a list is named with its item's own ID (``zones.<id>.method``), so it's the same one when
    the items are put in another order.
    """
    found = {}
    for path, option, value, shown in _walk(options, values):
        if option["type"] != "method" or not value or not (shown or hidden) or option.get("in_step"):
            continue
        parts, beside, among = path.split("."), options, values
        if len(parts) == 3:
            among = values[parts[0]][int(parts[1])]
            beside = next(one["options"] for one in options if one["id"] == parts[0])
            parts[1] = str(among.get(ITEM_ID) or parts[1])
        found[".".join(parts)] = _chosen(option, str(value["method"]), beside, among)
    return found


def measured_alike(
    options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]
) -> Iterator[tuple[str, Mapping[str, Any], str, str, str]]:
    """What's chosen in each option whose values have to fit a measurement that's chosen in another
    (``values_of``, ``converts_to``): the option's path and declaration, the ID of what's chosen, the measurement's
    ID, and for a method which of its values is gone by. Not in an option that's hidden, nor while no measurement is
    chosen."""
    for path, option, value, shown in _walk(options, values):
        named = option.get("values_of") or option.get("converts_to")
        if not named or not value or not shown:
            continue
        measurement = get_path(values, f"{path.rpartition('.')[0]}.{named}".lstrip("."))
        if measurement:
            which = value_of(options, values, path) if option["type"] == "method" else ""
            yield path, option, str(value[option["type"]]), str(measurement["measurement"]), which


def value_of(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any], path: str) -> str:
    """Which value of a method that's picked at a path is gone by, in an option beside it. Not those that say for
    themselves what they're in (``values_in``), such as a power beside a setpoint."""
    before, _, name = path.rpartition(".")
    for at, option, value, shown in _walk(options, values):
        if option.get("value_of") == name and "values_in" not in option and at.rpartition(".")[0] == before:
            return str(value) if value and shown else ""
    return ""


def given_in(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> Iterator[tuple[str, str, str, str]]:
    """The methods that have to give values of one unit (``values_in``), or on and off: the option's path, the
    method's ID, the unit, and which of its values that's about. Not in an option that's hidden."""
    for path, option, value, shown in _walk(options, values):
        if not (option.get("values_in") and value and shown):
            continue
        if option["type"] == "method":
            yield path, str(value["method"]), str(option["values_in"]), value_of(options, values, path)
        elif method := get_path(values, f"{path.rpartition('.')[0]}.{option['value_of']}".lstrip(".")):
            yield path, str(method["method"]), str(option["values_in"]), str(value)


def missing_required(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> list[str]:
    """The paths of options a device can't be activated without: required ones with no value, and
    lists with fewer items than their min_items. An option hidden by its show_if isn't needed."""
    missing = []
    for path, option, value, shown in _walk(options, values):
        if not shown:
            continue
        empty = option.get("required") and (value is None or value == "" or value == [])
        too_few = "min_items" in option and len(value or []) < option["min_items"]
        if empty or too_few:
            missing.append(path)
    return missing


def option_at(options: Sequence[Mapping[str, Any]], path: str) -> Mapping[str, Any] | None:
    """The declaration of the option at a path such as ``conditions.2.measurement`` or ``sensors.0``."""
    parts = [part for part in path.split(".") if not part.isdigit()]
    found: Mapping[str, Any] | None = None
    for part in parts:
        found = next((option for option in options if option["id"] == part), None)
        if found is None:
            return None
        options = found.get("options", [])
    return found


def paths_of_type(options: Sequence[Mapping[str, Any]], values: Mapping[str, Any], option_type: str) -> list[str]:
    return [path for path, option, _, _ in _walk(options, values) if option["type"] == option_type]


def get_path(values: Mapping[str, Any], path: str) -> Any:
    current: Any = values
    for part in path.split("."):
        if current is None:
            return None
        current = current[int(part)] if part.isdigit() else current.get(part)
    return current


def by_its_place(values: Mapping[str, Any], path: str) -> str:
    """The path of an option as ``set_path()`` takes it, from one that names an item of a list by its ID, as
    ``methods_chosen()`` does."""
    parts = path.split(".")
    if len(parts) == 3:
        ids = [str(item.get(ITEM_ID) or index) for index, item in enumerate(values[parts[0]])]
        parts[1] = str(ids.index(parts[1]))
    return ".".join(parts)


def set_path(values: dict[str, Any], path: str, value: Any) -> None:
    """Set the value at a path, in place."""
    parts = path.split(".")
    current: Any = values
    for part in parts[:-1]:
        current = current[int(part)] if part.isdigit() else current[part]
    last = parts[-1]
    if last.isdigit():
        current[int(last)] = value
    else:
        current[last] = value
