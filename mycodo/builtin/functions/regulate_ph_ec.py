"""Keeps the pH and the electrical conductivity of a nutrient solution in range, with doses."""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from mycodo.control import dosing
from mycodo.control.driving import PAUSED, RESUME
from mycodo.control.regulating import NO_SETPOINT
from mycodo.methods import Is
from mycodo.module import Function, FunctionModule, ModuleError, Reading, tracking

PH, EC = "ph", "ec"
NAMES = {PH: "pH", EC: "EC"}
# The solutions, by what their options' IDs begin with: what each is called in a sentence and as a measurement
RAISE, LOWER = "ph_raise", "ph_lower"
NUTRIENTS = ("ec_a", "ec_b", "ec_c", "ec_d")
SOLUTIONS = {
    RAISE: ("base", "Base"),
    LOWER: ("acid", "Acid"),
    "ec_a": ("nutrient A", "Nutrient A"),
    "ec_b": ("nutrient B", "Nutrient B"),
    "ec_c": ("nutrient C", "Nutrient C"),
    "ec_d": ("nutrient D", "Nutrient D"),
}
# Where a measurement stands
LOW, WITHIN, HIGH = "low", "within", "high"
# The lists of Actions
DANGER, TOO_HIGH, MISSING, STOPPED = "danger", "ec_high", "missing", "stopped"
# What's saved: when the Actions of each list ran last, for what's still so
TOLD = "told"
# And since when it's active. It's gone when a user deactivates it, and stays over a restart
ACTIVE = "active"
ALL = "all"
# Seconds between two looks at a pump that's still giving its dose
LOOKS_EVERY = 1.0
# The first measurements in the list are volumes, and these are the times of pumps that are on or off
TIMES_FROM = len(SOLUTIONS)

MEASURED_PH = {"option": "ph_measurement", "given": True}
MEASURED_EC = {"option": "ec_measurement", "given": True}


def _setpoint(which: str, shown: Mapping[str, Any], default: float | None) -> list[Any]:
    """The options of a setpoint, which are only there with a measurement."""
    name = f"{which}_setpoint"
    found = tracking.options(name, of=f"{which}_measurement", label=f"{NAMES[which]} Setpoint", section=NAMES[which])
    for option in found:
        if option["id"] == f"{name}_source":
            option["show_if"] = shown
        if option["id"] == name and default is not None:
            option["default"] = default
    return found


def _value(which: str, name: str, label: str, help_: str, difference: bool = False, **more: Any) -> Any:
    return {
        "id": f"{which}_{name}",
        "type": "measurement_value",
        "of": f"{which}_measurement",
        **({"difference": True, "min": 0} if difference else {}),
        "label": label,
        "live": True,
        "section": NAMES[which],
        "show_if": MEASURED_PH if which == PH else MEASURED_EC,
        "help": help_,
        **more,
    }


def _measurement(which: str, help_: str) -> list[Any]:
    return [
        {
            "id": f"{which}_measurement",
            "type": "measurement",
            "label": f"{NAMES[which]} Measurement",
            "section": NAMES[which],
            "help": help_,
        },
        {
            "id": f"{which}_max_age",
            "type": "duration",
            "label": f"{NAMES[which]} Max Age",
            "min": 1,
            "default": 360,
            "live": True,
            "section": NAMES[which],
            "show_if": MEASURED_PH if which == PH else MEASURED_EC,
            "help": "Nothing is given by a measurement that's older than this.",
        },
    ]


def _doses() -> list[Any]:
    """The measurements: each solution as a volume, and then each as a time."""
    found: list[Any] = []
    for kind, unit, more, help_ in (
        ("volume", "milliliter", "", "Each dose of a pump that gives a volume."),
        ("duration_time", "second", ", time", "Each dose of a pump that's on or off: for how long it was on."),
    ):
        for _, name in SOLUTIONS.values():
            found.append({"channel": len(found), "kind": kind, "unit": unit, "name": name + more, "help": help_})
    return found


