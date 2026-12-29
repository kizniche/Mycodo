"""Run one of another device's commands."""

import json
from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule, ModuleError

MODULE: ActionModule = {
    "kind": "action",
    "id": "command",
    "name": "Run a command",
    "manufacturer": "Mycodo",
    "description": "Runs a command of another device: an Input's \"Measure now\", a pump's calibration, the "
    '"Run" of a Function that runs Actions.',
    "applies_to": ["function", "input"],
    # A command can take a minute, and waits for what its device is doing
    "time_limit": 150,
    "options": [
        {"id": "device", "type": "device", "label": "Device", "required": True},
        {
            "id": "command",
            "type": "text",
            "label": "Command",
            "required": True,
            "max_length": 100,
            "command_of": "device",
            "help": "One of the device's commands. An Input that measures every period has Measure now.",
        },
        {
            "id": "fields",
            "type": "multiline_text",
            "label": "Fields",
            "default": "",
            "max_length": 4000,
            "help": 'What the command asks for, by the names of its fields, as JSON: {"volume": 10}. A text '
            "in it can hold {name}, {value}, {unit}, {time} and {message}.",
        },
    ],
}


def _fields(text: str) -> dict[str, Any]:
    if not text.strip():
        return {}
    try:
        fields = json.loads(text)
    except ValueError as error:
        raise ModuleError(f"The fields aren't JSON: {error}") from None
    if not isinstance(fields, dict):
        raise ModuleError('The fields are given by their names: {"volume": 10}')
    return fields


class RunCommand(Action):
    @classmethod
    def validate(cls, options: Any) -> None:
        _fields(options.fields or "")

    def run(self, values: Mapping[str, Any]) -> str:
        fields = {
            name: self.fill(value, values) if isinstance(value, str) else value
            for name, value in _fields(self.options.fields or "").items()
        }
        said = self.devices.command(self.options.device, self.options.command, **fields)
        return said or f"Ran {self.options.command}"
