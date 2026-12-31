"""What the PID and the bang-bang control have in common: a measurement, a setpoint, and an output to raise and
one to lower it."""

import time
from collections.abc import Callable, Mapping
from typing import Any

from mycodo.control.driving import DEFAULT, HOLD, LOOKS_EVERY, PAUSE, PERCENT, PWM, RESUME, Driven, Driving, limits
from mycodo.methods.words import says
from mycodo.module import Is, MethodAnswer, ModuleError, Reading, tracking
from mycodo.module.tracking import MEASUREMENT, METHOD, NUMBER

# What it can: with one output, with one for each, or with one that does both
RAISE, LOWER, BOTH, ONE = "raise", "lower", "both", "one"
# The channels of what's recorded. The last is of the one that does both: only the bang-bang control has it
SETPOINT, RAISING, LOWERING, TOGETHER = 0, 1, 2, 3
RECORDED = {RAISE: RAISING, LOWER: LOWERING, ONE: TOGETHER}
OUTPUTS, WITHOUT = "Outputs", "Without a measurement"

MEASUREMENTS: list[Any] = [
    {
        "channel": SETPOINT,
        "kind": "setpoint",
        "unit": "none",
        "name": "Setpoint",
        "values_of": "measurement",
        "help": "What it goes by now, in the unit of the measurement.",
    },
    {
        "channel": RAISING,
        "kind": "duty_cycle",
        "unit": "percent",
        "name": "Raising",
        "help": "How much it asks of the output that raises the measurement: 0 % is off. Nothing without one.",
    },
    {
        "channel": LOWERING,
        "kind": "duty_cycle",
        "unit": "percent",
        "name": "Lowering",
        "help": "How much it asks of the output that lowers the measurement: 0 % is off. Nothing without one.",
    },
]

# Its setpoint is a number that's typed
BY_NUMBER: Any = {"option": "setpoint_source", "equals": NUMBER}
COMMANDS: list[Any] = [
    {
        "id": "set_setpoint",
        "label": "Set the setpoint",
        "help": "Saves another setpoint, and goes by it at once.",
        "show_if": BY_NUMBER,
        "fields": [
            {"id": "to", "type": "measurement_value", "of": "measurement", "label": "Setpoint", "required": True}
        ],
    },
    {
        "id": "change_setpoint",
        "label": "Change the setpoint",
        "help": "Raises the setpoint by so much, or lowers it with a minus: -1.",
        "show_if": BY_NUMBER,
        "fields": [
            {
                "id": "by",
                "type": "measurement_value",
                "of": "measurement",
                "difference": True,
                "label": "Change it by",
                "required": True,
            }
        ],
    },
    {
        "id": "choose_method",
        "label": "Follow this method",
        "help": "The setpoint then comes from this schedule or program. A program begins now, at its first step.",
        "advanced": True,
        "fields": [{"id": "method", "type": "method", "label": "Method", "required": True}],
    },
    HOLD,
    PAUSE,
    RESUME,
]


