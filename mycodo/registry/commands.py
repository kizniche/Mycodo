"""The commands a device has: the ones its module declares, and what Mycodo adds to those."""

from collections.abc import Mapping, Sequence
from typing import Any

from mycodo.registry import options as option_tools
from mycodo.registry.loader import LoadedModule

# Begins again with a method: every device that can have one has this command
START_OVER = "start_over"


def _with_a_method(options: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The options for a method, and the lists that have one in their items. Not for a program that goes by a run:
    that's begun there."""
    return [
        option
        for option in options
        if (option["type"] == "method" and not option.get("by") and not option.get("in_step"))
        or (option["type"] == "group_list" and _with_a_method(option["options"]))
    ]


def start_over(module: LoadedModule) -> dict[str, Any] | None:
    """The command that begins again with a method, declared as a module declares its own. None for a module
    without an option for a method, and for one that has a command of that name itself."""
    options = _with_a_method(module.options)
    if not options or any(command["id"] == START_OVER for command in module.declaration.get("commands", ())):
        return None
    fields = []
    if len(options) > 1:
        labels = [str(option.get("label") or option["id"]) for option in options]
        fields.append(
            {
                "id": "method",
                "type": "select",
                "label": "Which",
                "choices": [
                    # Two of one name are told apart by their IDs
                    {"value": option["id"], "label": label if labels.count(label) == 1 else f"{label} ({option['id']})"}
                    for option, label in zip(options, labels, strict=True)
                ],
                "required": True,
            }
        )
    return {
        "id": START_OVER,
        "label": "Start over",
        "help": "Begins the method again from its start, as if this had been activated now.",
        "confirm": "The method begins again from its start. Go on?",
        "fields": fields,
    }


def commands(module: LoadedModule | None) -> list[Mapping[str, Any]]:
    """The commands of a module's devices, as they're declared: its own, and "Start over"."""
    if module is None:
        return []
    added = start_over(module)
    return [*module.declaration.get("commands", ()), *([added] if added is not None else [])]


def offered(module: LoadedModule | None, values: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The commands that say something to a device with these options, for its page. Without those whose show_if
    doesn't hold, and without "Start over" where no method is followed."""
    if module is None:
        return []
    own = [command["id"] for command in module.declaration.get("commands", ())]
    return [
        command
        for command in commands(module)
        if (
            option_tools.holds(command.get("show_if"), module.options, values)
            if command["id"] in own
            else option_tools.follows_a_method(module.options, values)
        )
    ]
