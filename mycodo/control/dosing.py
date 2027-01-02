"""Giving doses of a solution: how much was given of it, and whether its doses do anything.

Not part of the module API: a module of one's own uses the API as this does.
"""

import time
from collections.abc import Mapping
from datetime import date
from typing import Any

from mycodo.control.driving import AMOUNT, ON_OFF
from mycodo.module import Function, ModuleError, uptime

TYPES = [ON_OFF, AMOUNT]
DAY = 86400.0
# What's saved under the Function's state: when the last dose of any of its solutions was, and for how long it lasts
LAST = "last_dose"
# 6.4 less 0.1 twice isn't quite 6.2 for a computer
AS_GOOD_AS = 1e-9


def options(key: str, output: str, help_: str, section: str, show_if: dict[str, Any]) -> list[Any]:
    """The options of one solution: its output, how much a dose is, and how much of it a day.

    :param key: what the options' IDs begin with
    :param output: what the option with the output is called
    """
    seconds = {"type": "number", "unit": "s", "min": 0, "live": True, "section": section}
    seconds["show_if"] = {"option": f"{key}_output", "types": [ON_OFF]}
    volume = seconds | {"unit": "mL", "show_if": {"option": f"{key}_output", "types": [AMOUNT]}}
    amount = {"label": "Amount", "default": 2}
    most = {
        "label": "Most per Day",
        "advanced": True,
        "help": "Not more than this within 24 hours, which begin with the first dose and then anew. Empty: no limit.",
    }
    return [
        {
            "id": f"{key}_output",
            "type": "channel",
            "types": TYPES,
            "controls": True,
            "label": output,
            "section": section,
            "show_if": show_if,
            "help": help_,
        },
        seconds | amount | {"id": f"{key}_seconds", "help": "How long the pump is on for one dose."},
        volume | amount | {"id": f"{key}_volume", "help": "How much one dose is."},
        seconds | most | {"id": f"{key}_most_seconds"},
        volume | most | {"id": f"{key}_most_volume"},
    ]


def moment(clock_right: bool) -> dict[str, Any]:
    """Now, to save it: by how long the computer is on, and for after it was started anew by its clock, if that's
    right."""
    return {"up": uptime.now().plain(), "at": time.time() if clock_right else None}


def since(saved: Any, clock_right: bool) -> float | None:
    """The seconds since a moment that was saved, or None when it isn't known."""
    if not isinstance(saved, Mapping):
        return None
    ago = uptime.since(saved.get("up"))
    if ago is None and clock_right and isinstance(saved.get("at"), int | float):
        ago = max(time.time() - saved["at"], 0.0)
    return ago


