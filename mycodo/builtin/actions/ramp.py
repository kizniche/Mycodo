"""Bring a duty cycle from what it is, or from a given one, to another, in steps over a time."""

import time
from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule, ModuleError

# Seconds between two steps, where the time is long enough for that, and the most steps of one ramp
STEP, STEPS_MOST = 1.0, 600
# A step lapses after two steps and this many seconds. A ramp that ends in the middle, with its process or
# its thread, doesn't leave the channel at a value in between for good.
STEP_LASTS = 15.0

MODULE: ActionModule = {
    "kind": "action",
    "id": "ramp",
    "name": "Ramp",
    "manufacturer": "Mycodo",
    "description": "Brings a channel's duty cycle from what it is, or from a value you set, to another one, "
    "little by little over a time: "
    "a light that comes up like a sunrise, a fan that speeds up slowly.",
    "applies_to": ["function"],
    "takes": "over",
    "options": [
        {"id": "channel", "type": "channel", "label": "Channel", "types": ["pwm"], "required": True},
        {
            "id": "start",
            "type": "number",
            "label": "From",
            "unit": "%",
            "min": 0,
            "max": 100,
            "help": "It's set to this at once when the ramp begins. Empty: from what it's at by then.",
        },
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
        if who := self.outputs.about(options.channel).override:
            # Asking would only take the place of what others asked for, which counts again after the override
            return f"Not begun: {who} set a manual override"
        at = self.outputs.state(options.channel) if options.start is None else options.start
        begin = float(at) if isinstance(at, int | float) and not isinstance(at, bool) else 0.0
        steps = max(1, min(STEPS_MOST, round(options.over / STEP)))
        every = options.over / steps
        began, value = time.monotonic(), begin
        until_next, for_a_time = 2 * every + STEP_LASTS, options.lasts == "time"
        # It asks for its beginning right away, which can be what the channel is at, so whoever switches it before
        # the first step is noticed. What isn't known can't be asked for
        first = 1 if at is None else 0
        for step in range(first, steps + 1):
            self.sleep(max(0.0, began + step * every - time.monotonic()))
            if self.stopping:
                return f"Ended at {value:.3g} %: its run was over"
            before, value = value, begin + (options.to - begin) * step / steps
            # Each counts as the last one will: for a time, or without an end. After the first it doesn't go on
            # against a switch by hand, or another Action
            last = step == steps
            duration = (float(options.duration) if last else until_next) if for_a_time else None
            lapses = None if last else until_next
            answer = self.outputs.set(
                options.channel, amount=value, duration=duration, going_on=step > first, lapses=lapses
            )
            if answer.state == "taken_over":
                return f"Ended at {before:.3g} %: {answer.why}"
            if answer.state == "failed":
                raise ModuleError(answer.why or "The channel wasn't set")
        after = f"for {options.duration:g} s" if options.lasts == "time" else "until something switches it"
        return f"From {begin:.3g} to {options.to:g} % in {options.over:g} s, {after}"
