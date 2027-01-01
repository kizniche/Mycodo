"""``self.program()``: the program that's picked in an option, and the place it's at, to read and to change.

Mycodo keeps the place. A module asks where the program stands, and changes that as a user asks for it::

    def next_step(self):
        answer = self.program(self.options.program).next_step()
        return f"Step {answer.stands.number}: {answer.stands.name}"

What can't be done raises ModuleError with the reason, for the user to read.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from mycodo.methods import Answer, Passed

# The Function that comes with Mycodo and runs a program that others read by, and its options for the program
# and for the time of day a new day begins at
RUN_MODULE, PROGRAM, DAY_BEGINS, WAIT_FOR_CLOCK = "run_program", "program", "day_begins", "wait_for_clock"
# The option with the programs that are in step with its own
IN_STEP = "in_step"


def programs_of(options: Mapping[str, Any]) -> list[str]:
    """The IDs of the programs that a Run a Program Function has in its options: its own, then those in step."""
    beside = [one.get(PROGRAM) for one in options.get(IN_STEP) or () if isinstance(one, Mapping)]
    listed = [options.get(PROGRAM), *beside]
    return list(dict.fromkeys(str(one["method"]) for one in listed if isinstance(one, Mapping) and one.get("method")))


# The option of how many of its runs are kept in the log
KEEP_RUNS = "keep_runs"
# Seconds a measurement that a step waits for counts, until a user sets something else
COUNTS_FOR = 120.0
# Seconds Mycodo can have been off for such a program to go on by itself, as long
GOES_ON_WITHIN = 3600.0


@dataclass(frozen=True)
class Missed:
    """Something that was to do in a step that's over, and wasn't done."""

    task: str
    text: str
    # The step's number, from 1, and its name
    number: int
    name: str = ""
    # The round, from 1: in a program that repeats, the same can be to do again by now
    round: int = 1
    # Seconds after which it's told of again until it's done. 0: once is enough
    again: float = 0.0

    def plain(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "text": self.text,
            "number": self.number,
            "name": self.name,
            "round": self.round,
            "again": self.again,
        }

    @classmethod
    def listed(cls, found: Any) -> "tuple[Missed, ...]":
        return tuple(
            cls(
                one["task"],
                str(one.get("text") or ""),
                int(one.get("number") or 0),
                str(one.get("name") or ""),
                int(one.get("round") or 1),
                float(one.get("again") or 0.0),
            )
            for one in (found if isinstance(found, list | tuple) else ())
            if isinstance(one, Mapping) and isinstance(one.get("task"), str)
        )


@dataclass(frozen=True)
class Look:
    """Where a program stands, and what happened to it since that was asked last."""

    answer: Answer
    # The steps it passed by itself, the oldest first: each is given once. At most as many as the program has
    # steps, the last ones, however long Mycodo was off.
    passed: tuple[Passed, ...] = ()
    # The step it was in when it was over, once it is: one that runs for so long or until a date is over in the
    # middle of a step, which isn't among those it passed then
    over_in: Passed | None = None
    # When another program was picked and goes on at the place of the one before: the step it was in, by its ID,
    # and the step of the other program that goes on as that one
    carried: Mapping[str, str] = field(default_factory=dict)
    # For a step that waits for a measurement that was given: the value it waits for, in the unit of that measurement.
    # Not for one that waits until something is on or off: ``answer.stands.to`` says which.
    goal: float | None = None
    # And whether there was a value of it that's new enough
    measured: bool = False
    # What was to do in the steps before and wasn't done, the oldest first. What's to do in the step it's in is in
    # ``answer.stands.to_do``.
    missed: tuple[Missed, ...] = ()


class Run:
    """A program at its place."""

    def __init__(self, ask: Callable[[str, Mapping[str, Any]], Mapping[str, Any]]) -> None:
        """
        :param ask: asks Mycodo for something of the program, or to do something with it: gives plain data
        """
        self._ask = ask
        # What came of the last change beside where it stands now: what of a move was left over. Or nothing.
        self.said = ""

    @property
    def answer(self) -> Answer:
        """What the program gives now, and where it stands: as ``self.method()``."""
        return self._answer("answer")

    def look(
        self, measurement: Any = None, max_age: float = COUNTS_FOR, others: Mapping[str, Any] | None = None
    ) -> Look:
        """Where it stands, with the steps it passed since this was asked last, both of the same moment. While
        it can't be said where it stands (``answer.stands`` is None), the steps are kept for the next time.

        For a program with steps that wait for the measurement, give the option of type ``measurement`` with it:
        its newest value is what they go by. Ask so at each new value (``on_change``) and once a period. Such a
        step stands between two of those.

        :param max_age: seconds a value of it can be old. An older one is none, and nothing counts then
        :param others: the measurements for the program's other values, by the ID of each value
        """
        named = getattr(measurement, "measurement", measurement)
        given: dict[str, Any] = {"measurement": str(named)} if named else {}
        beside = {str(value): str(getattr(one, "measurement", one)) for value, one in (others or {}).items() if one}
        given |= {"others": beside} if beside else {}
        found = self._ask("look", given | ({"max_age": float(max_age)} if given else {}))
        passed = (Passed.from_plain(one) for one in found.get("passed") or ())
        return Look(
            Answer.from_plain(found.get("answer") or {}),
            tuple(one for one in passed if one is not None),
            Passed.from_plain(found.get("over_in") or {}),
            dict(found.get("carried") or {}),
            found.get("goal"),
            found.get("measured") is True,
            Missed.listed(found.get("missed")),
        )

    def done(self, task: str, round: int | None = None) -> Answer:
        """Something that's to do in the step it's in is done, or something that was missed, by its ID. A step that
        waited for it goes on.

        :param round: the round it was to do in, from 1. Without it the one that's due now, and if none is, the one that
            was missed
        """
        return self._answer("done", task=task, round=round)

    def freeze(self) -> Answer:
        """Let its time stand, until ``resume()``."""
        return self._answer("freeze")

    def stop(self) -> Answer:
        """Let it stand where it is, and give nothing, until ``resume()``: what goes by it is off."""
        return self._answer("stop")

    def resume(self) -> Answer:
        """Let its time go on, after ``freeze()`` and ``stop()``, and when it stands since Mycodo was off
        (``stands.cut``)."""
        return self._answer("resume")

    def leave(self) -> Answer:
        """Let it stand as with ``stop()``, since another program is about to begin. The log of its runs says nothing
        of that: the run is over there once the other one begins."""
        return self._answer("leave")

    def stay(self, goes_on: bool) -> Answer:
        """After ``leave()``: no other program begins after all.

        :param goes_on: its time goes on, as it stood only since ``leave()``
        """
        return self._answer("stay", goes_on=goes_on)

    def set_value(
        self,
        value: str,
        to: float | bool | None,
        seconds: float | None = None,
        step: int | None = None,
        round: int | None = None,
    ) -> Answer:
        """Have one of its values be something else in the step it's in, this time only: the program stays as it is.

        :param value: its ID or name, and nothing for the program's own
        :param to: in the unit its kind is stored in. None: it gives nothing, so what goes by it is off
        :param seconds: for how long. Without them until the step is over
        :param step: only when it's in this step, as in ``next_step()``
        :param round: and only in this round
        """
        return self._answer("set_value", value=value, to=to, seconds=seconds, step=step, round=round)

    def as_it_says(self, value: str, step: int | None = None, round: int | None = None) -> Answer:
        """Have a value that was set with ``set_value()`` be what the program says again."""
        return self._answer("set_value", value=value, back=True, step=step, round=round)

    def more_time(self, seconds: float) -> Answer:
        """Give the step it's in so much more time, this time only, or less with a minus."""
        return self._answer("more_time", seconds=seconds)

    def next_step(self, step: int | None = None, round: int | None = None) -> Answer:
        """Go to the beginning of the next step now. After the last one it's finished, or goes round.

        :param step: only when it's in this step, by its number from 1, for one that was asked about a moment ago.
            In another it's refused
        :param round: and only in this round, from 1
        """
        return self._answer("next_step", step=step, round=round)

    def previous_step(self, step: int | None = None, round: int | None = None) -> Answer:
        """Go to the beginning of the step before. In the first step, to the beginning of that.

        :param step: only when it's in this step, as in ``next_step()``
        :param round: and only in this round
        """
        return self._answer("previous_step", step=step, round=round)

    def at_day(self, day: int) -> Answer:
        """Go to a day of the program, counted from 1, at the time of day it is now."""
        return self._answer("at_day", day=day)

    def moved(self, seconds: float = 0.0, days: int = 0) -> Answer:
        """Go so much further, by a time or by whole days, or back with less than 0. ``said`` is what of that
        was left over, when it stopped somewhere before."""
        return self._answer("moved", seconds=seconds, days=days)

    def start_over(self, on: date | None = None) -> Answer:
        """Begin again from its start: now, or on a date."""
        return self._answer("start_over", on=on.isoformat() if on is not None else "")

    def _answer(self, do: str, **given: Any) -> Answer:
        found = self._ask(do, {name: value for name, value in given.items() if value is not None})
        self.said = str(found.get("said") or "")
        return Answer.from_plain(found.get("answer") or {})
