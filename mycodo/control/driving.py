"""What the built-in Functions have in common that drive outputs by a percentage: PID, bang-bang control, follow.

Not part of the module API: a module of one's own uses the API as these do.
"""

import time
from collections.abc import Mapping, Sequence
from typing import Any

from mycodo.control.pid import Reach
from mycodo.control.portions import Doses, Ledger, dose, margin, not_given, on_for, rest_of
from mycodo.module import About, Answer, Function, ModuleError, uptime

DEFAULT, PERCENT = "default", "percent"
PAUSED = "paused"
# The period of a device that has none set
PERIOD = 60.0
# How often one that waits for its first value looks for it, in seconds
LOOKS_EVERY = 5.0
# The kinds of output, as they're declared
ON_OFF, PWM, AMOUNT = "on_off", "pwm", "amount"

HOLD: Any = {
    "id": "hold",
    "label": "Hold",
    "help": "Goes on giving what it gives now, whatever is measured, until it's resumed. A restart of Mycodo ends it. "
    "A program that it follows goes on meanwhile: to stop that, use Freeze of Run a Program.",
}
PAUSE: Any = {
    "id": "pause",
    "label": "Pause",
    "help": "Gives the output back: it goes to its default state, or to another Function that controls it, and you "
    "can switch it by hand. It stays paused, also after a restart, until it's resumed.",
}
RESUME: Any = {"id": "resume", "label": "Resume", "help": "Goes on after Hold or Pause."}


def limits(prefix: str, output: str, section: str) -> list[Any]:
    """The options that say how an output is driven, each shown for the types of output it's for.

    :param prefix: what the options' IDs begin with
    :param output: the ID of the option with the output
    """

    def shown(*types: str) -> dict[str, Any]:
        return {"option": output, "types": list(types)}

    percent = {"type": "number", "unit": "%", "min": 0, "max": 100, "live": True, "section": section}
    amount = {"type": "number", "min": 0, "live": True, "section": section, "show_if": shown(AMOUNT)}
    found: list[dict[str, Any]] = [
        percent
        | {
            "id": f"{prefix}least",
            "label": "At least",
            "default": 0,
            "show_if": shown(PWM),
            "help": "The lowest duty cycle it's set to when it's on, for a fan that doesn't turn below 20 %. No more "
            "than At most.",
        },
        percent
        | {
            "id": f"{prefix}most",
            "label": "At most",
            "default": 100,
            "show_if": shown(PWM, ON_OFF),
            "help": "The highest it's set to. For one that's on or off: the part of each period that it's on at most.",
        },
        {
            "id": f"{prefix}always",
            "type": "boolean",
            "label": "Never off",
            "default": False,
            "live": True,
            "section": section,
            "show_if": shown(PWM),
            "help": "It stays at the lowest duty cycle where it would be off: a fan that keeps the air moving. It's "
            "off all the same when this is paused or has nothing to go by.",
        },
        amount
        | {
            "id": f"{prefix}amount",
            "label": "Most per run",
            "help": "What 100 % is, in the output's own unit, such as 5 ml. It gives one amount every period at most. "
            "Needed.",
        },
        amount
        | {
            "id": f"{prefix}dose",
            "label": "Smallest amount",
            "default": 0,
            "help": "Less than this is saved up until it's so much, for a pump that isn't exact with less.",
        },
    ]
    return found


