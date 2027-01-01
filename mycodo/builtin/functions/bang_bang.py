"""Switches an output on when a measurement is too far from the setpoint, and off when it's back: a thermostat."""

from collections.abc import Mapping
from typing import Any

from mycodo.control import pid, regulating
from mycodo.control.driving import ON_OFF, PWM
from mycodo.control.regulating import (
    ACTIONS,
    BOTH,
    COMMANDS,
    LOWER,
    MEASUREMENTS,
    ONE,
    RAISE,
    TOGETHER,
    Regulating,
)
from mycodo.module import FunctionModule, ModuleError, Reading, uptime

DISTANCES = "When it switches"


def _duty_cycles(prefix: str, output: str, section: str) -> list[Any]:
    percent = {
        "type": "number",
        "unit": "%",
        "min": 0,
        "max": 100,
        "live": True,
        "section": section,
        "show_if": {"option": output, "types": [PWM]},
    }
    return [
        percent | {"id": f"{prefix}on", "label": "Duty cycle when it's on", "default": 100},
        percent
        | {
            "id": f"{prefix}idle",
            "label": "Duty cycle when it isn't",
            "default": 0,
            "help": "0 is off. A fan that's to keep the air moving can go on at 20 %.",
        },
    ]


def _three_duty_cycles(prefix: str, output: str, section: str) -> list[Any]:
    """Of the one output that raises it and lowers it."""
    return [
        {
            "id": f"{prefix}{name}",
            "type": "number",
            "label": label,
            "unit": "%",
            "min": 0,
            "max": 100,
            "default": default,
            "live": True,
            "section": section,
            "show_if": {"option": output, "types": [PWM]},
            "help": help_,
        }
        for name, label, default, help_ in (
            ("increase", "Duty cycle to increase it", 90, "While it's below the setpoint by more than the hysteresis."),
            ("maintain", "Duty cycle to maintain it", 55, "While it's between the two."),
            ("decrease", "Duty cycle to decrease it", 20, "While it's above the setpoint by more than the hysteresis."),
        )
    ]


BEFORE, AFTER = regulating.options(
    [ON_OFF, PWM],
    raised_by="A heater, a humidifier, a valve that fills a tank.",
    lowered_by="A fan, a cooler, a dehumidifier.",
    driven_by=_duty_cycles,
    one_by=_three_duty_cycles,
    only_on_off=True,
)
DISTANCE: Any = {
    "type": "measurement_value",
    "of": "measurement",
    "difference": True,
    "holds_within": "setpoint_program",
    # Once it raises the measurement it goes on past the setpoint. One output that does both stops between the two
    "goes_past": {"option": "direction", "in": [RAISE, LOWER, BOTH]},
    "min": 0,
    "required": True,
    "live": True,
    "section": DISTANCES,
}

MODULE: FunctionModule = {
    "kind": "function",
    "id": "bang_bang",
    "name": "Bang-Bang Control",
    "manufacturer": "Mycodo",
    "description": "On/off control with hysteresis, as a thermostat does it: heats when it's too cold and stops when "
    "it's warm enough. For anything that can be measured, and for lowering it too.",
    "guide": [
        "It switches an output on when the measurement is further from the setpoint than you allow, and off again when "
        "it's far enough on the other side. With 24 °C as the setpoint and 0.5 °C below and above, a heater goes on "
        "below 23.5 °C and off above 24.5 °C.",
        "Use this for something that doesn't need to be exact, or that shouldn't be switched often, such as a fridge "
        "or a compressor. For something that's to be held closer, use a PID.",
        "To set it up: choose the measurement, the setpoint, the output and the hysteresis below and above, "
        "save, and activate it. The setpoint can be a number, or follow a schedule or a program that you make under "
        "Methods, or another measurement.",
        "With an output for each direction, heating goes on until the setpoint and not further, since cooling would "
        "begin above it. Cooling likewise.",
        "One output with a duty cycle can do both, such as a valve that mixes warm and cold water, or a fan that's to "
        "speed up when it's too warm and slow down when it's too cold. It then has three duty cycles: one that "
        "increases the measurement, one that maintains it, and one that decreases it.",
    ],
    # At each new measurement besides, and for one that stops coming
    "period": 60,
    "on_change": True,
    "period_help": "It looks at every new measurement at once, whatever this is. This is how often it looks besides, "
    "for a sensor that has stopped.",
    "clock": "setpoint_wait_for_clock",
    "actions": ACTIONS,
    "measurements": [
        *MEASUREMENTS,
        {
            "channel": TOGETHER,
            "kind": "duty_cycle",
            "unit": "percent",
            "name": "Output",
            "help": "The duty cycle it asks of the one output that does both. Nothing with an output for each.",
        },
    ],
    "options": [
        *BEFORE,
        DISTANCE
        | {
            "id": "below",
            "side": "below",
            "label": "Hysteresis below",
            "help": "How far below the setpoint it may be. What raises it goes on when the measurement is lower than "
            "that, and what lowers it goes off. Too small, and the output is switched often: more than the "
            "sensor's value jumps by itself.",
        },
        DISTANCE
        | {
            "id": "above",
            "side": "above",
            "label": "Hysteresis above",
            "help": "How far above the setpoint it may be. What raises it goes off when the measurement is higher than "
            "that, and what lowers it goes on.",
        },
        *AFTER,
    ],
    "commands": COMMANDS,
}

