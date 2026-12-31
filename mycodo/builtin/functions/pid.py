"""Holds a measurement at a setpoint with an output that heats, cools, humidifies or doses, as much as it takes.

How much is worked out in mycodo/control/pid.py, and what an output is asked for in mycodo/control/portions.py.
"""

import time
from collections.abc import Mapping
from typing import Any

from mycodo.control import pid, regulating
from mycodo.control.driving import AMOUNT, ON_OFF, PWM
from mycodo.control.regulating import ACTIONS, COMMANDS, LOWER, MEASUREMENTS, RAISE, Regulating
from mycodo.module import FunctionModule, ModuleError, Reading, uptime

TUNING = "How strongly it acts"
BEFORE, AFTER = regulating.options(
    [ON_OFF, PWM, AMOUNT],
    raised_by="A heater, a humidifier, a pump that adds fertilizer or acid. One that's on or off is on for a part of "
    "each period, one with a duty cycle is set to it, and one that gives an amount gives a part of the most per run.",
    lowered_by="A fan, a cooler, a dehumidifier, a pump that adds a base.",
)
GAIN: Any = {"type": "measurement_value", "of": "measurement", "per": True, "live": True, "min": 0, "section": TUNING}
PARTS: list[Any] = [
    {
        "channel": channel,
        "kind": f"pid_{part}_value",
        "unit": "percent",
        "name": part.upper(),
        "enabled": False,
        "help": f"{what} Below 0 it's for lowering. To see what each gain does while you try them.",
    }
    for channel, part, what in (
        (3, "p", "The part of the output that comes from Kp: how far away it is."),
        (4, "i", "The part that comes from Ki: how long it was away."),
        (5, "d", "The part that comes from Kd: how fast it changes."),
    )
]

