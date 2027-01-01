"""Checking a module's declaration: everything wrong with it, each with where and what to change."""

import math
import re
from collections.abc import Collection, Mapping
from typing import Any

from mycodo.isolation.libraries import LibraryError, needs_of
from mycodo.module.base import API_VERSION
from mycodo.module.loading import Problem
from mycodo.module.tracking import WAIT_FOR_CLOCK
from mycodo.registry import pre_output
from mycodo.registry.options import InvalidOptions, build_model, check_options, validate
from mycodo.text import all_sound
from mycodo.units import UnitError, Units

KINDS = ("input", "output", "function", "action")
MODULE_ID = re.compile("[a-z0-9][a-z0-9_]*")
METHOD_NAME = re.compile("[a-z][a-z0-9_]*")
INTERFACES = {"i2c", "spi", "uart", "gpio", "1wire", "bluetooth", "network", "usb", "none"}
CHANNEL_TYPES = {"on_off", "pwm", "amount"}
# Units of a measurement stored only when it changes: never negative, so -1 can say "not known"
ON_CHANGE_UNITS = {"bool", "percent"}
ACTION_PARENTS = {"function", "input"}

_COMMON = {
    "kind", "id", "name", "manufacturer", "description", "guide", "period_help", "links", "interfaces", "dependencies",
    "options", "channel_options", "commands", "options_version", "requires_api", "period", "environment",
}  # fmt: skip
_BY_KIND = {
    "input": {"measurements", "listens", "measurements_from"},
    "output": {"channels", "measurements", "look_every"},
    "function": {"measurements", "actions", "on_change", "clock"},
    "action": {"applies_to", "time_limit", "takes"},
}
# Lists of Actions one Function can have, and the longest one run of an Action can be let take: a day
LISTS_MOST, TIME_LIMIT_MAX = 10, 86400.0


# A declaration is read by the daemon and the web server, also a user's: how deep it can go, how many
# values it can have, and how much text
DEEPEST, VALUES_MOST, TEXT_MOST = 20, 5000, 256 * 1024
# The largest whole number anywhere in it: what the database holds
WHOLE_MOST = 2**63 - 1
# Seconds between two runs at most: times that far ahead can still be worked out
PERIOD_MAX = 10 * 366 * 86400.0


def _too_much(declaration: Any) -> str:
    """What a declaration has too much of, or nothing."""
    waiting, values, text = [(declaration, 1)], 0, 0
    while waiting:
        value, depth = waiting.pop()
        values += 1
        if isinstance(value, str | bytes):
            text += len(value)
        elif isinstance(value, Mapping | list | tuple):
            if depth >= DEEPEST:
                return f"It goes deeper than {DEEPEST} levels"
            if isinstance(value, Mapping):
                waiting += [(key, depth + 1) for key in value]
                value = list(value.values())
            waiting += [(one, depth + 1) for one in value]
        if values + len(waiting) > VALUES_MOST:
            return f"It has more than {VALUES_MOST} values"
        if text > TEXT_MOST:
            return f"It has more than {TEXT_MOST // 1024} kB of text"
    return ""


def _too_large(declaration: Any) -> bool:
    """Whether a whole number in a declaration is more than can be stored. Its depth and size were looked at."""
    waiting = [declaration]
    while waiting:
        value = waiting.pop()
        if isinstance(value, int):
            if abs(value) > WHOLE_MOST:
                return True
        elif isinstance(value, Mapping):
            waiting += [*value, *value.values()]
        elif isinstance(value, list | tuple):
            waiting += value
    return False