# What was on, kept for a short stop of Mycodo
WAS_ON = "on"


class BangBang(Regulating):
    steady = True
    idle_within = {"below": "Hysteresis below", "above": "Hysteresis above"}

    def setup(self) -> None:
        super().setup()
        # The side that's on: RAISE, LOWER, or neither
        self._on = self._as_it_was()

    def teardown(self) -> None:
        super().teardown()
        if hasattr(self, "_on"):
            self._save()

    @classmethod
    def validate(cls, options: Any) -> None:
        super().validate(options)
        distances = (options.below, options.above)
        if None in distances:
            return
        if not any(distances):
            raise ModuleError(
                "The hysteresis has to be above 0 on one side: the output would be switched at every change otherwise"
            )
        if options.direction == BOTH and not all(distances):
            raise ModuleError(
                "The hysteresis has to be above 0 on both sides, or raising and lowering would take turns"
            )

    def work_out(self, now: float, setpoint: float, reading: Reading) -> dict[str, float]:
        o, value, both, was = self.options, reading.value, self.options.direction == BOTH, self._on
        low, high = setpoint - (o.below or 0.0), setpoint + (o.above or 0.0)
        if o.direction == ONE:
            now_ = "increase" if value < low else "decrease" if value > high else "maintain"
            return {ONE: float(getattr(o, f"{ONE}_{now_}") or 0.0)}
        # Each goes on past the setpoint, except where the other would begin there
        if self._on == RAISE:
            enough = value >= setpoint if both else value > high
        else:
            enough = value <= setpoint if both else value < low
        if enough:
            self._on = ""
        if not self._on:
            if value < low and RAISE in self.driven():
                self._on = RAISE
            elif value > high and LOWER in self.driven():
                self._on = LOWER
        if self._on != was:
            self._save()
        return {side: self._percent(side) for side in self.driven()}

    def hold_on(self, now: float, setpoint: float, reading: Reading) -> None:
        if self.hand and self._on:
            # When it's automatic again, it begins with what's measured then
            self._on = ""
            self._save()

    def begin_anew(self) -> None:
        if self._on:
            self._on = ""
            self._save()

    def _percent(self, side: str) -> float:
        """100 for one that's on or off."""
        on = side == self._on
        if self.driven()[side].about().type != PWM:
            return 100.0 if on else 0.0
        return float(getattr(self.options, f"{side}_{'on' if on else 'idle'}") or 0.0)

    # What was on, over a short stop

    def _is_of(self) -> list[Any]:
        o = self.options
        outputs = (getattr(o, f"{side}_output") for side in self.driven())
        return [getattr(o.measurement, "measurement", None), *(getattr(one, "channel", None) for one in outputs)]

    def _save(self) -> None:
        self.run_state[WAS_ON] = {"side": self._on, "ran": uptime.now().plain(), "of": self._is_of()}

    def _as_it_was(self) -> str:
        saved = self.run_state.get(WAS_ON)
        if not isinstance(saved, Mapping) or saved.get("of") != self._is_of():
            return ""
        ago = uptime.since(saved.get("ran"))
        return str(saved["side"]) if ago is not None and ago <= pid.KEPT_FOR else ""