MODULE: FunctionModule = {
    "kind": "function",
    "id": "regulate_ph_ec",
    "name": "Regulate pH and Electrical Conductivity",
    "description": "Keeps a nutrient solution in range, as for hydroponics: acid and base for the pH, and up to four "
    "nutrients for the electrical conductivity (EC). It gives a small dose, waits for it to mix, and measures again.",
    "guide": [
        "Every period it looks at the pH and the EC, and gives one dose when something is out of range. What comes "
        "first is a pH in the danger range. Then come the nutrients, since they change the pH too, and then the pH.",
        "To set it up: choose the measurements, the outputs of your pumps, and how much one dose is. An output is "
        "a relay that's on for some seconds, or a pump that gives a volume. Either of the two measurements can be left "
        "out, and so can any pump that you don't have.",
        "Begin with small doses. Two doses that are too small cost you ten minutes. Acid that's too much has to be "
        "corrected with base.",
        "The period has to be long enough for a dose to mix and for the sensors to see it. The next dose also waits "
        "for a measurement that was taken after the last one.",
        "When several doses change nothing, it stops giving that solution and runs the Actions for it: the bottle may "
        "be empty, or the sensor isn't in the water. Press Dose Again once you've found out.",
        "To empty a tube of air or to dose by hand, press Pause first. The pumps are yours then, until you resume it.",
    ],
    "period": 300,
    "on_change": True,
    "period_help": "How long it waits from one dose to the next, so that it can mix.",
    "clock": [f"{which}_setpoint{tracking.WAIT_FOR_CLOCK}" for which in (PH, EC)],
    "actions": [
        {
            "id": DANGER,
            "label": "When the pH is in the danger range",
            "help": "Such as a message to your phone.",
        },
        {
            "id": TOO_HIGH,
            "label": "When the EC is too high",
            "help": "No nutrient can lower it. Have a message sent, or open a valve for fresh water for some seconds.",
        },
        {
            "id": MISSING,
            "label": "When a measurement is missing",
            "help": "The pH or the EC has no value that's new enough, so nothing is given for it.",
        },
        {
            "id": STOPPED,
            "label": "When a solution isn't given any more",
            "help": "Its doses changed nothing, or it's had the most per day.",
        },
    ],
    "measurements": _doses(),
    "options": [
        *_measurement(PH, "Empty: the pH isn't regulated."),
        *_setpoint(PH, MEASURED_PH, 5.85),
        _value(
            PH,
            "hysteresis",
            "pH Hysteresis",
            "How far it may be from the setpoint, above and below. With 5.85 and 0.35, nothing is given from 5.5 to "
            "6.2.",
            difference=True,
            default=0.35,
            required=True,
        ),
        _value(
            PH,
            "danger_low",
            "pH Danger Range: Low",
            "Below this, base is given before anything else. Empty: there's none.",
            default=5.0,
        ),
        _value(
            PH,
            "danger_high",
            "pH Danger Range: High",
            "Above this, acid is given before anything else. Empty: there's none.",
            default=7.0,
        ),
        *dosing.options(
            RAISE, "Output: pH Dose Raise (Base)", "The pump with the solution that raises the pH.", "pH", MEASURED_PH
        ),
        *dosing.options(
            LOWER, "Output: pH Dose Lower (Acid)", "The pump with the solution that lowers the pH.", "pH", MEASURED_PH
        ),
        *_measurement(EC, "Empty: the EC isn't regulated."),
        *_setpoint(EC, MEASURED_EC, None),
        _value(
            EC,
            "hysteresis",
            "EC Hysteresis",
            "How far it may be from the setpoint, above and below.",
            difference=True,
            required=True,
        ),
        *(
            option
            for key, letter in zip(NUTRIENTS, "ABCD", strict=True)
            for option in dosing.options(
                key,
                f"Output: EC Dose Nutrient {letter}",
                "The pump with this nutrient. How much of each is given is their ratio.",
                "EC",
                MEASURED_EC,
            )
        ),
        {
            "id": "ec_wait",
            "type": "duration",
            "label": "Wait Between Nutrients",
            "min": 0,
            "default": 30,
            "live": True,
            "section": "EC",
            "show_if": MEASURED_EC,
            "help": "They're given one after the other, since some of them form a solid where they meet undiluted. "
            "This is how long it waits after each.",
        },
        {
            "id": "effect_doses",
            "type": "integer",
            "label": "Stop After Doses Without Effect",
            "min": 0,
            "max": 1000,
            "default": 10,
            "live": True,
            "section": "When something is wrong",
            "help": "After this many doses that changed too little together, the solution isn't given any more until "
            "you press Dose Again. 0: it's never stopped.",
        },
        _value(
            PH,
            "effect",
            "Smallest Effect on the pH",
            "What those doses have to change together. Lower it, or allow more doses, for a large tank.",
            difference=True,
            default=0.1,
            section="When something is wrong",
        ),
        _value(
            EC,
            "effect",
            "Smallest Effect on the EC",
            "The same for the nutrients.",
            difference=True,
            default=100,
            section="When something is wrong",
        ),
        {
            "id": "tell_again",
            "type": "duration",
            "label": "Tell Again After",
            "min": 0,
            "default": 43200,
            "live": True,
            "section": "When something is wrong",
            "help": "The Actions run once when something goes wrong, and again after this long if it's still so. 0: "
            "only once.",
        },
    ],
    "commands": [
        {
            "id": "dose_again",
            "label": "Dose Again",
            "help": "After it stopped giving a solution since the doses changed nothing.",
        },
        {
            "id": "pause",
            "label": "Pause",
            "help": "Gives nothing until it's resumed, also after a restart. The pumps are yours meanwhile.",
        },
        RESUME | {"help": "Goes on after Pause. It waits for a period first, so that what you gave by hand can mix."},
        {
            "id": "reset_totals",
            "label": "Reset Totals",
            "help": "Counts from 0 again, for instance with a new bottle.",
            "fields": [
                {
                    "id": "solution",
                    "type": "select",
                    "label": "Of",
                    "choices": [
                        {"value": ALL, "label": "All of them"},
                        *({"value": key, "label": name} for key, (_, name) in SOLUTIONS.items()),
                    ],
                    "default": ALL,
                    "required": True,
                }
            ],
        },
    ],
}


