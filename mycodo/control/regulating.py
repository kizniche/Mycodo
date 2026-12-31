"""What the PID and the bang-bang control have in common: a measurement, a setpoint, and an output to raise and
one to lower it."""

import time
from collections.abc import Callable, Mapping
from typing import Any

from mycodo.control import pid, timed
from mycodo.control.driving import (
    DEFAULT,
    HOLD,
    LOOKS_EVERY,
    ON_OFF,
    PAUSE,
    PAUSED,
    PERCENT,
    PWM,
    RESUME,
    Driven,
    Driving,
    limits,
)
from mycodo.methods import Away
from mycodo.methods.types import FROZEN
from mycodo.methods.words import says_after, time_left
from mycodo.module import Is, MethodAnswer, ModuleError, Reading, tracking, uptime
from mycodo.module.program import GOES_ON_WITHIN
from mycodo.module.tracking import MEASUREMENT, METHOD, NUMBER

# What it can: with one output, with one for each, or with one that does both
RAISE, LOWER, BOTH, ONE = "raise", "lower", "both", "one"
# The channels of what's recorded. The last is of the one that does both: only the bang-bang control has it
SETPOINT, RAISING, LOWERING, TOGETHER = 0, 1, 2, 3
RECORDED = {RAISE: RAISING, LOWER: LOWERING, ONE: TOGETHER}
OUTPUTS, HOW_LONG, WITHOUT = "Outputs", "How long", "Without a measurement"
# How long it holds the setpoint: always, or for a time from when it's there. And what's then.
ALWAYS, FOR = "always", "for"
OFF, GO_ON = "off", "go_on"
# What it's set to by hand, kept in run_state for a short stop of Mycodo
BY_HAND = "by_hand"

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

# It has no setpoint now, and is off for that
NO_SETPOINT = (Is.NOTHING, Is.NOT_STARTED, Is.FINISHED)
# Its setpoint is a number that's typed
BY_NUMBER: Any = {"option": "setpoint_source", "equals": NUMBER}
# It holds it for a set time
FOR_A_TIME: Any = {"option": "lasts", "equals": FOR}
ACTIONS: list[Any] = [
    {
        "id": "reached",
        "label": "When the setpoint is reached",
        "help": 'Only with "For a set time": when that begins to count. Once each time it begins.',
    },
    {
        "id": "over",
        "label": "When its time is over",
        "help": 'Only with "For a set time".',
    },
    {
        "id": "stands",
        "label": "When it waits after Mycodo was off",
        "help": 'Only with "For a set time". Its outputs are off then, until you press "Resume".',
    },
]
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
    {
        "id": "more_time",
        "label": "More time",
        "help": "Holds the setpoint for longer, this time only. When its time was over, it goes on.",
        "show_if": FOR_A_TIME,
        "fields": [
            {
                "id": "minutes",
                "type": "number",
                "label": "Minutes",
                "default": 5,
                "required": True,
                "help": "Less time with a minus: -5.",
            }
        ],
    },
    {
        "id": "start_time_over",
        "label": "Start its time over",
        "help": "Begins its time again: it counts from when the setpoint is reached.",
        "show_if": FOR_A_TIME,
        "confirm": "Begin its time again?",
    },
    HOLD,
    {
        "id": "by_hand",
        "label": "Set by hand",
        "help": "You say how much it gives, whatever is measured, until you press Resume: 80 % to keep a kettle "
        "boiling. Without a measurement that's new enough it stops all the same. It's automatic again if Mycodo was "
        "off for more than 10 minutes.",
        "fields": [
            {
                "id": "percent",
                "type": "number",
                "label": "How much",
                "unit": "%",
                "min": -100,
                "max": 100,
                "help": "Below 0 for the output that lowers it, where there's one for each. Bang-Bang Control only "
                "takes 100 and 0 for an output that's on or off. Without a number, it goes on with what it gives now.",
            }
        ],
    },
    PAUSE,
    RESUME | {"help": "Goes on after Hold, Set by hand and Pause, and when it waits since Mycodo was off."},
]


