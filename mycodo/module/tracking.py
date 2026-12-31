"""Setpoint tracking: a value a Function goes by, which a user sets to a number, a method or a measurement.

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

The answer is the same as a method's, whichever of the three is chosen (see ``self.method()``), and its
value is in the storage unit of the measurement that's named in ``of``.
"""

import dataclasses
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mycodo.methods import Answer, Is
from mycodo.module.program import RUN_MODULE

if TYPE_CHECKING:
    from mycodo.module.base import Context

NUMBER, METHOD, MEASUREMENT = "number", "method", "measurement"
# Seconds a measurement that's followed can be old, until a user sets something else
MAX_AGE = 120
# How the ID of the option ends that says whether to wait until the clock is right
WAIT_FOR_CLOCK = "_wait_for_clock"
# And of the one with the run that the method is read by
RUN = "_run"
# Of the one with which of a program's values it is, and of the one that says that it's the program's own where a step
# has none of those
VALUE, OR_OWN = "_value", "_or_own"

Convert = Callable[[float], float]


def options(
    name: str, *, of: str, label: str = "Setpoint", section: str = "", wait_for_clock: bool = True
) -> list[dict[str, Any]]:
    """The options for a value that can be a number, a method or a measurement. All of them are taken up while
    the Function runs.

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
                {"value": METHOD, "label": "A method: a schedule or a program"},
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
            "id": f"{name}_method",
            "type": "method",
            "values_of": of,
            "by": f"{name}{RUN}",
            "label": "Method",
            "required": True,
            "show_if": shown(METHOD),
        },
        {
            "id": f"{name}{RUN}",
            "type": "device",
            "kinds": ["function"],
            "modules": [RUN_MODULE],
            "reads": True,
            "label": "Goes by the run",
            "show_if": shown(METHOD),
            "help": "A Function that runs a program, such as the phases of a grow. The method is then where that is: "
            "frozen with it, and moved with it. Without one it begins when this is activated.",
        },
        {
            "id": f"{name}{VALUE}",
            "type": "text",
            "value_of": f"{name}_method",
            "label": "Which value of the program",
            "show_if": shown(METHOD),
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
            "show_if": shown(METHOD),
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
            "show_if": shown(MEASUREMENT, METHOD),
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
    if source == METHOD:
        picked = getattr(chosen, f"{name}_method")
        answer = context.method(None if picked is None else f"{name}_method")
        which = getattr(chosen, f"{name}{VALUE}", None) or ""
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