def options(
    types: list[str],
    raised_by: str,
    lowered_by: str,
    driven_by: Callable[[str, str, str], list[Any]] = limits,
    one_by: Callable[[str, str, str], list[Any]] | None = None,
) -> tuple[list[Any], list[Any]]:
    """The options before and after those of the module itself.

    :param types: the types of output it can drive
    :param driven_by: gives the options that say how an output is driven, as ``limits()`` does
    :param one_by: the same for one output with a duty cycle that does both, for a module that can do that
    """
    outputs: list[dict[str, Any]] = []
    for side, label, example in ((RAISE, "raises", raised_by), (LOWER, "lowers", lowered_by)):
        outputs.append(
            {
                "id": f"{side}_output",
                "type": "channel",
                "types": types,
                "controls": True,
                "label": f"Output that {label} it",
                "required": True,
                "section": OUTPUTS,
                "show_if": {"option": "direction", "in": [side, BOTH]},
                "help": example,
            }
        )
        outputs += driven_by(f"{side}_", f"{side}_output", OUTPUTS)
    if one_by is not None:
        outputs.append(
            {
                "id": f"{ONE}_output",
                "type": "channel",
                "types": [PWM],
                "controls": True,
                "label": "Output",
                "required": True,
                "section": OUTPUTS,
                "show_if": {"option": "direction", "equals": ONE},
                "help": "One with a duty cycle that raises the measurement with a high one and lowers it with a low "
                "one, or the other way around.",
            }
        )
        outputs += one_by(f"{ONE}_", f"{ONE}_output", OUTPUTS)
    before = [
        {
            "id": "measurement",
            "type": "measurement",
            "label": "Measurement",
            "required": True,
            "help": "What is to be held at the setpoint, such as the temperature of one of your sensors.",
        },
        *tracking.options("setpoint", of="measurement", section="Setpoint"),
        {
            "id": "direction",
            "type": "select",
            "label": "It can",
            "choices": [
                {"value": RAISE, "label": "Raise it: heat, humidify, add"},
                {"value": LOWER, "label": "Lower it: cool, dry, take away"},
                {"value": BOTH, "label": "Do both, with an output for each"},
                *([{"value": ONE, "label": "Do both, with one output"}] if one_by is not None else []),
            ],
            "default": RAISE,
            "section": OUTPUTS,
        },
        *outputs,
    ]
    percent = {"type": "number", "unit": "%", "min": 0, "max": 100, "default": 0, "live": True, "section": WITHOUT}
    after = [
        {
            "id": "max_age",
            "type": "duration",
            "label": "A measurement counts for",
            "min": 1,
            "default": tracking.MAX_AGE,
            "live": True,
            "section": WITHOUT,
            "help": "One that's older isn't used: a sensor that has stopped would otherwise leave a heater on. More "
            "than the Input's period.",
        },
        {
            "id": "without",
            "type": "select",
            "label": "Without one, the outputs",
            "choices": [
                {"value": DEFAULT, "label": "Go to their default state"},
                {"value": PERCENT, "label": "Are set to a percentage"},
            ],
            "default": DEFAULT,
            "live": True,
            "section": WITHOUT,
            "help": "What they do while there's no measurement that's new enough. The default state is set on the "
            "output's page: off, if you didn't change it.",
        },
        *(
            percent
            | {
                "id": f"{side}_without",
                "label": f"The one that {label} it",
                "show_if": {"option": "without", "equals": PERCENT},
                "help": "Only counts if there is one. 20 % keeps the frost out of a greenhouse, for example."
                if side == RAISE
                else "Only counts if there is one.",
            }
            for side, label in ((RAISE, "raises"), (LOWER, "lowers"))
        ),
        *(
            [
                percent
                | {
                    "id": f"{ONE}_without",
                    "label": "The one that does both",
                    "show_if": {"option": "without", "equals": PERCENT},
                    "help": "Only counts if there is one.",
                }
            ]
            if one_by is not None
            else []
        ),
    ]
    return before, after