class Solution:
    """One solution with its output: gives doses, and counts them over a restart."""

    def __init__(self, function: Function, key: str, name: str) -> None:
        """
        :param name: what it's called in a sentence: "acid"
        """
        self._function, self._key, self.name = function, key, name
        # Why its last dose wasn't given, and whether it may have been all the same
        self.problem = ""
        self.uncertain = False

    def _option(self, name: str) -> Any:
        return getattr(self._function.options, f"{self._key}_{name}", None)

    @property
    def channel(self) -> Any:
        return self._option("output")

    @property
    def is_volume(self) -> bool:
        return self._function.outputs.about(self.channel).type == AMOUNT

    @property
    def dose(self) -> float:
        """In mL or seconds."""
        return float(self._option("volume" if self.is_volume else "seconds") or 0.0)

    def look(self) -> None:
        """Raises ModuleError for what's wrong with its settings."""
        about = self._function.outputs.about(self.channel)
        if about.level:
            raise ModuleError(
                f"The output for {self.name} is set to a level and stays at it, such as the position of a valve. "
                "Choose one that's on or off, or that gives an amount"
            )
        if self.dose <= 0:
            raise ModuleError(f"Set how much one dose of {self.name} is")

    @property
    def busy(self) -> bool:
        """Whether its pump is still at it, as far as its Output can say that."""
        outputs = self._function.outputs
        return outputs.about(self.channel).reports and outputs.state(self.channel) not in ("off", None)

    def give(self) -> float | None:
        """Give one dose. Returns for how many seconds its output was asked to be on (0 for a volume), or None when it
        wasn't given: why is in ``problem`` then."""
        outputs, volume, dose = self._function.outputs, self.is_volume, self.dose
        self.uncertain = False
        shortest = 0.0 if volume else outputs.about(self.channel).min_on
        if shortest > dose:
            self.problem = f"{self._capital} wasn't given: its output is on for {shortest:g} s at least"
            return None
        lasts = 0.0 if volume else dose
        # Before it's given: one that Mycodo is stopped in counts as given, and a new measurement is waited for. So does
        # one that failed: it may have been given all the same
        self._function.state[LAST] = moment(self._function.clock_right) | {"lasts": lasts}
        answer = outputs.set(self.channel, amount=dose) if volume else outputs.set(self.channel, "on", duration=lasts)
        # An amount that waits is given in a moment, when this run has worked after one that failed
        if not answer.done and not (volume and answer.state == "waiting"):
            if not volume:
                # Not later either, when it's measured again and may not be needed any more
                outputs.release(self.channel)
            if answer.state == "failed":
                # Only its answer may be lost. So it counts for what's to end this, and not as given
                self.uncertain = True
                self._count(dose, given=False)
            self.problem = f"{self._capital} wasn't given" + (f": {answer.why}" if answer.why else "")
            return None
        self.problem = ""
        self._count(dose)
        return lasts

    @property
    def _capital(self) -> str:
        return self.name[:1].upper() + self.name[1:]

    def in_words(self, amount: float) -> str:
        return f"{round(amount, 2):g} {'mL' if self.is_volume else 's'}"

    # What was given

    @property
    def _saved(self) -> dict[str, Any]:
        saved = self._function.state.get(self._key)
        return dict(saved) if isinstance(saved, Mapping) else {}

    @property
    def _unit(self) -> str:
        return "volume" if self.is_volume else "seconds"

    def _count(self, dose: float, given: bool = True) -> None:
        """
        :param given: False for one that may have been: for the most per day, and not for the total
        """
        saved, unit = self._saved, self._unit
        if given:
            total, doses = saved.get(unit) or (0.0, 0)
            saved[unit] = [round(total + dose, 6), doses + 1]
            saved.setdefault("since", date.today().isoformat())
        saved["day"] = {**self._day(saved), unit: round(self._today(saved) + dose, 6)}
        self._function.state[self._key] = saved

    def _day(self, saved: Mapping[str, Any]) -> dict[str, Any]:
        """The 24 hours that count for the most per day: from the first dose in them."""
        day = saved.get("day")
        if isinstance(day, Mapping):
            ago = since(day.get("began"), self._function.clock_right)
            if ago is not None and ago < DAY:
                return dict(day)
            if ago is None:
                # How long ago isn't known: they begin anew, with what was given in them
                return {**day, "began": moment(self._function.clock_right)}
        return {"began": moment(self._function.clock_right)}

    def _today(self, saved: Mapping[str, Any]) -> float:
        return float(self._day(saved).get(self._unit) or 0.0)

    def is_enough(self) -> bool:
        """Whether another dose would be more than the most per day."""
        most = self._option(f"most_{self._unit}")
        if most is None:
            return False
        saved = self._saved
        day = self._day(saved)
        if day.get(self._unit) and day != saved.get("day"):
            # They began anew with what was given: kept, or they'd do so each time
            self._function.state[self._key] = saved | {"day": day}
        return float(day.get(self._unit) or 0.0) + self.dose > float(most) + AS_GOOD_AS

    def total(self) -> str:
        """What was given in all: "46 mL of acid in 23 doses since 3 December"."""
        saved = self._saved
        total, doses = saved.get(self._unit) or (0.0, 0)
        if not doses:
            return ""
        began = date.fromisoformat(saved["since"])
        year = f" {began.year}" if began.year != date.today().year else ""
        return (
            f"{self.in_words(total)} of {self.name} in {doses} dose{'s' if doses != 1 else ''} since "
            f"{began.day} {began:%B}{year}"
        )

    def reset(self) -> None:
        """Count from 0 again. What was given today still counts for the most per day."""
        saved = self._saved
        self._function.state[self._key] = {"day": saved["day"]} if "day" in saved else {}


class Effect:
    """Whether the doses of one kind change the measurement they're for."""

    def __init__(self, function: Function, key: str, upwards: bool) -> None:
        self._function, self._key, self._upwards = function, f"{key}_effect", upwards

    @property
    def _saved(self) -> dict[str, Any]:
        saved = self._function.state.get(self._key)
        return dict(saved) if isinstance(saved, Mapping) else {}

    def _save(self, **values: Any) -> None:
        if values != self._saved:
            self._function.state[self._key] = values

    @property
    def stopped(self) -> str:
        """Why no more is given, or nothing."""
        return str(self._saved.get("stopped") or "")

    @property
    def doses(self) -> int:
        """How many were given since one did something."""
        return int(self._saved.get("doses") or 0)

    @property
    def failed(self) -> int:
        """How many of those failed, and may have been given all the same."""
        return int(self._saved.get("failed") or 0)

    def is_missing(self, value: float, least: float, most: int) -> bool:
        """Whether that many doses have changed nothing.

        :param value: what's measured after the last of them
        :param least: how much they're to change it together
        :param most: after how many that's so. 0: never
        """
        saved = self._saved
        if not most or not self.doses:
            return False
        changed = value - float(saved["from"])
        if (changed if self._upwards else -changed) >= least - AS_GOOD_AS:
            self.forget()
            return False
        return self.doses >= most

    def dosed(self, value: float, failed: bool = False) -> None:
        """One was given, or may have been, with this measured before it."""
        before = self._saved.get("from", value)
        self._save(**{"from": before, "doses": self.doses + 1, "failed": self.failed + failed})

    def stop(self, why: str) -> None:
        """Nothing more is given, also after a restart, until it's forgotten."""
        self._save(stopped=why)

    def not_needed(self) -> None:
        """The measurement is where none of them is needed: they're counted anew. One that's stopped stays so."""
        if not self.stopped:
            self.forget()

    def forget(self) -> None:
        self._save()
