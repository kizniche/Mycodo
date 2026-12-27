"""Write a line in the log."""

import logging
from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule

MODULE: ActionModule = {
    "kind": "action",
    "id": "log",
    "name": "Log a line",
    "manufacturer": "Mycodo",
    "description": "Writes a line in the log of its Function or Input. As a warning or an error it's also a line "
    "of this Action's own log, at that level.",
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
        {
            "id": "level",
            "type": "select",
            "label": "Level",
            "choices": [
                {"value": "info", "label": "Info"},
                {"value": "warning", "label": "Warning"},
                {"value": "error", "label": "Error"},
            ],
            "default": "info",
        },
    ],
}

LEVELS = {"warning": logging.WARNING, "error": logging.ERROR}


class LogLine(Action):
    def run(self, values: Mapping[str, Any]) -> str:
        # What an Action returns is a line of the log of the device it belongs to
        line = " ".join(self.fill(self.options.text, values).split()) or "(nothing)"
        level = LEVELS.get(self.options.level)
        if level is not None:
            self.log.log(level, "%s", line)
        return line