def check_declaration(declaration: Any, units: Units) -> list[Problem]:
    """Everything wrong with a module's MODULE dict. An empty list means it can be used."""
    if not isinstance(declaration, Mapping):
        return [Problem("MODULE", "MODULE is a dict: MODULE = {'kind': 'input', 'id': ..., 'name': ...}")]
    if too_much := _too_much(declaration):
        return [Problem("MODULE", too_much)]
    if not all_sound(declaration):
        # Not said with the text itself: that couldn't be shown either
        return [Problem("MODULE", "A text in it has half a character (a lone surrogate), which can't be shown")]
    if _too_large(declaration):
        # Not said with the number itself: that can be thousands of digits
        return [Problem("MODULE", "A whole number in it is too large to be stored: 64 bits is the most")]
    kind = declaration.get("kind")
    if kind not in KINDS:
        return [Problem("kind", f"kind is one of {', '.join(KINDS)}, not {kind!r}")]
    problems: list[Problem] = []

    def problem(field: str, message: str) -> None:
        problems.append(Problem(field, message))

    if not all(isinstance(key, str) for key in declaration):
        return [Problem("MODULE", "MODULE's field names are text")]
    for unknown in sorted(set(declaration) - _COMMON - _BY_KIND[kind]):
        problem(unknown, f"A module of kind {kind} has no field with this name. Is it misspelled?")
    module_id = declaration.get("id")
    if not isinstance(module_id, str) or not MODULE_ID.fullmatch(module_id):
        problem("id", "The module's id is lowercase letters, digits and _, such as bme280")
    if not isinstance(declaration.get("name"), str) or not declaration["name"].strip():
        problem("name", "Add a name: what the module is called in the list of modules")
    for field in ("manufacturer", "description", "period_help"):
        if field in declaration and not isinstance(declaration[field], str):
            problem(field, "This is text")
    if not _texts(declaration.get("guide", [])):
        problem("guide", "guide is a list of texts, one for each paragraph")
    links = declaration.get("links", {})
    if not isinstance(links, Mapping) or not all(
        isinstance(label, str) and (isinstance(link, str) or _texts(link)) for label, link in links.items()
    ):
        problem("links", "links is a dict of addresses, or lists of them, such as {'datasheet': 'https://...'}")
    interfaces = declaration.get("interfaces", [])
    if not _texts(interfaces) or not set(interfaces) <= INTERFACES:
        problem("interfaces", f"interfaces is a list that can hold: {', '.join(sorted(INTERFACES))}")
    dependencies = declaration.get("dependencies", [])
    if not isinstance(dependencies, list) or not all(
        isinstance(dependency, Mapping) and ("pip" in dependency or "apt" in dependency) for dependency in dependencies
    ):
        problem("dependencies", "dependencies is a list of {'pip': name, 'imports': module} or {'apt': name}")
    else:
        try:
            needs_of(declaration)
        except LibraryError as error:
            problem("dependencies", str(error))
    if declaration.get("environment", "shared") not in ("shared", "own"):
        problem("environment", "environment is 'own' for a module that has its libraries to itself, or 'shared'")
    version = declaration.get("options_version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        problem("options_version", "options_version is a whole number, 1 or more")
    requires = declaration.get("requires_api", [API_VERSION])
    if not isinstance(requires, list) or not all(isinstance(number, int) for number in requires):
        problem("requires_api", "requires_api is a list of API versions, such as [1]")
    elif API_VERSION not in requires:
        problem("requires_api", f"The module is for API version {requires}; this Mycodo has API version {API_VERSION}")
    period = declaration.get("period")
    if period is not None and (
        isinstance(period, bool) or not isinstance(period, int | float) or not 0 < period <= PERIOD_MAX
    ):
        problem("period", "period is a number of seconds above 0, and 10 years at most")
    if "period" in declaration and period is None and kind != "function":
        problem("period", "Only a Function can have None for its period: it says itself when it's run again")

    for field in ("options", "channel_options"):
        if field in declaration:
            found = check_options(declaration[field], field)
            problems += found
            if not found:
                problems += check_defaults(declaration[field], field)
    problems += _check_commands(declaration.get("commands", []), declaration.get("options", []))
    problems += _check_waiting(declaration)
    if kind != "function":
        problems += _only_for_functions(declaration)

    if kind == "input":
        if not isinstance(declaration.get("listens", False), bool):
            problem("listens", "listens is True or False")
        if pre_output.has_it(declaration):
            problems += _check_reserved(declaration.get("options", []))
        listed = declaration.get("measurements_from")
        if listed is not None:
            problems += _check_listed(listed, declaration.get("options", []))
        # Measurements the user lists take the place of declared ones
        problems += _check_measurements(declaration.get("measurements", []), units, required=listed is None)
    elif kind == "output":
        channels = _check_channels(declaration.get("channels"), problems, _booleans(declaration))
        problems += _check_measurements(declaration.get("measurements", []), units, channels=channels)
        if "look_every" in declaration and not _is_option(declaration, declaration["look_every"], "duration"):
            problem("look_every", "look_every names a duration option of the module: how often its get() is asked")
    elif kind == "function":
        problems += _check_lists(declaration.get("actions", False))
        if not isinstance(declaration.get("on_change", False), bool):
            problem("on_change", "on_change is True or False")
        if "clock" in declaration:
            clock = declaration["clock"]
            named = clock if isinstance(clock, list) else [clock]
            if not named or not all(_is_option(declaration, one, "boolean") for one in named):
                said = "clock names a boolean option of the module, or several in a list: whether to wait until the "
                problem("clock", said + "clock is right")
        listed = declaration.get("options", [])
        methods = [
            one.get("id")
            for one in (listed if isinstance(listed, list) else [])
            if isinstance(one, Mapping) and one.get("type") in ("method", "measurement")
        ]
        problems += _check_measurements(declaration.get("measurements", []), units, methods=methods)
    else:
        applies_to = declaration.get("applies_to")
        if not _texts(applies_to) or not applies_to or not set(applies_to) <= ACTION_PARENTS:
            problem("applies_to", "applies_to lists what the Action can be added to: 'function', 'input' or both")
        limit = declaration.get("time_limit")
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int | float) or not 0 < limit <= TIME_LIMIT_MAX
        ):
            problem("time_limit", "time_limit is a number of seconds above 0, and a day at most")
        if "takes" in declaration:
            if not _is_option(declaration, declaration["takes"], "duration"):
                problem("takes", "takes names a duration option of the module: how long one run takes")
            elif limit is not None:
                problem("takes", "An Action has a time_limit, or takes as long as an option says, not both")
    return problems


