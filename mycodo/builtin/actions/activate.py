"""Activate another device, or deactivate it."""

from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule

MODULE: ActionModule = {
    "kind": "action",
    "id": "activate",
    "name": "Activate or deactivate",
    "manufacturer": "Mycodo",
    "description": "Activates an Input, an Output or a Function, or deactivates it, as its page does. It can be "
    "this Action's own Function: deactivating that ends the list.",
    "applies_to": ["function", "input"],
    "options": [
        {"id": "device", "type": "device", "label": "Device", "required": True},
        {
            "id": "do",
            "type": "select",
            "label": "Do",
            "choices": [
                {"value": "activate", "label": "Activate it"},
                {"value": "deactivate", "label": "Deactivate it"},
            ],
            "required": True,
        },
    ],
}


class Activate(Action):
    def run(self, values: Mapping[str, Any]) -> str:
        active = self.options.do == "activate"
        if not self.devices.activate(self.options.device, active):
            # Nothing was done: a device that runs isn't started again
            return "It was active already" if active else "It wasn't active"
        return "Activated" if active else "Deactivated"