MODULE: FunctionModule = {
    "kind": "function",
    "id": "pid",
    "name": "PID",
    "manufacturer": "Mycodo",
    "description": "Holds a measurement at a setpoint: a tent at 24 °C, a tank at pH 5.8. The closer it gets the less "
    "it asks of the output, so it settles there instead of going back and forth.",
    "guide": [
        "Every period it looks at how far the measurement is from the setpoint, and works out how much to ask of the "
        "output, from 0 to 100 %. A heater that's on or off is then on for that part of the period, a dimmable one is "
        "set to that duty cycle, and a pump gives that part of the most per run.",
        "Three gains say how strongly it acts. Kp: how much for each degree it's away from the setpoint. Ki: how much "
        "more for every minute it stays away, which makes up for the heat that's always lost. Kd: how much less when "
        "it's already coming closer fast. A PID that's right for one place isn't for another, so try it.",
        "The first gains are for a temperature in a small room or tent. Watch it for some hours. If it goes above and "
        "below the setpoint again and again, halve Ki, then Kp. If it stays below the setpoint, or takes very long, "
        "raise them a little. Kd can stay 0 at first. For something else, such as humidity, pH or EC, begin with a "
        "Kp that gives about a quarter of the output for the largest distance you'd accept, and a Ki of a "
        "twentieth of that.",
        "To set it up: choose the measurement, the setpoint and the output, save, and activate it. The setpoint can be "
        "a number, or follow a schedule or a program that you make under Methods, or another measurement. With "
        "\"Goes by the run\" it's at the same step and day as a Run a Program Function. Pausing this doesn't stop a "
        "program that it follows by itself: its time goes on.",
        "If the output is on or off, a relay or a compressor, set its shortest time on and off on the output's page. "
        "This takes them into account and makes up for it in later periods. With an output for each direction, use a "
        "band: it does nothing within that distance of the setpoint, so heating and cooling don't take turns.",
    ],
    "period": 30,
    "period_help": "How often it works out how much to give. 30 seconds is right for the air in a tent, and some "
    "minutes for a tank after a dose, which has to mix first. A relay is switched on once in each period at most, "
    "so a longer one is kinder to it.",
    "clock": "setpoint_wait_for_clock",
    "actions": ACTIONS,
    "measurements": [
        *MEASUREMENTS,
        *PARTS,
    ],
    "options": [
        *BEFORE,
        GAIN
        | {
            "id": "kp",
            "label": "Kp",
            "unit": "% per {unit}",
            "default": 10,
            "help": "How much to give for each unit that it's away from the setpoint. With 10 % per °C and 3 °C too "
            "cold, that's 30 %. The first value is for a temperature.",
        },
        GAIN
        | {
            "id": "ki",
            "label": "Ki",
            "unit": "% per {unit}, more each minute",
            "default": 0.5,
            "help": "How much more to give for every minute that it's a unit away. With 0.5 and 1 °C too cold, 5 % "
            "more after 10 minutes. With an output that gives an amount, begin with 0: what was dosed doesn't go away "
            "by itself, so adding more and more goes too far.",
        },
        GAIN
        | {
            "id": "kd",
            "label": "Kd",
            "unit": "% per {unit} a minute",
            "default": 0,
            "help": "How much less to give when it's changing toward the setpoint by a unit a minute. 0 is off, which "
            "is best with a sensor whose value jumps a little.",
        },
        {
            "id": "band",
            "type": "measurement_value",
            "of": "measurement",
            "difference": True,
            "holds_within": "setpoint_method",
            "min": 0,
            "default": 0,
            "live": True,
            "label": "Band",
            "section": TUNING,
            "help": "How far from the setpoint, above and below, is close enough. Within it a PID with two outputs "
            "asks nothing of them, and one with one output goes on giving what held it there. 0 is no band.",
        },
        *AFTER,
    ],
    "commands": [
        *COMMANDS,
        {
            "id": "convert",
            "label": "Convert gains of Mycodo 8",
            "advanced": True,
            "help": "Mycodo 8's gains were for one period, in seconds of the output. This works out what they are "
            "here, from the numbers on the PID's page in Mycodo 8. If the measurement was in another unit there, have "
            "it shown in that unit here first. For an output that gives an amount, set Most per run first, which "
            "they depend on. The setpoint and the band aren't changed.",
            "fields": [
                GAIN | {"id": "p", "label": "Kp in Mycodo 8", "unit": "with {unit}", "required": True, "live": False},
                GAIN | {"id": "i", "label": "Ki in Mycodo 8", "unit": "with {unit}", "required": True, "live": False},
                GAIN | {"id": "d", "label": "Kd in Mycodo 8", "unit": "with {unit}", "required": True, "live": False},
                {
                    "id": "period",
                    "type": "duration",
                    "label": "Its period in Mycodo 8",
                    "min": 1,
                    "required": True,
                },
                {
                    "id": "use_them",
                    "type": "boolean",
                    "label": "Use them",
                    "default": False,
                    "help": "Saves them as this PID's gains. Without it, it only says what they come to.",
                },
            ],
        },
    ],
}
for _field in MODULE["commands"][-1]["fields"]:
    # A command's field has no section, and nothing to be taken up as it runs
    _field.pop("section", None)
    _field.pop("live", None)

# What's kept of the integral: under this, saved when it changed by so many points, and so often at most
INTEGRAL, POINTS, SAVED_EVERY = "integral", 1.0, 300.0


