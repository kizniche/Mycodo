"""Write a line in the log."""

from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule

MODULE: ActionModule = {
    "kind": "action",
    "id": "log",
    "name": "Log a line",
    "manufacturer": "Mycodo",
    "description": "Writes a line in the log of its Function or Input.",
    "applies_to": ["function", "input"],
    "options": [
        {
            "id": "text",
            "type": "multiline_text",
            "label": "Text",
            "required": True,
            "max_length": 1000,
            "default": "{message}",
            "help": "It can hold {name}, {value}, {unit}, {time} and {message}, and whatever else its Function "
            "passes to its Actions.",
        },
    ],
}


class LogLine(Action):
    def run(self, values: Mapping[str, Any]) -> str:
        # What an Action returns is a line of the log of the device it belongs to
        return " ".join(self.fill(self.options.text, values).split()) or "(nothing)"