class Regulating(Driving):
    # Whether an output that's on or off is on for all of the period
    steady = False

    def setup(self) -> None:
        self._began = time.monotonic()
        # Whether it had a measurement and a setpoint since it began
        self._had = False
        sides = (RAISE, LOWER) if self.options.direction == BOTH else (self.options.direction,)
        self._driven = {side: Driven(self, f"{side}_", f"{side}_output", self.steady) for side in sides}
        super().setup()

    @classmethod
    def validate(cls, options: Any) -> None:
        if (
            options.direction == BOTH
            and options.raise_output is not None
            and options.lower_output is not None
            and options.raise_output.channel == options.lower_output.channel
        ):
            raise ModuleError("The same output can't both raise and lower it: choose another one for one of them")

    def driven(self) -> Mapping[str, Driven]:
        return self._driven

    def work_out(self, now: float, setpoint: float, reading: Reading) -> dict[str, float]:
        """How much is wanted of each output, in percent."""
        raise NotImplementedError

    def hold_on(self, now: float, reading: Reading) -> None:
        """A run while it's held."""

    def more_to_record(self) -> dict[int, float]:
        return {}

    def run(self) -> None:
        now = time.monotonic()
        if self.paused:
            self.problem("")
            self.show("Paused")
            self.stand_aside("Paused")
            return
        setpoint = self.tracked("setpoint")
        if setpoint.what in (Is.NOTHING, Is.NOT_STARTED, Is.FINISHED):
            self.problem("")
            self._off(setpoint, now)
            return
        reading = self.reading(self.options.measurement, self.options.max_age)
        if setpoint.what is not Is.VALUE or setpoint.value is None or reading is None:
            self._go_without(setpoint, reading, now)
            return
        self._had = True
        self.problem("")
        value = float(setpoint.value)
        if self.held is not None:
            self.hold_on(now, reading)
            wanted = dict(self.held)
        else:
            wanted = self.work_out(now, value, reading)
        said = self._give(wanted, now)
        self._record(value, wanted, self.more_to_record())
        parts = [
            self._now(reading),
            f"setpoint {self.with_unit(self.options.measurement, value)}",
            self._in_words(wanted),
        ]
        self.show(", ".join([*parts, *(["held"] if self.held is not None else [])]) + (f". {said}" if said else ""))

    def _now(self, reading: Reading) -> str:
        return self.with_unit(self.options.measurement, reading.value)

    def _in_words(self, wanted: Mapping[str, float]) -> str:
        """How much is asked of each: "raising at 37 %"."""
        if ONE in wanted:
            return f"the output at {wanted[ONE]:.3g} %"
        parts = []
        for side, word in ((RAISE, "raising"), (LOWER, "lowering")):
            percent = wanted.get(side, 0.0)
            if self.steady and percent >= 100:
                parts.append(word)
            elif percent > 0:
                parts.append(f"{word} at {percent:.0f} %" if percent >= 0.5 else f"{word} at {percent:.1g} %")
        return " and ".join(parts) or "off"

    def _give(self, wanted: Mapping[str, float], now: float) -> str:
        self.gave = {side: wanted.get(side, 0.0) for side in self._driven}
        return self.give([(one, self.gave[side]) for side, one in self._driven.items()], now)

    def _off(self, setpoint: MethodAnswer, now: float) -> None:
        """Its schedule says nothing for now, or its program hasn't begun or is over."""
        self._give({}, now)
        self._record(None, {}, {})
        stands = setpoint.stands
        nothing = setpoint.what is Is.NOTHING and not (stands is not None and stands.cut)
        why = "the schedule has no setpoint for now" if nothing else says(setpoint).lower()
        self.show(f"Off: {why}")

    def _go_without(self, setpoint: MethodAnswer, reading: Reading | None, now: float) -> None:
        o = self.options
        no_setpoint = setpoint.what is not Is.VALUE
        why = f"No setpoint: {setpoint.why}" if no_setpoint else "There's no measurement that's new enough"
        longest = o.max_age
        if no_setpoint and o.setpoint_source == MEASUREMENT:
            longest = max(longest, o.setpoint_max_age)
        if not self._had and now - self._began < longest:
            # It has just begun: what it needs may come yet, and until then its outputs stay as they are
            self.show("Waiting for its first measurement" if not no_setpoint else "Waiting for its setpoint")
            self.waiting(why)
            self.run_again(min(max(longest - (now - self._began), 0.1), LOOKS_EVERY))
            return
        self.problem(why)
        if o.without == DEFAULT:
            self.gave = dict.fromkeys(self._driven, 0.0)
            self.show("The outputs are at their default state")
            self.stand_aside(why)
            return
        wanted = {side: float(getattr(o, f"{side}_without") or 0) for side in self._driven}
        self._give(wanted, now)
        self._record(None if no_setpoint else float(setpoint.value or 0), wanted, {})
        self.show(f"Without a measurement: {self._in_words(wanted)}")

    def _record(self, setpoint: float | None, wanted: Mapping[str, float], more: Mapping[int, float]) -> None:
        found = {RECORDED[side]: wanted.get(side, 0.0) for side in self._driven}
        if setpoint is not None:
            found[SETPOINT] = setpoint
        self.store(found | dict(more))

    # Its commands

    def set_setpoint(self, to: float) -> str:
        self._own_number()
        self.save_options(setpoint=to)
        self.run_again(0)
        return f"The setpoint is {self.with_unit(self.options.measurement, to)}"

    def change_setpoint(self, by: float) -> str:
        self._own_number()
        now = self.options.setpoint
        if now is None:
            raise ModuleError("No setpoint is set yet")
        return self.set_setpoint(now + by)

    def _own_number(self) -> None:
        source = self.options.setpoint_source
        if source != NUMBER:
            where = (
                "a method: change it there, under Methods, or put the program on another step"
                if source == METHOD
                else "another measurement: change the offset on this Function's page"
            )
            raise ModuleError(f"The setpoint comes from {where}. To type it, set Setpoint from to A number")

    def choose_method(self, method: Any) -> str:
        if self.options.setpoint_run is not None:
            # Which of the devices one goes by is the user's to say: a module can't change it
            if self.options.setpoint_source == METHOD:
                raise ModuleError(
                    'It goes by a run, which says where a method is: clear "Goes by the run" on this Function\'s '
                    "page first, or choose the method there"
                )
            raise ModuleError(
                'A run is still picked from before, which would say where the method is. Set "Setpoint from" to a '
                'method on this Function\'s page, and choose the method and clear "Goes by the run" there'
            )
        self.save_options(setpoint_source=METHOD, setpoint_method=method)
        if (self.options.setpoint_source, self.options.setpoint_method) != (METHOD, method):
            # It's started again with it, since something else was saved too
            return "The setpoint follows it"
        self.run_again(0)
        answer = self.tracked("setpoint")
        if answer.stands is not None:
            # One it has followed before would go on where it was
            self.program(self.options.setpoint_method).start_over()
            answer = self.tracked("setpoint")
        if answer.what is Is.VALUE and answer.value is not None:
            return f"The setpoint follows it: {self.with_unit(self.options.measurement, float(answer.value))} now"
        return "The setpoint follows it"