class PID(Regulating):
    idle_within = {"band": "Band"}

    def setup(self) -> None:
        super().setup()
        self._saved_at, self._saved = float("-inf"), 0.0
        self._parts: dict[int, float] = {}
        self._pid = self._as_it_was()

    def teardown(self) -> None:
        super().teardown()
        if hasattr(self, "_pid"):
            self._save(time.monotonic())

    def _settings(self) -> pid.Settings:
        o, driven = self.options, self.driven()
        raising, lowering = driven.get(RAISE), driven.get(LOWER)
        return pid.Settings(
            pid.Gains(o.kp or 0.0, o.ki or 0.0, o.kd or 0.0),
            self.period or 30.0,
            o.band or 0.0,
            raising.reach() if raising is not None else None,
            lowering.reach() if lowering is not None else None,
        )

    def work_out(self, now: float, setpoint: float, reading: Reading) -> dict[str, float]:
        raising, lowering = self.driven().get(RAISE), self.driven().get(LOWER)
        result = pid.step(
            self._settings(),
            self._pid,
            now,
            setpoint,
            _value(reading, now),
            on_time=self.on_time,
            raising_follows=raising is None or raising.follows(),
            lowering_follows=lowering is None or lowering.follows(),
        )
        self._pid = result.state
        self._parts = {3: result.p, 4: result.i, 5: result.d}
        if abs(self._pid.integral - self._saved) >= POINTS and now - self._saved_at >= SAVED_EVERY:
            self._save(now)
        return {RAISE: result.raising, LOWER: result.lowering}

    def hold_on(self, now: float, setpoint: float, reading: Reading) -> None:
        value = _value(reading, now)
        if self.hand and self.held is not None:
            given = self.held.get(RAISE, 0.0) - self.held.get(LOWER, 0.0)
            self._pid = pid.by_hand(self._settings(), self._pid, now, setpoint, value, given)
        else:
            self._pid = pid.held(self._pid, now, value)

    def begin_anew(self) -> None:
        self._pid = pid.State()

    def more_to_record(self) -> dict[int, float]:
        parts, self._parts = self._parts, {}
        return parts

    # The integral, over a restart of Mycodo or of this

    def _is_of(self) -> list[Any]:
        """What the integral and what's set by hand belong to: with another measurement or output it's another one."""
        o = self.options
        chosen = [getattr(o.measurement, "measurement", None), self.stored_in(o.measurement), o.direction]
        outputs = (getattr(o, f"{side}_output") for side in self.driven())
        return [*chosen, *(getattr(one, "channel", None) for one in outputs)]

    def _save(self, now: float) -> None:
        state = self._pid
        if state.ran_at is None:
            return
        ran = uptime.now()
        ran = uptime.Moment(ran.boot, ran.seconds - max(now - state.ran_at, 0.0))
        self.run_state[INTEGRAL] = {
            "value": round(state.integral, 3),
            "side": state.side,
            "ran": ran.plain(),
            "of": self._is_of(),
        }
        self._saved, self._saved_at = state.integral, now

    def _as_it_was(self) -> pid.State:
        saved = self.run_state.get(INTEGRAL)
        if not isinstance(saved, Mapping) or saved.get("of") != self._is_of():
            return pid.State()
        ago = uptime.since(saved.get("ran"))
        if ago is None or ago > max(pid.KEPT_FOR, 2 * (self.period or 0)):
            return pid.State()
        self._saved = float(saved["value"])
        # The time since then doesn't count: it goes on as if it had run just now
        return pid.State(integral=self._saved, side=int(saved["side"]), ran_at=None)

    def convert(self, p: float, i: float, d: float, period: float, use_them: bool) -> str:
        # What 100 % was in Mycodo 8: the whole period, or the most of an amount
        sides = {side: one.most_per_run for side, one in self.driven().items()}
        most = sides.get(RAISE, sides.get(LOWER))
        try:
            gains = pid.from_mycodo_8(pid.Gains(p, i, d), period, most)
        except ValueError as error:
            raise ModuleError(str(error)) from None
        named = {"kp": gains.p, "ki": gains.i, "kd": gains.d}
        said = ", ".join(
            f"{name.capitalize()} {self.with_unit(self.options.measurement, value, per=True).split()[0]}"
            for name, value in named.items()
        )
        if len({period if one is None else one for one in sides.values()}) > 1:
            said += ", right for the output that raises it: the one that lowers it would need others"
        if not use_them:
            return f"{said}. Not saved"
        self.save_options(**named)
        self.run_again(0)
        return f"{said}. Saved, and used from now"


def _value(reading: Reading, now: float) -> pid.Value:
    return pid.Value(reading.value, now - reading.age, reading.time)
