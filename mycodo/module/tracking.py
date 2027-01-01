"""Setpoint tracking: a value a Function goes by, which a user sets to a number, a schedule, a program or a
measurement.

A controller declares the options with one call and asks for the value with another::

    from mycodo.module import Function, tracking

    MODULE = {
        ...
        "clock": "setpoint_wait_for_clock",
        "options": [
            {"id": "measurement", "type": "measurement", "label": "Measurement", "required": True},
            *tracking.options("setpoint", of="measurement"),
        ],
    }

    class Controller(Function):
        def run(self):
            setpoint = self.tracked("setpoint")
            if setpoint.what == "value":
                ...

The answer is the same as a method's, whichever of the four is chosen (see ``self.method()``), and its
value is in the storage unit of the measurement that's named in ``of``.
"""

import dataclasses
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mycodo.methods import Answer, Is
from mycodo.module.program import RUN_MODULE

if TYPE_CHECKING:
    from mycodo.module.base import Context

NUMBER, SCHEDULE, PROGRAM, MEASUREMENT = "number", "schedule", "program", "measurement"
# Seconds a measurement that's followed can be old, until a user sets something else
MAX_AGE = 120
# How the ID of the option ends that says whether to wait until the clock is right
WAIT_FOR_CLOCK = "_wait_for_clock"
# Of the ones with the schedule, with the Function that runs the program, and with its program
METHOD, RUN, ITS_PROGRAM = "_method", "_run", "_program"
# Of the one with which of a program's values it is, and of the one that says that it's the program's own where a step
# has none of those
VALUE, OR_OWN = "_value", "_or_own"

Convert = Callable[[float], float]


def of_a_run(run: str, program: str, show_if: dict[str, Any], gives: dict[str, Any]) -> list[dict[str, Any]]:
    """The options for going by a program that a Run a Program Function runs: which Function, and which of its
    programs. The second is filled in by Mycodo, and only asked for where there are several.

    :param run: the option's ID, as the one after it
    :param gives: what the program's values have to be, as a method declares it
    """
    return [
        {
            "id": run,
            "type": "device",
            "kinds": ["function"],
            "modules": [RUN_MODULE],
            "reads": True,
            "required": True,
            "label": "Run by",
            "show_if": show_if,
            "help": "The Run a Program Function with the program. It takes the program through its steps, and has the "
            "buttons to freeze it, to stop it and to go on. This then goes by the step that it's in.",
        },
        {
            "id": program,
            "type": "method",
            "kinds": ["program"],
            "by": run,
            "required": True,
            "label": "Which of its programs",
            "show_if": show_if,
            **gives,
        },
    ]


