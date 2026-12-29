"""One Output that switches several others together.

What's here is what it's set up with. Mycodo switches the outputs itself (daemon/linked.py), as when a user
switches each: with their limits, holds and the Functions that control them.
"""

from typing import Any

from mycodo.module import ModuleError, Output, OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "linked_outputs",
    "name": "Linked outputs",
    "manufacturer": "Mycodo",
    "description": "Several outputs that are switched together: all the lights of a room, or a pump and its valve. "
    "Any of them can be inverted: it's off while the others are on.",
    "guide": [
        "Each output can still be switched by itself. This one then shows what follows from that at once.",
        "One that can't be switched, because it doesn't answer or a PID controls it, doesn't keep the others from "
        "it. The channel says which one it was, and why.",
        "Starting it switches nothing: it takes over what its outputs are at. Each of them has its own default state.",
    ],
    "channels": [{"channel": 0, "type": "on_off"}],
    "options": [
        {
            "id": "outputs",
            "type": "group_list",
            "label": "Outputs",
            "min_items": 1,
            "options": [
                {
                    "id": "channel",
                    "type": "channel",
                    "label": "Output",
                    "types": ["on_off", "pwm"],
                    "required": True,
                    "help": "One with a duty cycle goes to the last one it had.",
                },
                {
                    "id": "invert",
                    "type": "boolean",
                    "label": "Invert",
                    "default": False,
                    "help": "Off when this one is switched on, and on when it's switched off.",
                },
            ],
        },
        {
            "id": "counts",
            "type": "select",
            "label": "It's on when",
            "choices": [
                {"value": "any", "label": "Any of them is on"},
                {"value": "all", "label": "All of them are on"},
                {"value": "first", "label": "The first one is on"},
            ],
            "default": "any",
            "required": True,
            "help": "What this one shows when they aren't all alike, as when one was switched by itself. "
            "An inverted one counts as on while it's off.",
        },
    ],
}


class LinkedOutputs(Output):
    @classmethod
    def validate(cls, options: Any) -> None:
        chosen = [str(one.channel.channel) for one in options.outputs]
        if len(set(chosen)) < len(chosen):
            raise ModuleError("An output is in the list twice")

    def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        raise ModuleError("Mycodo switches the linked outputs itself")