def _check_reserved(options: Any) -> list[Problem]:
    """What an Input can't call its own options."""
    names = [one.get("id") for one in options if isinstance(one, Mapping)] if isinstance(options, list) else []
    why = "{} is an option that Mycodo gives every Input that measures by itself: use another id"
    return [Problem("options", why.format(one["id"])) for one in pre_output.OPTIONS if one["id"] in names]


def _is_option(declaration: Mapping[str, Any], name: Any, type_: str) -> bool:
    """Whether one of a module's options has this id, and this type."""
    options = declaration.get("options", [])
    listed = options if isinstance(options, list) else []
    named = [one for one in listed if isinstance(one, Mapping) and one.get("id") == name]
    return bool(named) and named[0].get("type") == type_


def _check_lists(actions: Any) -> list[Problem]:
    """A Function's lists of Actions: True for one, or each with an id and a label."""
    wrong = [Problem("actions", "actions is True or False, or a list of {'id': ..., 'label': ...}, one for each list")]
    if isinstance(actions, bool):
        return []
    if not isinstance(actions, list) or not actions or len(actions) > LISTS_MOST:
        return wrong
    ids = []
    for one in actions:
        if not isinstance(one, Mapping) or not {"id", "label"} <= set(one) <= {"id", "label", "help", "undoes"}:
            return wrong
        if not isinstance(one["id"], str) or not METHOD_NAME.fullmatch(one["id"]):
            return [Problem("actions", "A list's id is lowercase letters, digits and _, and begins with a letter")]
        if not isinstance(one["label"], str) or not one["label"].strip():
            return [Problem("actions", "Each list has a label: what a user reads above it")]
        if not isinstance(one.get("help", ""), str):
            return [Problem("actions", "A list's help is a text")]
        ids.append(one["id"])
    if len(set(ids)) != len(ids):
        return [Problem("actions", "Two lists have the same id")]
    if any("undoes" in one and (one["undoes"] not in ids or one["undoes"] == one["id"]) for one in actions):
        return [Problem("actions", "undoes names another of the lists by its id")]
    return []


