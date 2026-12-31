"""Sets an output to what a schedule, a program or a measurement says: a light that's brighter at noon, a fan
that turns faster the warmer it gets."""

import time
from collections.abc import Mapping
from typing import Any

from mycodo.control.driving import (
    AMOUNT,
    DEFAULT,
    HOLD,
    LOOKS_EVERY,
    ON_OFF,
    PAUSE,
    PERCENT,
    PWM,
    RESUME,
    Driven,
    Driving,
    limits,
)
from mycodo.methods.types import FROZEN
from mycodo.methods.words import says, says_after
from mycodo.module import Function, FunctionModule, Is, ModuleError
from mycodo.module.program import RUN_MODULE
from mycodo.module.tracking import MAX_AGE

METHOD, MEASUREMENT = "method", "measurement"
AS_IT_IS, POINTS = "as_it_is", "points"
OUTPUT, OTHERWISE = "Output", "Without a value"
_BY_METHOD = {"option": "source", "equals": METHOD}
_BY_MEASUREMENT = {"option": "source", "equals": MEASUREMENT}
_BY_POINTS = {"option": "scale", "equals": POINTS}
_AT: Any = {"type": "measurement_value", "of": "measurement", "required": True, "live": True, "show_if": _BY_POINTS}
_GIVES: Any = {
    "type": "number",
    "unit": "%",
    "min": 0,
    "max": 100,
    "required": True,
    "live": True,
    "show_if": _BY_POINTS,
}

MODULE: FunctionModule = {
    "kind": "function",
    "id": "follow",
    "name": "Follow",
    "manufacturer": "Mycodo",
    "description": "Sets an output to what a schedule, a program or a measurement says: a light by the time of day, a "
    "fan that turns faster the warmer it gets.",
    "guide": [
        "With a schedule or a program, which you make under Methods, the output does what that says: on and off for a "
        "relay, or a percentage for one with a duty cycle. A pump that gives an amount gives that percentage of the "
        "most per run, once every period.",
        "With a measurement you say at which value it gives how much, for two values. In between it gives a part of "
        "it: a fan with 20 % at 22 °C and 100 % at 30 °C turns at 60 % at 26 °C. Below the lower and above the higher "
        "value it stays at what you set for them.",
        "This doesn't try to reach anything. To hold a temperature or a pH at a value, use a PID or a Bang-Bang "
        "Control.",
        "To set it up: choose what it follows and the output, save, and activate it.",
    ],
    "period": 60,
    "on_change": True,
    "period_help": "How often it looks besides at each change of what it follows. An output that gives an amount gives "
    "it this often.",
    "clock": "wait_for_clock",
    "measurements": [
        {
            "channel": 0,
            "kind": "duty_cycle",
            "unit": "percent",
            "name": "Output",
            "help": "How much it asks of the output: 0 % is off.",
        },
    ],
    "options": [
        {
            "id": "source",
            "type": "select",
            "label": "It follows",
            "choices": [
                {"value": METHOD, "label": "A method: a schedule or a program"},
                {"value": MEASUREMENT, "label": "A measurement"},
            ],
            "default": METHOD,
            "live": True,
        },
        {
            "id": "method",
            "type": "method",
            "label": "Method",
            "values_in": "percent",
            "by": "run",
            "required": True,
            "live": True,
            "show_if": _BY_METHOD,
            "help": "One that gives on and off, or a percentage.",
        },
        {
            "id": "run",
            "type": "device",
            "kinds": ["function"],
            "modules": [RUN_MODULE],
            "reads": True,
            "label": "Goes by the run",
            "live": True,
            "show_if": _BY_METHOD,
            "help": "A Function that runs a program, such as the phases of a grow. The method is then where that is: "
            "frozen with it, and moved with it. Without one it begins when this is activated.",
        },
        {
            "id": "value",
            "type": "text",
            "value_of": "method",
            "label": "Which value of the program",
            "live": True,
            "show_if": _BY_METHOD,
            "help": "For a program with more values than one, such as a pump beside a temperature: one that gives on "
            "and off, or a percentage. The output is off in a step that has none for it.",
        },
        {
            "id": "wait_for_clock",
            "type": "boolean",
            "label": "Wait until the clock is right",
            "default": True,
            "live": True,
            "show_if": _BY_METHOD,
            "help": "A computer without a clock of its own doesn't know the time until it has it from the network.",
        },
        {
            "id": "measurement",
            "type": "measurement",
            "label": "Measurement",
            "required": True,
            "live": True,
            "show_if": _BY_MEASUREMENT,
        },
        {
            "id": "scale",
            "type": "select",
            "label": "It gives",
            "choices": [
                {"value": POINTS, "label": "So much at these two values, and a part of it in between"},
                {"value": AS_IT_IS, "label": "What's measured, which is a percentage"},
            ],
            "default": POINTS,
            "live": True,
            "show_if": _BY_MEASUREMENT,
        },
        _AT | {"id": "from_value", "label": "At"},
        _GIVES | {"id": "from_percent", "label": "It gives", "default": 0},
        _AT | {"id": "to_value", "label": "And at"},
        _GIVES | {"id": "to_percent", "label": "It gives", "default": 100},
        {
            "id": "output",
            "type": "channel",
            "types": [ON_OFF, PWM, AMOUNT],
            "controls": True,
            "label": "Output",
            "required": True,
            "section": OUTPUT,
        },
        *limits("", "output", OUTPUT),
        {
            "id": "max_age",
            "type": "duration",
            "label": "A measurement counts for",
            "min": 1,
            "default": MAX_AGE,
            "live": True,
            "section": OTHERWISE,
            "show_if": _BY_MEASUREMENT,
            "help": "One that's older isn't followed: the sensor may have stopped. More than the Input's period.",
        },
        {
            "id": "without",
            "type": "select",
            "label": "Without a value, the output",
            "choices": [
                {"value": DEFAULT, "label": "Goes to its default state"},
                {"value": PERCENT, "label": "Is set to a percentage"},
            ],
            "default": DEFAULT,
            "live": True,
            "section": OTHERWISE,
            "help": "What it does while there's no measurement that's new enough, or the method can't say. The default "
            "state is set on the output's page: off, if you didn't change it.",
        },
        {
            "id": "without_percent",
            "type": "number",
            "unit": "%",
            "min": 0,
            "max": 100,
            "default": 0,
            "live": True,
            "label": "Percentage",
            "section": OTHERWISE,
            "show_if": {"option": "without", "equals": PERCENT},
            "help": "For an output that's on or off, anything above 0 is on.",
        },
    ],
    "commands": [HOLD, PAUSE, RESUME],
}