def options(
    name: str, *, of: str, label: str = "Setpoint", section: str = "", wait_for_clock: bool = True
) -> list[dict[str, Any]]:
    """The options for a value that can be a number, a schedule, a program or a measurement. All of them are taken
    up while the Function runs.

    With ``wait_for_clock`` there's one among them that says whether to wait until the system's clock is right,
    and the module names it: ``"clock": "<name>_wait_for_clock"``. A module names one option there. So one with
    several such values leaves it out of each, declares a boolean option of its own that's for all of them, and
    names that.

    :param name: the ID of the option with the number. The others' IDs begin with it
    :param of: the ID of the option with the measurement that the value is one of
    """

    def shown(*sources: str) -> dict[str, Any]:
        named = {"option": f"{name}_source"}
        return named | ({"in": list(sources)} if len(sources) > 1 else {"equals": sources[0]})

    declared: list[dict[str, Any]] = [
        {
            "id": f"{name}_source",
            "type": "select",
            "label": f"{label} from",
            "choices": [
                {"value": NUMBER, "label": "A number"},
                {"value": SCHEDULE, "label": "A schedule"},
                {"value": PROGRAM, "label": "A program"},
                {"value": MEASUREMENT, "label": "Another measurement"},
            ],
            "default": NUMBER,
        },
        {
            "id": name,
            "type": "measurement_value",
            "of": of,
            "label": label,
            "required": True,
            "show_if": shown(NUMBER),
        },
        {
            "id": f"{name}{METHOD}",
            "type": "method",
            "kinds": ["schedule"],
            "values_of": of,
            "label": "Schedule",
            "required": True,
            "show_if": shown(SCHEDULE),
        },
        *of_a_run(f"{name}{RUN}", f"{name}{ITS_PROGRAM}", shown(PROGRAM), {"values_of": of}),
        {
            "id": f"{name}{VALUE}",
            "type": "text",
            "value_of": f"{name}{ITS_PROGRAM}",
            "label": "Which value of the program",
            "show_if": shown(PROGRAM),
            "help": "For a program with more values than one, such as the hot water beside the mash. In a step "
            "that has none for it, it's off.",
        },
        {
            "id": f"{name}{OR_OWN}",
            "type": "boolean",
            "label": "Where a step has none, go by the program's own value",
            "default": False,
            "show_if": {"option": f"{name}{VALUE}", "given": True},
        },
        {
            "id": f"{name}{WAIT_FOR_CLOCK}",
            "type": "boolean",
            "label": "Wait until the clock is right",
            "default": True,
            "show_if": shown(SCHEDULE),
            "help": "A computer without a clock of its own doesn't know the time until it has it from the network.",
        },
        {
            "id": f"{name}_measurement",
            "type": "measurement",
            "converts_to": of,
            "label": "Measurement to follow",
            "required": True,
            "show_if": shown(MEASUREMENT),
        },
        {
            "id": f"{name}_offset",
            "type": "measurement_value",
            "of": of,
            "difference": True,
            "label": "Offset",
            "default": 0,
            "show_if": shown(MEASUREMENT, SCHEDULE, PROGRAM),
            "help": "Added to it: 2 is two above it, -2 two below. Of a program, only to its own value.",
        },
        {
            "id": f"{name}_max_age",
            "type": "duration",
            "label": "Maximum age",
            "min": 1,
            "default": MAX_AGE,
            "show_if": shown(MEASUREMENT),
            "help": "An older measurement isn't followed: there's no value then.",
        },
    ]
    if not wait_for_clock:
        declared = [option for option in declared if option["id"] != f"{name}{WAIT_FOR_CLOCK}"]
    for option in declared:
        option["live"] = True
        if section:
            option["section"] = section
    return declared


def picked_in(context: Any, name: str) -> str:
    """The option with the schedule or the program that the value comes from."""
    return f"{name}{METHOD if getattr(context.options, f'{name}_source') == SCHEDULE else ITS_PROGRAM}"


def read(
    context: "Context",
    name: str,
    of_method: Callable[[float, str], float] = lambda value, which: value,
    of_measurement: Convert = lambda value: value,
) -> Answer:
    """What ``self.tracked()`` gives, for whatever runs a module.

    :param of_method: makes a method's value one of the measurement that the value is for. It's also given which of a
        program's values that is, by its ID, or nothing for the method's own
    :param of_measurement: the same for the measurement that's followed. Each raises ValueError when it can't
    """
    chosen = context.options
    source = getattr(chosen, f"{name}_source")
    if source == NUMBER:
        number = getattr(chosen, name)
        return Answer(Is.NO_VALUE, why="No number is set") if number is None else Answer(Is.VALUE, float(number))
    if source in (SCHEDULE, PROGRAM):
        option = picked_in(context, name)
        answer = context.method(None if getattr(chosen, option) is None else option)
        which = (getattr(chosen, f"{name}{VALUE}", None) or "") if source == PROGRAM else ""
        if which:
            its = answer.other(which)
            if its.what is Is.NOTHING and answer.what is Is.VALUE and getattr(chosen, f"{name}{OR_OWN}", False):
                which = ""
            else:
                answer = its
        if answer.what is not Is.VALUE or answer.value is None:
            return answer
        if isinstance(answer.value, bool):
            return Answer(Is.NO_VALUE, why="The method gives on and off, and a number is needed")
        try:
            value = of_method(answer.value, which)
            if not which:
                value += float(getattr(chosen, f"{name}_offset") or 0.0)
        except ValueError as error:
            return Answer(Is.NO_VALUE, why=str(error))
        if value == answer.value:
            return answer
        # What it's made of is in the method's own unit
        return dataclasses.replace(answer, value=value, own=None, parts=())
    followed = getattr(chosen, f"{name}_measurement")
    if followed is None:
        return Answer(Is.NO_VALUE, why="No measurement to follow is chosen")
    newest = context.reading(followed, getattr(chosen, f"{name}_max_age"))
    if newest is None:
        return Answer(Is.NO_VALUE, why="The measurement it follows has no value that's new enough")
    try:
        value = of_measurement(newest.value)
    except ValueError as error:
        return Answer(Is.NO_VALUE, why=str(error))
    return Answer(Is.VALUE, value + float(getattr(chosen, f"{name}_offset") or 0.0))
