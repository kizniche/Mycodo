"""Bring a duty cycle from what it is to another, in steps over a time."""

import time
from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule, ModuleError

# Seconds between two steps, where the time is long enough for that, and the most steps of one ramp
STEP, STEPS_MOST = 1.0, 600
# A step is asked for with a time of its own: two steps and this many seconds. A ramp that ends in the
# middle, with its process or its thread, doesn't leave the channel at a value in between for good.
STEP_LASTS = 15.0

MODULE: ActionModule = {
    "kind": "action",
    "id": "ramp",
    "name": "Ramp",
    "manufacturer": "Mycodo",
    "description": "Brings a channel's duty cycle from what it is to another value, little by little over a time: "
    "a light that comes up like a sunrise, a fan that speeds up slowly.",
    "applies_to": ["function"],
    "takes": "over",
    "options": [
        {"id": "channel", "type": "channel", "label": "Channel", "types": ["pwm"], "required": True},
        {"id": "to", "type": "number", "label": "To", "unit": "%", "min": 0, "max": 100, "required": True},
        {"id": "over", "type": "duration", "label": "Over", "min": 1, "max": 86400, "required": True},
        {
            "id": "lasts",
            "type": "select",
            "label": "Then it stays there",
            "choices": [
                {"value": "time", "label": "For a time"},
                {"value": "until", "label": "Until something switches it"},
            ],
            "required": True,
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


class Ramp(Action):
    def run(self, values: Mapping[str, Any]) -> str:
        options = self.options
        at = self.outputs.state(options.channel)
        begin = float(at) if isinstance(at, int | float) and not isinstance(at, bool) else 0.0
        steps = max(1, min(STEPS_MOST, round(options.over / STEP)))
        every = options.over / steps
        began, value = time.monotonic(), begin
        for step in range(1, steps + 1):
            self.sleep(max(0.0, began + step * every - time.monotonic()))
            if self.stopping:
                return f"Ended at {value:.3g} %: its run was over"
            before, value = value, begin + (options.to - begin) * step / steps
            if step < steps:
                lasts: float | None = 2 * every + STEP_LASTS
            else:
                lasts = float(options.duration) if options.lasts == "time" else None
            # After the first step not against a switch by hand, or another Action
            answer = self.outputs.set(options.channel, amount=value, duration=lasts, going_on=step > 1)
            if answer.state == "taken_over":
                return f"Ended at {before:.3g} %: {answer.why}"
            if answer.state == "failed":
                raise ModuleError(answer.why or "The channel wasn't set")
        after = f"for {options.duration:g} s" if options.lasts == "time" else "until something switches it"
        return f"From {begin:.3g} to {options.to:g} % in {options.over:g} s, {after}"