class Follow(Driving, Function):
    def setup(self) -> None:
        self._began = time.monotonic()
        self._had = False
        self._driven = {"": Driven(self, "", "output", steady=True)}
        super().setup()

    @classmethod
    def validate(cls, options: Any) -> None:
        by_points = options.source == MEASUREMENT and options.scale == POINTS
        if by_points and options.from_value is not None and options.from_value == options.to_value:
            raise ModuleError("The two values are the same: how much it gives in between can't be said")

    def driven(self) -> Mapping[str, Driven]:
        return self._driven

    def run(self) -> None:
        now = time.monotonic()
        if self.paused:
            self.problem("")
            self.show("Paused")
            self.stand_aside("Paused")
            return
        percent, said, missing = self._by_method() if self.options.source == METHOD else self._by_measurement()
        if missing:
            self._go_without(missing, now)
            return
        self._had = True
        self.problem("")
        if self.held is not None:
            self._give(self.held[""], now, "held")
            return
        if percent is None:
            # Nothing for now, not begun yet, or over: off, also for one that's never off otherwise
            self._give(0.0, now, said)
            return
        output = self._driven[""]
        kind = output.about().type
        self._give(output.reach().give(percent) if kind == PWM else percent, now, said)

    def _by_method(self) -> tuple[float | None, str, str]:
        """How much the method gives, what it says of itself, and what's missing. No amount: it gives nothing."""
        answer = self.method("method").other(self.options.value or "")
        if answer.what is Is.NO_VALUE:
            return None, "", answer.why
        if answer.what is Is.NOTHING and answer.why == FROZEN:
            return None, FROZEN[0].lower() + FROZEN[1:], ""
        if answer.what is not Is.VALUE or answer.value is None:
            nothing = answer.what is Is.NOTHING and not (answer.stands is not None and answer.stands.cut)
            where = f'"{answer.stands.name}"' if answer.stands is not None and answer.stands.name else "the method"
            return None, f"{where} has nothing for now" if nothing else says_after(answer), ""
        said = says(answer) if answer.stands is not None else ""
        if isinstance(answer.value, bool):
            return 100.0 if answer.value else 0.0, said, ""
        self._needs_a_percentage()
        return min(max(float(answer.value), 0.0), 100.0), said, ""

    def _by_measurement(self) -> tuple[float | None, str, str]:
        o = self.options
        self._needs_a_percentage()
        reading = self.reading(o.measurement, o.max_age)
        if reading is None:
            return None, "", "There's no measurement that's new enough"
        said = self.with_unit(o.measurement, reading.value)
        if o.scale == AS_IT_IS:
            unit = self.stored_in(o.measurement) or ""
            if not self.units.convertible(unit, "percent"):
                raise ModuleError(
                    "The measurement isn't a percentage: say how much the output gives at two values of it instead"
                )
            return min(max(self.units.convert(reading.value, unit, "percent"), 0.0), 100.0), said, ""
        part = min(max((reading.value - o.from_value) / (o.to_value - o.from_value), 0.0), 1.0)
        return o.from_percent + part * (o.to_percent - o.from_percent), said, ""

    def _needs_a_percentage(self) -> None:
        if self._driven[""].about().type == ON_OFF:
            raise ModuleError(
                "This output is on or off, and a percentage is followed. Choose a method that gives on and off, an "
                "output with a duty cycle, or use a Bang-Bang Control"
            )

    def _go_without(self, why: str, now: float) -> None:
        o = self.options
        if not self._had and now - self._began < o.max_age:
            # It has just begun: what it needs may come yet, and until then the output stays as it is
            self.show("Waiting for a value")
            self.waiting(why)
            self.run_again(min(max(o.max_age - (now - self._began), 0.1), LOOKS_EVERY))
            return
        self.problem(why)
        if o.without == DEFAULT:
            self.gave = {"": 0.0}
            self.show("The output is at its default state")
            self.stand_aside(why)
            return
        self._give(float(o.without_percent or 0), now, "without a value")

    def _give(self, percent: float, now: float, said: str) -> None:
        self.gave = {"": percent}
        blocked = self.give([(self._driven[""], percent)], now)
        self.store({0: percent})
        on_off = self._driven[""].about().type == ON_OFF
        gives = "Off" if percent <= 0 else "On" if on_off else f"{percent:.3g} %"
        self.show(", ".join(part for part in (gives, said) if part) + (f". {blocked}" if blocked else ""))