def _texts(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def check_defaults(options: list[Mapping[str, Any]], field: str) -> list[Problem]:
    """The defaults have to be values the options themselves accept, also inside the items of a group_list."""
    problems = []
    try:
        validate(build_model("defaults", options), {})
    except InvalidOptions as error:
        problems += [Problem(f"{field}.{path}", f"The default isn't a value this option accepts: {message}")
                     for path, message in error.errors.items()]  # fmt: skip
    except Exception as error:  # a declaration pydantic can't make a model from
        return [Problem(field, f"These options can't be used: {error}")]
    for option in options:
        if option["type"] == "group_list":
            problems += check_defaults(option["options"], f"{field}.{option['id']}.options")
    return problems


def _only_for_functions(declaration: Mapping[str, Any]) -> list[Problem]:
    problems = []
    for field in ("options", "channel_options"):
        given = declaration.get(field, [])
        listed = [one for one in given if isinstance(one, Mapping)] if isinstance(given, list) else []
        inside = [
            item
            for one in listed
            if isinstance(one.get("options"), list)
            for item in one["options"]
            if isinstance(item, Mapping)
        ]
        for option in listed + inside:
            for name in ("controls", "holds", "keeps_off", "live"):
                if name in option:
                    problems.append(Problem(f"{field}.{option.get('id')}", f"{name} is for a Function's options"))
    return problems


def _check_waiting(declaration: Mapping[str, Any]) -> list[Problem]:
    """The option of a tracked value that says to wait for the clock does that only when ``clock`` names it."""
    options = declaration.get("options", [])
    ids = [str(one.get("id")) for one in options if isinstance(one, Mapping)] if isinstance(options, list) else []
    clock = declaration.get("clock")
    named = clock if isinstance(clock, list) else [clock]
    return [
        Problem(
            f"options.{one}",
            "clock doesn't name this option, so it does nothing. Name it there, or give tracking.options() "
            "wait_for_clock=False. With several tracked values, clock is a list",
        )
        for one in ids
        if one.endswith(WAIT_FOR_CLOCK) and f"{one.removesuffix(WAIT_FOR_CLOCK)}_source" in ids and one not in named
    ]


def _check_commands(commands: Any, options: Any) -> list[Problem]:
    if not isinstance(commands, list):
        return [Problem("commands", "commands is a list of {'id': ..., 'label': ...}")]
    problems = []
    seen = set()
    for index, command in enumerate(commands):
        where = f"commands[{index}]"
        if not isinstance(command, Mapping) or not isinstance(command.get("id"), str):
            problems.append(Problem(where, "A command is a dict with an id and a label"))
            continue
        where = f"commands.{command['id']}"
        if not METHOD_NAME.fullmatch(command["id"]) or command["id"] in seen:
            problems.append(Problem(where, "A command's id is the name of its method, and used once"))
        seen.add(command["id"])
        if not isinstance(command.get("label"), str):
            problems.append(Problem(where, "Add a label: the text on the command's button"))
        if set(command) - {"id", "label", "help", "confirm", "fields", "show_if", "advanced"}:
            text = "A command has an id, a label, and optionally help, confirm, fields, show_if and advanced"
            problems.append(Problem(where, text))
        if not isinstance(command.get("advanced", False), bool):
            problems.append(Problem(where, "advanced is True or False"))
        if "show_if" in command and not _names_an_option(command["show_if"], options):
            text = "show_if is {'option': id of an option of the module, 'equals': value}, or 'in': [values]"
            problems.append(Problem(where, text))
        if not isinstance(command.get("help", ""), str):
            problems.append(Problem(where, "A command's help is a text"))
        if "fields" in command:
            problems += check_options(command["fields"], f"{where}.fields", around=options)
    return problems


def _names_an_option(show_if: Any, options: Any) -> bool:
    if not isinstance(show_if, Mapping) or set(show_if) not in ({"option", "equals"}, {"option", "in"}):
        return False
    known = [option.get("id") for option in options if isinstance(option, Mapping)] if isinstance(options, list) else []
    return show_if["option"] in known and ("in" not in show_if or isinstance(show_if["in"], list))


def _booleans(declaration: Mapping[str, Any]) -> set[Any]:
    """The ids of the options that are on or off, of the module and of each channel."""
    listed = [declaration.get(field) for field in ("options", "channel_options")]
    options = [option for one in listed if isinstance(one, list) for option in one if isinstance(option, Mapping)]
    return {option["id"] for option in options if option.get("type") == "boolean" and isinstance(option.get("id"), str)}


def _check_channels(channels: Any, problems: list[Problem], booleans: set[Any]) -> set[int]:
    if not isinstance(channels, list) or not channels:
        problems.append(Problem("channels", "An Output lists its channels: [{'channel': 0, 'type': 'on_off'}]"))
        return set()
    numbers: set[int] = set()
    for index, channel in enumerate(channels):
        where = f"channels[{index}]"
        if not isinstance(channel, Mapping):
            problems.append(Problem(where, "A channel is a dict with a channel number and a type"))
            continue
        number = channel.get("channel")
        if isinstance(number, bool) or not isinstance(number, int) or number < 0 or number in numbers:
            problems.append(Problem(where, "channel is a whole number, 0 or more, used once"))
        else:
            numbers.add(number)
        if channel.get("type") not in CHANNEL_TYPES:
            problems.append(Problem(where, f"type is one of {', '.join(sorted(CHANNEL_TYPES))}"))
        if "level" in channel:
            level = channel["level"]
            if channel.get("type") != "amount":
                problems.append(Problem(where, "level is for a channel of type amount"))
            elif not isinstance(level, bool) and not (isinstance(level, str) and level in booleans):
                problems.append(Problem(where, "level is True, False, or the id of a boolean option"))
        if set(channel) - {"channel", "type", "name", "level"}:
            problems.append(Problem(where, "A channel has a channel number, a type, and optionally a name and level"))
    return numbers


def _is_range(given: Any) -> bool:
    if not isinstance(given, list | tuple) or len(given) != 2:
        return False
    for end in given:
        if end is not None and (isinstance(end, bool) or not isinstance(end, int | float) or not math.isfinite(end)):
            return False
    low, high = given
    return (low is not None or high is not None) and (low is None or high is None or low < high)


def _check_listed(listed: Any, options: Any) -> list[Problem]:
    """measurements_from names a group_list whose items say a kind and a unit: each item is a measurement."""
    target = (
        next(
            (one for one in options if isinstance(one, Mapping) and one.get("id") == listed),
            None,
        )
        if isinstance(options, list)
        else None
    )
    if not isinstance(listed, str) or target is None or target.get("type") != "group_list":
        return [Problem("measurements_from", "measurements_from names a group_list option of the module")]
    inside = {one.get("id"): one.get("type") for one in target.get("options", []) if isinstance(one, Mapping)}
    if inside.get("kind") != "kind" or inside.get("unit") != "unit":
        return [
            Problem(
                "measurements_from",
                "The items of the list measurements_from names have an option kind of type kind and unit of type unit",
            )
        ]
    return []


def _check_measurements(
    measurements: Any,
    units: Units,
    required: bool = False,
    channels: set[int] | None = None,
    methods: Collection[Any] = (),
) -> list[Problem]:
    if not isinstance(measurements, list) or (required and not measurements):
        example = "[{'channel': 0, 'kind': 'temperature', 'unit': 'celsius'}]"
        return [Problem("measurements", f"measurements lists what the module records: {example}")]
    problems = []
    numbers: set[int] = set()
    for index, measurement in enumerate(measurements):
        where = f"measurements[{index}]"
        if not isinstance(measurement, Mapping):
            problems.append(Problem(where, "A measurement is a dict with a channel, a kind and a unit"))
            continue
        number = measurement.get("channel")
        if isinstance(number, bool) or not isinstance(number, int) or number < 0 or number in numbers:
            problems.append(Problem(where, "channel is a whole number, 0 or more, used by one measurement"))
        else:
            numbers.add(number)
            if channels is not None and number not in channels:
                problems.append(Problem(where, f"There is no channel {number} in channels"))
        known = True
        for field, lookup, listing in (("kind", units.kind, "kinds"), ("unit", units.unit, "units")):
            given = measurement.get(field)
            try:
                if not isinstance(given, str):
                    raise UnitError
                lookup(given)
            except UnitError:
                known = False
                problems.append(Problem(where, f"Unknown {field} {given!r}. The {listing} are listed in the manual"))
        if known:
            # Temperature in percent is a mistake. A kind without a dimension takes any unit.
            kind = units.kind(measurement["kind"])
            dimension = units.dimensions.get(kind.dimension or "")
            if dimension is not None and not units.convertible(measurement["unit"], dimension.storage_unit):
                problems.append(
                    Problem(
                        where,
                        f"{measurement['kind']} isn't measured in {measurement['unit']}. Its units: "
                        f"{', '.join(dimension.units)}",
                    )  # fmt: skip
                )
        if "values_of" in measurement and measurement["values_of"] not in methods:
            problems.append(Problem(where, "values_of names an option of type method or measurement of the module"))
        if set(measurement) - {"channel", "kind", "unit", "name", "help", "enabled", "on_change", "range", "values_of"}:
            problems.append(
                Problem(
                    where,
                    "A measurement has a channel, a kind, a unit, and optionally name, help, enabled, on_change, range",
                )
            )
        if not isinstance(measurement.get("help", ""), str):
            problems.append(Problem(where, "A measurement's help is a text"))
        if "range" in measurement and not _is_range(measurement["range"]):
            problems.append(
                Problem(where, "range is the lowest and highest value it can have: [-40, 125], or None for no limit")
            )
        for flag in ("enabled", "on_change"):
            if flag in measurement and not isinstance(measurement[flag], bool):
                problems.append(Problem(where, f"{flag} is True or False"))
        if measurement.get("on_change") is True and measurement.get("unit") not in ON_CHANGE_UNITS:
            # A negative value of one stored when it changes says it isn't known from then
            problems.append(Problem(where, "on_change is for a state, in bool or percent, which is never negative"))
    return problems