@dataclass(frozen=True)
class Side:
    """How the pH or the EC stands."""

    which: str
    measurement: Any
    # The newest value, if it's new enough
    reading: Reading | None
    # What it's to be between. None without a setpoint
    low: float | None = None
    high: float | None = None
    # Whether the value was measured after the last dose
    fresh: bool = False
    # Why there's no setpoint, where that's something wrong
    wrong: str = ""

    @property
    def stands(self) -> str:
        """Where it stands, or nothing when that can't be said."""
        if self.reading is None or not self.fresh or self.low is None or self.high is None:
            return ""
        value, little = self.reading.value, dosing.AS_GOOD_AS
        return LOW if value < self.low - little else HIGH if value > self.high + little else WITHIN


class RegulatePHEC(Function):
    def setup(self) -> None:
        o = self.options
        if o.ph_measurement is None and o.ec_measurement is None:
            raise ModuleError("Choose the measurement of the pH, of the EC, or both")
        self._began = time.monotonic()
        self._solutions = {
            key: dosing.Solution(self, key, name)
            for key, (name, _) in SOLUTIONS.items()
            if getattr(o, f"{key}_output") is not None
            and getattr(o, f"{PH if key in (RAISE, LOWER) else EC}_measurement") is not None
        }
        if not self._solutions:
            raise ModuleError("Choose the output of at least one pump, for a measurement that's chosen too")
        for solution in self._solutions.values():
            solution.look()
        self._effects = {
            RAISE: dosing.Effect(self, RAISE, upwards=True),
            LOWER: dosing.Effect(self, LOWER, upwards=False),
            EC: dosing.Effect(self, EC, upwards=True),
        }
        # When it looked last, the nutrients still to be given, when the next of them is, and those that weren't given
        # though the others were
        self._looked: float | None = None
        self._queue: list[str] = []
        self._next = 0.0
        self._owed: list[str] = []
        # Whether these are the ones that weren't, whether one of them was given by now, and the EC before it
        self._catches_up = False
        self._round_gave = False
        self._round_counted = False
        self._round_value = 0.0
        if ACTIVE not in self.run_state:
            self.run_state[ACTIVE] = dosing.moment(self.clock_right)
        # The solution that was given last and when, and what's wrong now, by what it's about
        self._last = ""
        self._last_at: datetime | None = None
        self._wrong: dict[str, str] = {}

    @classmethod
    def validate(cls, options: Any) -> None:
        # What isn't chosen yet is looked at in setup(): it's added before anything can be
        o = options
        channels = [getattr(one, "channel", None) for key in SOLUTIONS if (one := getattr(o, f"{key}_output"))]
        if len(set(channels)) != len(channels):
            raise ModuleError("Each solution needs an output of its own")
        for which in (PH, EC):
            hysteresis = getattr(o, f"{which}_hysteresis")
            if getattr(o, f"{which}_measurement") is not None and hysteresis is not None and hysteresis <= 0:
                raise ModuleError(f'"{NAMES[which]} Hysteresis" has to be more than 0')
        if o.ph_measurement is None:
            return
        low, high = o.ph_danger_low, o.ph_danger_high
        if low is not None and high is not None and low >= high:
            raise ModuleError("The low end of the danger range has to be below the high end")
        if o.ph_setpoint_source == tracking.NUMBER and o.ph_setpoint is not None:
            away = o.ph_hysteresis or 0.0
            lowest, highest = o.ph_setpoint - away + dosing.AS_GOOD_AS, o.ph_setpoint + away - dosing.AS_GOOD_AS
            if (low is not None and lowest < low) or (high is not None and highest > high):
                raise ModuleError("The danger range has to begin outside of what the pH is allowed to be")

    def run(self) -> None:
        now = time.monotonic()
        if self.run_state.get(PAUSED):
            self._queue, self._owed = [], []
            self.problem("")
            self.show("Paused", mode="paused")
            self.stand_down("Paused")
            return
        sides = {which: self._side(which) for which in (PH, EC)}
        ec = sides[EC]
        if ec is None or ec.low is None:
            # Its program was stopped, for one: the rest of them isn't wanted any more
            self._queue, self._owed = [], []
        if self._queue:
            self._go_on(now)
        elif self._is_due(now):
            self._look(now, sides)
        self._say(now, sides)

    # What's measured

    def _since_last_dose(self) -> float | None:
        """Seconds since the last dose was over. None: there was none."""
        saved = self.state.get(dosing.LAST)
        if not isinstance(saved, Mapping):
            return None
        ago = dosing.since(saved, self.clock_right)
        # When that was isn't known: before this began, in any case
        return time.monotonic() - self._began if ago is None else ago - float(saved.get("lasts") or 0.0)

    def _side(self, which: str) -> Side | None:
        o = self.options
        measurement = getattr(o, f"{which}_measurement")
        if measurement is None:
            return None
        reading = self.reading(measurement, getattr(o, f"{which}_max_age"))
        fresh = reading is not None and self._is_new(reading)
        setpoint, away = self.tracked(f"{which}_setpoint"), float(getattr(o, f"{which}_hysteresis") or 0.0)
        if setpoint.what is Is.VALUE and setpoint.value is not None:
            value = float(setpoint.value)
            return Side(which, measurement, reading, value - away, value + away, fresh)
        wrong = "" if setpoint.what in NO_SETPOINT else setpoint.why or "There's no setpoint"
        return Side(which, measurement, reading, fresh=fresh, wrong=wrong)

    def _is_new(self, reading: Reading) -> bool:
        """Whether it was measured after the last dose, and since this is active: something may have been given by hand
        before."""
        since, active = self._since_last_dose(), dosing.since(self.run_state.get(ACTIVE), self.clock_right)
        return (since is None or reading.age < since) and (active is None or reading.age <= active)

    def _waits_for_it(self, side: Side) -> bool:
        """Whether a value is still to come: one from after the last dose, or the first one of all."""
        if side.reading is None:
            return time.monotonic() - self._began < float(getattr(self.options, f"{side.which}_max_age"))
        return not side.fresh

    # When it looks, and what it does then

    def _left(self, now: float) -> float:
        """Seconds until it looks again."""
        period = self.period or float(MODULE["period"] or 0)
        left = 0.0 if self._looked is None else self._looked + period - now
        since = self._since_last_dose()
        return left if since is None else max(left, period - since)

    def _is_due(self, now: float) -> bool:
        # Its period's own run can be a moment early
        return self._left(now) <= 0.5 and not (self._last and self._solutions[self._last].busy)

    def _look(self, now: float, sides: Mapping[str, Side | None]) -> None:
        ph, ec = sides[PH], sides[EC]
        danger = self._danger(ph)
        if not danger and any(side is not None and self._waits_for_it(side) for side in (ph, ec)):
            # It looks as soon as that's there
            return
        self._looked = now
        self._wrong = {}
        for side in (ph, ec):
            if side is not None:
                self._see_whether_its_there(side)
        if ph is not None and ph.reading is not None and ph.fresh:
            if danger:
                says = "low" if danger == RAISE else "high"
                self._tell(DANGER, DANGER, f"The pH is dangerously {says}: {ph.reading.value:.2f}", ph)
            else:
                self._is_over(DANGER)
        if ec is not None and (stands := ec.stands):
            if stands == HIGH:
                self._tell(TOO_HIGH, TOO_HIGH, f"The EC is too high: {self._in_words(ec)}. Add water", ec)
            else:
                self._is_over(TOO_HIGH)
            if stands != LOW:
                self._owed = []
                self._effects[EC].not_needed()
        if ph is not None and (stands := ph.stands):
            # Once it's been where one of them isn't needed, its doses are counted anew
            if stands != LOW and danger != RAISE:
                self._effects[RAISE].not_needed()
            if stands != HIGH and danger != LOWER:
                self._effects[LOWER].not_needed()
        # Without a setpoint nothing is given, also then: the tank may have been emptied
        if danger and ph is not None and ph.low is not None and self._give(danger, ph):
            return
        if ec is not None and ec.stands == LOW and self._begin_round(now, ec):
            return
        if not danger and ph is not None and ph.stands in (LOW, HIGH):
            self._give(RAISE if ph.stands == LOW else LOWER, ph)

    def _danger(self, ph: Side | None) -> str:
        """The solution that a pH in the danger range needs, or nothing."""
        if ph is None or ph.reading is None or not ph.fresh:
            return ""
        low, high = self.options.ph_danger_low, self.options.ph_danger_high
        if low is not None and ph.reading.value < low:
            return RAISE
        return LOWER if high is not None and ph.reading.value > high else ""

    def _may_give(self, effect: str, keys: list[str], side: Side) -> bool:
        """Whether these solutions can be given: not when their doses change nothing, or there was enough today."""
        o, its = self.options, self._effects[effect]
        name = "nutrients" if effect == EC else SOLUTIONS[effect][0]
        if not keys or side.reading is None:
            return False
        most = int(o.effect_doses or 0)
        if its.stopped and not most:
            its.forget()
            self._is_over(f"{STOPPED}_{effect}")
        if not its.stopped and its.is_missing(
            side.reading.value, float(getattr(o, f"{side.which}_effect") or 0.0), most
        ):
            still = f"the {NAMES[side.which]} is still {self._in_words(side)}"
            if its.failed:
                why = f"after {its.doses} doses, {its.failed} of which failed, {still}. Is the pump working?"
            else:
                why = f"after {its.doses} doses, {still}. Is the bottle empty?"
            its.stop(f"Stopped giving {name}: {why}")
            self.log.error("%s", its.stopped)
        if its.stopped:
            self._tell(f"{STOPPED}_{effect}", STOPPED, its.stopped, side)
            return False
        if enough := [self._solutions[key].name for key in keys if self._solutions[key].is_enough()]:
            # Without one of them, the others would be a mix that nobody wanted
            why = f"No more {' and '.join(enough)} today: that's the most per day"
            self._wrong[effect] = why
            self._tell(f"most_{effect}", STOPPED, why, side)
            return False
        self._is_over(f"most_{effect}")
        return True

    def _give(self, key: str, side: Side) -> bool:
        """Give a dose of acid or base. Returns whether it was tried."""
        if not self._may_give(key, [key] if key in self._solutions else [], side) or side.reading is None:
            return False
        given = self._dose(key) is not None
        if given or self._solutions[key].uncertain:
            self._effects[key].dosed(side.reading.value, failed=not given)
        return True

    def _dose(self, key: str) -> float | None:
        solution = self._solutions[key]
        lasts = solution.give()
        if lasts is None:
            self._wrong[key] = solution.problem
            self.log.warning("%s", solution.problem)
            return None
        self._last, self._last_at = key, datetime.now()
        channel = list(SOLUTIONS).index(key) + (0 if solution.is_volume else TIMES_FROM)
        self.store({channel: solution.dose})
        return lasts

    def _begin_round(self, now: float, ec: Side) -> bool:
        """Give the nutrients, one after the other. Returns whether it was begun."""
        keys = [key for key in NUTRIENTS if key in self._solutions]
        if not self._may_give(EC, keys, ec) or ec.reading is None:
            return False
        # Those that weren't given last time come first, and only they, so that the ratio is right again
        self._catches_up = bool(self._owed)
        self._queue, self._owed = self._owed or keys, []
        self._next, self._round_gave, self._round_counted = now, False, False
        self._round_value = ec.reading.value
        self._go_on(now)
        return True

    def _go_on(self, now: float) -> None:
        """Give what's next of the nutrients, if it's time for it."""
        while self._queue and now >= self._next and not (self._last and self._solutions[self._last].busy):
            key = self._queue.pop(0)
            lasts = self._dose(key)
            if not self._round_counted and (lasts is not None or self._solutions[key].uncertain):
                self._round_counted = True
                self._effects[EC].dosed(self._round_value, failed=lasts is None)
            if lasts is None:
                self._owed.append(key)
                continue
            self._round_gave = True
            self._next = now + lasts + float(self.options.ec_wait or 0.0)
        if not self._queue and not self._round_gave and not self._catches_up:
            # None of them was given: the ratio is right, and all of them are tried again
            self._owed = []

    # What it tells

    def _see_whether_its_there(self, side: Side) -> None:
        which, name = f"{MISSING}_{side.which}", NAMES[side.which]
        if side.wrong:
            self._wrong[which] = f"{name} Setpoint: {side.wrong}"
        if side.reading is not None:
            self._is_over(which)
            return
        self._wrong[which] = f"There's no measurement of the {name} that's new enough"
        self._tell(which, MISSING, self._wrong[which], side)

    def _tell(self, about: str, which: str, message: str, side: Side) -> None:
        """Run a list of Actions, once while it's so and again after a time."""
        told = self._told()
        if about in told:
            ago, again = dosing.since(told[about], self.clock_right), float(self.options.tell_again or 0.0)
            if not again or (ago is not None and ago < again):
                return
        values: dict[str, Any] = {"message": message}
        if side.reading is not None:
            stored = self._context.stored_in(side.measurement)
            values |= {"value": side.reading.value, "unit": self.units.unit(stored).symbol if stored else ""}
        if self.run_actions(which, **values):
            self.run_state[TOLD] = told | {about: dosing.moment(self.clock_right)}

    def _told(self) -> dict[str, Any]:
        told = self.run_state.get(TOLD)
        return dict(told) if isinstance(told, Mapping) else {}

    def _is_over(self, about: str) -> None:
        told = self._told()
        if told.pop(about, None) is not None:
            self.run_state[TOLD] = told

    def _in_words(self, side: Side) -> str:
        """Its value: "1210 µS/cm", and for a pH only "6.3", since that's what it's called already."""
        return self._number(side, side.reading.value) if side.reading is not None else ""

    def _number(self, side: Side, value: float) -> str:
        return self.with_unit(side.measurement, value).removesuffix(f" {NAMES[PH]}")

    def _say(self, now: float, sides: Mapping[str, Side | None]) -> None:
        said = []
        details: dict[str, Any] = {"mode": "auto"}
        for which, side in sides.items():
            if side is None:
                continue
            text = f"{NAMES[which]} {self._in_words(side)}" if side.reading is not None else f"No {NAMES[which]} yet"
            if side.reading is not None:
                details[which] = side.reading.value
            if side.low is not None and side.high is not None:
                low, high = self._number(side, side.low), self._number(side, side.high)
                # The unit once, where both have the same one
                number, _, unit = low.partition(" ")
                text += f" (in range from {number if high.endswith(f' {unit}') else low} to {high})"
            said.append(text)
        if self._queue:
            said.append(f"Gives {self._solutions[self._queue[0]].name} next")
            self.run_again(max(self._next - now, LOOKS_EVERY))
        elif (left := self._left(now)) > 0.5:
            said.append(f"Looks again at {datetime.now() + timedelta(seconds=left):%H:%M:%S}")
            self.run_again(left)
        elif self._last and self._solutions[self._last].busy:
            said.append(f"{SOLUTIONS[self._last][1]} is being given")
            self.run_again(LOOKS_EVERY)
        else:
            said.append("Waits for a new measurement")
        if self._last and self._last_at is not None:
            solution = self._solutions[self._last]
            said.append(f"Last dose: {solution.in_words(solution.dose)} of {solution.name} at {self._last_at:%H:%M:%S}")
        said += [total for solution in self._solutions.values() if (total := solution.total())]
        self.show(". ".join(said), **details)
        stopped = [its.stopped for its in self._effects.values() if its.stopped]
        self.problem(". ".join([*stopped, *self._wrong.values()]))

    # Its commands

    def dose_again(self) -> str:
        stopped = [its for its in self._effects.values() if its.stopped]
        if not stopped:
            return "Nothing was stopped"
        for effect, its in self._effects.items():
            if its.stopped:
                its.forget()
                self._is_over(f"{STOPPED}_{effect}")
        self.run_again(0)
        return "It gives doses again"

    def pause(self) -> str:
        self.run_state[PAUSED] = True
        self.run_again(0)
        return "Paused"

    def resume(self) -> str:
        if not self.run_state.get(PAUSED):
            return "It wasn't paused"
        self.run_state.pop(PAUSED, None)
        # As if it had given something itself: what was given by hand has to mix and to be measured first
        self.state[dosing.LAST] = dosing.moment(self.clock_right) | {"lasts": 0.0}
        self.run_again(0)
        return "It goes on, and waits for a period first: what you gave by hand has to mix"

    def reset_totals(self, solution: str) -> str:
        for key in SOLUTIONS if solution == ALL else [solution]:
            # Also one that isn't chosen any more
            dosing.Solution(self, key, SOLUTIONS[key][0]).reset()
        self.run_again(0)
        return "Counts from 0 again"
