"""Switch an output channel: on, off, to a duty cycle, or give an amount."""

from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule, ModuleError

MODULE: ActionModule = {
    "kind": "action",
    "id": "output",
    "name": "Output",
    "manufacturer": "Mycodo",
    "description": "Switches an output channel on or off, sets its duty cycle, or has it give an amount.",
    "applies_to": ["function", "input"],
    "options": [
        {"id": "channel", "type": "channel", "label": "Channel", "required": True},
        {
            "id": "do",
            "type": "select",
            "label": "Set it",
            "choices": [
                {"value": "on", "label": "On"},
                {"value": "off", "label": "Off"},
                {"value": "duty", "label": "To a duty cycle"},
                {"value": "amount", "label": "To give an amount"},
            ],
            "required": True,
            "help": "Off ends what this Function asked for, also for a time. Of what Actions ask for until "
            "something switches it, the last one counts, also another Function's. A PID, a schedule or another "
            "Function's Action that asks for on for a time keeps it on. To let one decide alone, set an order on "
            "the output's page.",
        },
        {
            "id": "duty",
            "type": "number",
            "label": "Duty cycle",
            "unit": "%",
            "min": 0,
            "max": 100,
            "required": True,
            "show_if": {"option": "do", "equals": "duty"},
        },
        {
            "id": "amount",
            "type": "number",
            "label": "Amount",
            "min": 0,
            "required": True,
            "show_if": {"option": "do", "equals": "amount"},
            "help": "In the channel's own unit: milliliters for a pump that's calibrated.",
        },
        {
            "id": "lasts",
            "type": "select",
            "label": "For how long",
            "choices": [
                {"value": "time", "label": "For a time"},
                {"value": "until", "label": "Until something switches it"},
            ],
            "required": True,
            "show_if": {"option": "do", "in": ["on", "duty"]},
            "help": "Without a time it stays so until the next Action, a switch by hand, or until its Function is "
            "deactivated. After a restart of Mycodo it's over.",
        },
        {
            "id": "duration",
            "type": "duration",
            "label": "Time",
            "min": 0.1,
            "max": 604800,
            "required": True,
            "show_if": {"option": "lasts", "equals": "time"},
        },
    ],
}


class SwitchOutput(Action):
    def run(self, values: Mapping[str, Any]) -> str:
        options = self.options
        timed = options.do in ("on", "duty") and options.lasts == "time"
        duration = float(options.duration) if timed else None
        if options.do == "off":
            answer, what = self.outputs.off(options.channel), "Off"
        elif options.do == "on":
            answer, what = self.outputs.set(options.channel, "on", duration=duration), "On"
        elif options.do == "duty":
            answer = self.outputs.set(options.channel, amount=options.duty, duration=duration)
            what = f"{options.duty:g} %"
        else:
            answer, what = self.outputs.set(options.channel, amount=options.amount), f"{options.amount:g} given"
        if answer.state == "failed":
            raise ModuleError(answer.why or "The channel wasn't switched")
        if timed:
            what += f" for {duration:g} s"
        elif options.do in ("on", "duty"):
            what += " until something switches it"
        if answer.state == "taken_over":
            return f"{what} (over already: {answer.why})"
        return f"{what} (not yet: {answer.why})" if answer.state == "waiting" and answer.why else what
