"""Wait before the next Action."""

from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule

MODULE: ActionModule = {
    "kind": "action",
    "id": "wait",
    "name": "Wait",
    "manufacturer": "Mycodo",
    "description": "Waits for a time before the next Action of the list is run.",
    "applies_to": ["function", "input"],
    "takes": "seconds",
    "options": [
        {"id": "seconds", "type": "duration", "label": "Time", "min": 0.1, "max": 86400, "required": True},
    ],
}


class Wait(Action):
    def run(self, values: Mapping[str, Any]) -> str:
        self.sleep(self.options.seconds)
        if self.stopping:
            return "Ended before its time: its run was over"
        return f"Waited {self.options.seconds:g} s"