class Driven:
    """One output, driven by a percentage: a duty cycle, a part of each period, or a part of the most per run."""

    def __init__(self, function: Function, prefix: str, output: str, steady: bool = False) -> None:
        """
        :param prefix: what the IDs of its options begin with (see ``limits()``)
        :param output: the ID of the option with the channel
        :param steady: one that's on or off is on for all of the period when anything is wanted of it
        """
        self._function, self._prefix, self._output, self._steady = function, prefix, output, steady
        self._ledger, self._doses = Ledger(), Doses()
        self._began = time.monotonic()
        # Whether it did what was asked of it last
        self._did = True
        # What it was asked to be set to last, when, and what became of that
        self._last: tuple[float, float, Answer] | None = None

    def _option(self, name: str, otherwise: Any) -> Any:
        value = getattr(self._function.options, f"{self._prefix}{name}", None)
        return otherwise if value is None else value

    @property
    def channel(self) -> Any:
        return getattr(self._function.options, self._output)

    @property
    def most_per_run(self) -> float | None:
        """What 100 % is of an output of amounts, in its own unit. None for another output."""
        return float(self._option("amount", 0)) if self.about().type == AMOUNT else None

    def about(self) -> About:
        return self._function.outputs.about(self.channel)

    def look(self) -> None:
        """Raises ModuleError for what's missing in its settings, and for an output it can't drive."""
        if self.about().level:
            raise ModuleError(
                "This output is set to a level and stays at it, such as the position of a valve, so it would stay "
                "open when this stops. Choose one that's on or off, has a duty cycle, or gives an amount"
            )
        if self.about().type == AMOUNT and not self._option("amount", 0):
            raise ModuleError("Set the most per run: this output gives an amount, and that's what 100 % is")

    def reach(self) -> Reach:
        kind = self.about().type
        if kind == AMOUNT:
            return Reach()
        most = float(self._option("most", 100))
        if kind == ON_OFF:
            return Reach(most=most)
        return Reach(min(float(self._option("least", 0)), most), most, bool(self._option("always", False)))

    def follows(self) -> bool:
        """Whether it does what's asked of it. Not while a user has overridden it, or it didn't last time."""
        return self._did and not self.about().override

    def rest(self) -> None:
        """Nothing is asked of it for now, and it owes nothing."""
        self._ledger, self._doses, self._did, self._last = Ledger(), Doses(), True, None

    def passed_over(self) -> None:
        """What was wanted of it wasn't asked for, since the other one isn't off yet."""
        self._ledger, self._did = not_given(self._ledger, time.monotonic(), self.about().min_on), False

    def give(self, percent: float, now: float, on_time: bool) -> Answer:
        """Ask for so much. Returns what became of it."""
        outputs, about = self._function.outputs, self.about()
        period = self._function.period or PERIOD
        lasts = period + margin(period)
        if about.type == AMOUNT:
            return self._give_amount(percent, now, on_time)
        if percent <= 0:
            self.rest()
            return outputs.off(self.channel)
        if about.type == PWM or self._steady:
            wanted = round(min(percent, 100.0), 3) if about.type == PWM else 100.0
            last, at, answer = self._last or (0.0, 0.0, Answer("waiting"))
            asked = about.asked and not about.override and answer.state != "waiting"
            if not on_time and asked and last == wanted and now - at < period:
                # Asked already, for longer than until the period's own run. One that's run at each change
                # would switch its output as often otherwise. One that failed is tried again by Mycodo.
                return answer
            if about.type == PWM:
                answer = outputs.set(self.channel, amount=wanted, duration=lasts)
            else:
                answer = outputs.set(self.channel, "on", duration=lasts)
            self._last = wanted, now, answer
        else:
            if on_time:
                self._ledger, seconds = on_for(self._ledger, percent, now, period, about.min_on, about.min_off)
            else:
                self._ledger, seconds = rest_of(self._ledger, percent, now)
            if seconds <= 0:
                self._did = True
                return outputs.off(self.channel)
            answer = outputs.set(self.channel, "on", duration=seconds)
            if not answer.done:
                self._ledger = not_given(self._ledger, now, about.min_on)
        self._did = answer.done
        return answer

    def _give_amount(self, percent: float, now: float, on_time: bool) -> Answer:
        self.look()
        if percent <= 0:
            self.rest()
            return Answer("done")
        if not on_time or self._too_soon(now):
            return Answer("done")
        most, least = float(self._option("amount", 0)), float(self._option("dose", 0))
        self._doses, amount = dose(self._doses, percent, most, least)
        if amount <= 0:
            return Answer("done")
        # Before it's given: one that Mycodo is stopped in counts as given. When this run began, not now: what
        # came before it in this one can have taken a while, and the next would be too soon then
        given = uptime.now()
        given = uptime.Moment(given.boot, given.seconds - max(time.monotonic() - now, 0.0))
        self._function.state[self._given_key] = given.plain()
        answer = self._function.outputs.set(self.channel, amount=round(amount, 6))
        self._did = answer.done
        return answer

    @property
    def _given_key(self) -> str:
        return f"{self._prefix}given"

    def _too_soon(self, now: float) -> bool:
        """Whether less than a period has passed since the last amount, also over a restart. Where that can't be
        said, since the computer was started anew, a period is waited."""
        saved = self._function.state.get(self._given_key)
        if saved is None:
            return False
        ago = uptime.since(saved)
        ago = now - self._began if ago is None else ago - max(time.monotonic() - now, 0.0)
        period = self._function.period or PERIOD
        # A run can begin a moment sooner after the last than a period
        return ago < period - min(period / 10, 1.0)


class Driving(Function):
    """A Function that drives outputs, and can be held and paused."""

    def setup(self) -> None:
        # What was asked of each output last, and what it's held at, by what the output is for
        self.gave = dict.fromkeys(self.driven(), 0.0)
        self.held: dict[str, float] | None = None
        for one in self.driven().values():
            one.look()

    def driven(self) -> Mapping[str, Driven]:
        """Its outputs, by what they're for. The same ones each time."""
        raise NotImplementedError

    @property
    def paused(self) -> bool:
        return bool(self.run_state.get(PAUSED))

    def stand_aside(self, why: str) -> None:
        """Give the outputs back."""
        for one in self.driven().values():
            one.rest()
        self.stand_down(why)

    def give(self, wanted: Sequence[tuple[Driven, float]], now: float) -> str:
        """Ask for these percentages. What isn't wanted is set off first, and while that one is still going off
        nothing is asked of the other. One that's on since something else asks for it doesn't count: how long
        that lasts isn't known. Returns what there is to say about it."""
        said, first = "", True
        for one, percent in sorted(wanted, key=lambda each: each[1] > 0):
            if percent > 0 and not first:
                one.passed_over()
                continue
            answer = one.give(percent, now, self.on_time)
            if not answer.done:
                said = said or answer.why
            if percent <= 0 and answer.going_off:
                first = False
        return said

    # Its commands

    def hold(self) -> str:
        if self.paused:
            raise ModuleError("It's paused: resume it first")
        # Kept apart from what it gives: without a measurement it goes off, and then on as it was held
        self.held = self.held or dict(self.gave)
        self.run_again(0)
        return "Held at what it gives now"

    def pause(self) -> str:
        self.held = None
        self.run_state[PAUSED] = True
        self.run_again(0)
        return "Paused"

    def resume(self) -> str:
        if not self.paused and self.held is None:
            return "It wasn't held or paused"
        self.held = None
        self.run_state.pop(PAUSED, None)
        self.run_again(0)
        return "It goes on"