def options(
    types: list[str],
    raised_by: str,
    lowered_by: str,
    driven_by: Callable[[str, str, str], list[Any]] = limits,
    one_by: Callable[[str, str, str], list[Any]] | None = None,
    only_on_off: bool = False,
) -> tuple[list[Any], list[Any]]:
    """The options before and after those of the module itself.

    :param types: the types of output it can drive
    :param driven_by: gives the options that say how an output is driven, as ``limits()`` does
    :param one_by: the same for one output with a duty cycle that does both, for a module that can do that
    :param only_on_off: an output that's only on or off isn't switched for a part of the time (``Regulating.steady``)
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
    power = {
        "id": "power_value",
        "type": "text",
        "value_of": "setpoint_method",
        "values_in": "percent",
        "label": "Power from the program",
        "live": True,
        "section": "Setpoint",
        "show_if": {"option": "setpoint_source", "equals": METHOD},
        "drives": [f"{side}_output" for side in (RAISE, LOWER, *([ONE] if one_by is not None else []))],
        "below_0": f"{LOWER}_output",
        "only_on_off": only_on_off,
        "help": "One of the program's values that says how much the output gives, such as 75 % to keep a kettle "
        "boiling. In a step that has one, the output has that, whatever the setpoint is. In the others the setpoint "
        "is held.",
    }
    before = [
        {
            "id": "measurement",
            "type": "measurement",
            "label": "Measurement",
            "required": True,
            "help": "What is to be held at the setpoint, such as the temperature of one of your sensors.",
        },
        *tracking.options("setpoint", of="measurement", section="Setpoint"),
        power,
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
    how_long: dict[str, Any] = {"live": True, "section": HOW_LONG}
    after = [
        how_long
        | {
            "id": "lasts",
            "type": "select",
            "label": "Holds it",
            "choices": [
                {"value": ALWAYS, "label": "All the time"},
                {"value": FOR, "label": "For a set time, from when it's there"},
            ],
            "default": ALWAYS,
            "show_if": BY_NUMBER,
            "help": "For a set time: 66 °C for 60 minutes, counted from when it's 66 °C. For more than one step, such "
            "as a mash with several temperatures, make a program under Methods.",
        },
        how_long
        | {
            "id": "time_for",
            "type": "number",
            "label": "For",
            "unit": "minutes",
            "min": 0.1,
            "required": True,
            "show_if": FOR_A_TIME,
        },
        how_long
        | {
            "id": "time_near",
            "type": "measurement_value",
            "of": "measurement",
            "difference": True,
            "min": 0,
            "required": True,
            "label": "Close enough",
            "show_if": FOR_A_TIME,
            "help": "How far from the setpoint the time still counts, such as 1 °C. It has to be more than the "
            "distance at which this does nothing.",
        },
        how_long
        | {
            "id": "time_away",
            "type": "select",
            "label": "If it leaves that again, the time",
            "choices": [
                {"value": Away.WAIT.value, "label": "Waits until it's back"},
                {"value": Away.GO_ON.value, "label": "Goes on"},
                {"value": Away.OVER.value, "label": "Starts over, after a minute"},
            ],
            "default": Away.WAIT.value,
            "show_if": FOR_A_TIME,
            "help": "Without a measurement that's new enough it always waits.",
        },
        how_long
        | {
            "id": "time_then",
            "type": "select",
            "label": "After that",
            "choices": [
                {"value": OFF, "label": "Its outputs go off"},
                {"value": GO_ON, "label": "It goes on holding the setpoint"},
            ],
            "default": OFF,
            "show_if": FOR_A_TIME,
            "help": 'Another setpoint, "More time" or "Start its time over" begins again.',
        },
        how_long
        | {
            "id": "time_goes_on_within",
            "type": "duration",
            "label": "Goes on by itself if Mycodo was off for less than",
            "min": 0,
            "default": GOES_ON_WITHIN,
            "show_if": FOR_A_TIME,
            "help": 'After a longer time its outputs stay off until you press "Resume". 0 to always wait. Once its '
            "time is over and it goes on holding the setpoint, it always goes on by itself.",
        },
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
    # The options with a distance from the setpoint at which it does nothing, with what each is called
    idle_within: Mapping[str, str] = {}

    def setup(self) -> None:
        self._began = time.monotonic()
        # Whether it had a measurement and a setpoint since it began
        self._had = False
        sides = (RAISE, LOWER) if self.options.direction == BOTH else (self.options.direction,)
        self._driven = {side: Driven(self, f"{side}_", f"{side}_output", self.steady) for side in sides}
        self._timed = timed.Timed(self.run_state)
        # How its time stands, where it has one
        self._time: timed.Now | None = None
        self._hand_saved_at = float("-inf")
        super().setup()
        self._step = ""
        # How much its program says that it gives, in a step that does
        self.power: float | None = None
        # Whether what it's held at was set by hand
        self.hand = False
        if (before := self._as_it_was_by_hand()) is not None:
            self.held, self.hand = before, True

    def teardown(self) -> None:
        if hasattr(self, "hand"):
            self._timed.save(self.clock_right)
            self._save_by_hand()

    @classmethod
    def validate(cls, options: Any) -> None:
        if (
            options.direction == BOTH
            and options.raise_output is not None
            and options.lower_output is not None
            and options.raise_output.channel == options.lower_output.channel
        ):
            raise ModuleError("The same output can't both raise and lower it: choose another one for one of them")
        if options.setpoint_source != NUMBER or options.lasts != FOR or options.time_near is None:
            return
        if options.time_near <= 0:
            raise ModuleError('"Close enough" has to be more than 0')
        for option, label in cls.idle_within.items():
            if (getattr(options, option) or 0.0) >= options.time_near:
                raise ModuleError(
                    f'"Close enough" has to be more than "{label}": it does nothing within that distance, so its time '
                    "might never count"
                )

    def driven(self) -> Mapping[str, Driven]:
        return self._driven

    def work_out(self, now: float, setpoint: float, reading: Reading) -> dict[str, float]:
        """How much is wanted of each output, in percent."""
        raise NotImplementedError

    def hold_on(self, now: float, setpoint: float, reading: Reading) -> None:
        """A run while it's held, or set by hand (``self.hand``)."""

    def begin_anew(self) -> None:
        """Its program says how much it gives: what was worked out before that counts no more when it's to be held
        again, at another setpoint most likely."""

    def _is_of(self) -> list[Any]:
        """What's kept over a stop belongs to: with another measurement or output it's another one."""
        raise NotImplementedError

    def more_to_record(self) -> dict[int, float]:
        return {}

    def run(self) -> None:
        now = time.monotonic()
        self._time = self._look_at_its_time()
        if self.paused:
            self.problem("")
            self._say("Paused")
            self.stand_aside("Paused")
            return
        if why := self._why_its_off():
            self.problem("")
            self._switched_off(why, now)
            return
        setpoint = self.tracked("setpoint")
        stands = setpoint.stands
        self._step = (stands.name or f"Step {stands.number}") if stands is not None and stands.number else ""
        self.power = self._power_now()
        if self.power is None and (setpoint.what in NO_SETPOINT or self._power_is_off()):
            self.problem("")
            self._off(setpoint, now)
            return
        reading = self.reading(self.options.measurement, self.options.max_age)
        value = float(setpoint.value) if setpoint.what is Is.VALUE and setpoint.value is not None else None
        if (value is None and self.power is None) or reading is None:
            self._go_without(setpoint, reading, now)
            return
        self._had = True
        self.problem("")
        if self.held is not None:
            if value is not None:
                self.hold_on(now, value, reading)
            wanted = dict(self.held)
            if self.hand and now - self._hand_saved_at >= timed.SAVED_EVERY:
                self._save_by_hand()
        elif self.power is not None:
            self.begin_anew()
            try:
                wanted = self._from_percent(self.power)
            except ModuleError as error:
                # Refused as it was saved, unless the output is another one since
                wanted = {}
                self.problem(f"The program says {self.power:.3g} %. {error}")
        else:
            assert value is not None
            wanted = self.work_out(now, value, reading)
        said = self._give(wanted, now)
        self._record(value, wanted, self.more_to_record())
        parts = [
            self._now(reading),
            f"setpoint {self.with_unit(self.options.measurement, value)}" if value is not None else "",
            self._in_words(wanted),
        ]
        how = "by hand" if self.hand else "held" if self.held is not None else ""
        if not how and self.power is not None:
            how = "as the program says"
        line = ", ".join(one for one in (*parts, how, self._time_in_words()) if one)
        more = f". {said}" if said else ""
        self._say(line + more, self._in_words(wanted) + more)
        if self._time is not None and self._time.counts and self._time.left > 0:
            # Its time is over when it is, not at the next run
            self.run_again(self._time.left)

    def _its_power(self) -> MethodAnswer | None:
        o = self.options
        if o.setpoint_source != METHOD or not o.power_value or o.setpoint_method is None:
            return None
        return self.method("setpoint_method").other(o.power_value)

    def _power_now(self) -> float | None:
        """How much its program says that it gives, in percent. None: nothing for now, so the setpoint is held, or
        nothing at all (``_power_is_off()``)."""
        answer = self._its_power()
        if answer is None or answer.what is not Is.VALUE or answer.value is None:
            return None
        return float(answer.value) * 100 if isinstance(answer.value, bool) else float(answer.value)

    def _power_is_off(self) -> bool:
        """Whether its step has a power that's off for now, since it's frozen and somebody should be there. The setpoint
        isn't held instead: that could take all the output has."""
        answer = self._its_power()
        return answer is not None and answer.what is Is.NOTHING and answer.why == FROZEN

    def _say(self, text: str, gives: str = "") -> None:
        """What it's doing: in a line, and for a page that shows it in parts.

        :param gives: only what it asks of its outputs, for a page that shows the rest beside it
        """
        mode = "paused" if self.paused else "by_hand" if self.hand else "hold" if self.held is not None else "auto"
        details: dict[str, Any] = {"mode": mode} | ({"gives": gives} if gives else {})
        if mode == "by_hand":
            details |= {"percent": self._percent_by_hand(self.held or {}), "only_on_off": self._only_on_off()}
        if self._step and not self.paused:
            details["step"] = self._step
        if self.power is not None and mode == "auto":
            details["power"] = self.power
        if self._time is not None:
            its = self._time
            details |= {
                "time_left": round(its.left),
                "time_counts": its.counts,
                "time_reached": its.reached,
                "time_over": its.over,
                "time_stands": its.stands,
            }
        self.show(text, **details)

    # A set time

    def _set_time(self) -> timed.Settings | None:
        o = self.options
        if o.setpoint_source != NUMBER or o.lasts != FOR or o.setpoint is None or not o.time_for or not o.time_near:
            return None
        within = GOES_ON_WITHIN if o.time_goes_on_within is None else o.time_goes_on_within
        return timed.Settings(float(o.time_for) * 60, float(o.time_near), Away(o.time_away or Away.WAIT), float(within))

    def _look_at_its_time(self) -> timed.Now | None:
        """How its time stands with what's measured now. It runs the Actions for what came of that."""
        settings = self._set_time()
        if settings is None:
            self._timed.forget()
            return None
        o = self.options
        found = self._timed.look(settings, float(o.setpoint), self.reading(o.measurement, o.max_age), self.clock_right)
        if found.news:
            goal = self.with_unit(o.measurement, o.setpoint)
            messages = {
                timed.REACHED: f"It's at {goal}",
                timed.OVER: f"Its time at {goal} is over",
                timed.STANDS: self._stands_in_words(found),
            }
            self.run_actions_in_order(
                *((one, {"message": messages[one], "setpoint": o.setpoint}) for one in found.news)
            )
        return found

    def _why_its_off(self) -> str:
        """Why its outputs are off by its set time, or nothing."""
        if self._time is None:
            return ""
        if self._time.stands:
            return self._stands_in_words(self._time)
        if self._time.over and self.options.time_then != GO_ON:
            return f"its time at {self.with_unit(self.options.measurement, self.options.setpoint)} is over"
        return ""

    @staticmethod
    def _stands_in_words(its: timed.Now) -> str:
        off = f" for {time_left(its.off)}" if its.off else ""
        return f'Mycodo was off{off}. "Resume" goes on, with {time_left(its.left)} left'

    def _time_in_words(self) -> str:
        its = self._time
        if its is None:
            return ""
        if its.over:
            return "its time is over"
        left = f"{time_left(its.left)} left"
        if not its.reached:
            return f"{time_left(its.left)} from when it's there"
        if its.counts:
            return left
        return f"{left}, waits until it's back" if its.away else f"{left}, waits for the measurement"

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
        whose = f'"{self._step}"' if self._step else "the schedule"
        self._not_by_hand()
        if setpoint.why == FROZEN or self._power_is_off():
            self._say(f"Off: {FROZEN[0].lower()}{FROZEN[1:]}")
            return
        self._say(f"Off: {f'{whose} has no setpoint for now' if nothing else says_after(setpoint)}")

    def _switched_off(self, why: str, now: float) -> None:
        """Its set time is over, or it waits since Mycodo was off."""
        self._give({}, now)
        self._record(None, {}, {})
        self._not_by_hand()
        # And not held any more: what it gave then isn't for another setpoint, or for more time
        self.held = None
        self._say(f"Off: {why}")

    def _go_without(self, setpoint: MethodAnswer, reading: Reading | None, now: float) -> None:
        o = self.options
        no_setpoint = setpoint.what is not Is.VALUE and self.power is None
        why = f"No setpoint: {setpoint.why}" if no_setpoint else "There's no measurement that's new enough"
        longest = o.max_age
        if no_setpoint and o.setpoint_source == MEASUREMENT:
            longest = max(longest, o.setpoint_max_age)
        if not self._had and now - self._began < longest:
            # It has just begun: what it needs may come yet, and until then its outputs stay as they are
            self._say("Waiting for its first measurement" if not no_setpoint else "Waiting for its setpoint")
            self.waiting(why)
            self.run_again(min(max(longest - (now - self._began), 0.1), LOOKS_EVERY))
            return
        self.problem(why)
        if o.without == DEFAULT:
            self.gave = dict.fromkeys(self._driven, 0.0)
            self._say("The outputs are at their default state")
            self.stand_aside(why)
            return
        wanted = {side: float(getattr(o, f"{side}_without") or 0) for side in self._driven}
        self._give(wanted, now)
        self._record(None if setpoint.value is None else float(setpoint.value), wanted, {})
        self._say(f"Without a measurement: {self._in_words(wanted)}")

    def _record(self, setpoint: float | None, wanted: Mapping[str, float], more: Mapping[int, float]) -> None:
        found = {RECORDED[side]: wanted.get(side, 0.0) for side in self._driven}
        if setpoint is not None:
            found[SETPOINT] = setpoint
        self.store(found | dict(more))

    # Its commands

    def set_setpoint(self, to: float) -> str:
        self._own_number()
        before = self.options.setpoint
        self.save_options(setpoint=to)
        self.run_again(0)
        said = f"The setpoint is {self.with_unit(self.options.measurement, to)}"
        if self.hand:
            return f"{said}. Its output is set by hand: it goes by that once you press Resume"
        if self._time is not None and self._time.over and self.options.setpoint == before:
            return f'{said}, as before, and its time is over. "Start its time over" begins it again'
        return said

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
                "a method: change it there, under Methods, put the program on another step, or set an offset on this "
                "Function's page"
                if source == METHOD
                else "another measurement: change the offset on this Function's page"
            )
            raise ModuleError(f"The setpoint comes from {where}. To type it, set Setpoint from to A number")

    def more_time(self, minutes: float) -> str:
        settings = self._has_a_time()
        # What it has had until now
        self._look_at_its_time()
        self._timed.more_time(settings, float(self.options.setpoint), minutes * 60)
        return self._now_it_is()

    def start_time_over(self) -> str:
        self._has_a_time()
        self._timed.start_over()
        return self._now_it_is()

    def _has_a_time(self) -> timed.Settings:
        settings = self._set_time()
        if settings is None:
            raise ModuleError(
                'It holds the setpoint all the time. Set "Holds it" to "For a set time" on this Function\'s page first'
            )
        return settings

    def _now_it_is(self) -> str:
        self.run_again(0)
        self._time = self._look_at_its_time()
        said = self._why_its_off() or self._time_in_words()
        return said[:1].upper() + said[1:]

    def resume(self) -> str:
        settings = self._set_time()
        stood = settings is not None and self._timed.resume(settings, float(self.options.setpoint))
        if stood and not self.paused and self.held is None:
            return self._now_it_is()
        self.hand = False
        self.run_state.pop(BY_HAND, None)
        return super().resume()

    def hold(self) -> str:
        self._isnt_off_by_its_time()
        self._isnt_off_while_frozen()
        if self.hand:
            # It goes on giving that
            self.hand = False
            self.run_state.pop(BY_HAND, None)
        return super().hold()

    def pause(self) -> str:
        self._not_by_hand()
        return super().pause()

    # By hand

    def by_hand(self, percent: float | None = None) -> str:
        self._isnt_off_by_its_time()
        setpoint = self.tracked("setpoint")
        if setpoint.what in NO_SETPOINT and self._power_now() is None:
            raise ModuleError("Its outputs are off, since there's no setpoint now")
        self._isnt_off_while_frozen()
        if percent is not None:
            wanted = self._from_percent(percent)
        else:
            wanted = {} if self.paused else dict(self.held or self.gave)
        wanted = {side: wanted.get(side, 0.0) for side in self._driven}
        self.held, self.hand = wanted, True
        self.run_state.pop(PAUSED, None)
        self._save_by_hand()
        self.run_again(0)
        return f"By hand: {self._in_words(wanted)}"

    def _isnt_off_by_its_time(self) -> None:
        self._time = self._look_at_its_time()
        if why := self._why_its_off():
            raise ModuleError(f"Its outputs are off: {why}")

    def _isnt_off_while_frozen(self) -> None:
        if self._power_is_off():
            raise ModuleError(f"Its outputs are off: {FROZEN[0].lower()}{FROZEN[1:]}")

    def _from_percent(self, percent: float) -> dict[str, float]:
        """What's asked of each output for what a user typed."""
        if len(self._driven) == 1:
            ((side, one),) = self._driven.items()
            if percent < 0 and side == ONE:
                raise ModuleError("One output that does both takes 0 to 100 %")
            if percent < 0 and side == RAISE:
                raise ModuleError("Below 0 is for an output that lowers, and there's none here: it takes 0 to 100 %")
            found = {side: abs(percent)}
        else:
            found = {RAISE: max(percent, 0.0), LOWER: max(-percent, 0.0)}
        for side, wanted in found.items():
            one = self._driven[side]
            if self.steady and one.about().type == ON_OFF and wanted not in (0, 100):
                raise ModuleError("This output is only on or off here: 100 % is on, and 0 % is off")
            found[side] = one.reach().give(wanted)
        return found

    def _percent_by_hand(self, wanted: Mapping[str, float]) -> float:
        """The same as one number, as it's typed."""
        if len(self._driven) == 1:
            return next(iter(wanted.values()), 0.0)
        return wanted.get(RAISE, 0.0) or -wanted.get(LOWER, 0.0)

    def _only_on_off(self) -> bool:
        """Whether it only takes 100 and 0 by hand."""
        return self.steady and all(one.about().type == ON_OFF for one in self._driven.values())

    def _not_by_hand(self) -> None:
        if self.hand:
            self.held, self.hand = None, False
            self.run_state.pop(BY_HAND, None)

    def _save_by_hand(self) -> None:
        if self.hand:
            self.run_state[BY_HAND] = {"gives": self.held, "ran": uptime.now().plain(), "of": self._is_of()}
            self._hand_saved_at = time.monotonic()

    def _as_it_was_by_hand(self) -> dict[str, float] | None:
        saved = self.run_state.get(BY_HAND)
        if not isinstance(saved, Mapping) or saved.get("of") != self._is_of():
            return None
        ago = uptime.since(saved.get("ran"))
        if ago is None or ago > pid.KEPT_FOR:
            self.run_state.pop(BY_HAND, None)
            return None
        return {side: float(saved["gives"].get(side) or 0.0) for side in self._driven}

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
