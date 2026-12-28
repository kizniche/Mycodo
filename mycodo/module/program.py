"""``self.program()``: the program that's picked in an option, and the place it's at, to read and to change.

Mycodo keeps the place. A module asks where the program stands, and changes that as a user asks for it::

    def next_step(self):
        answer = self.program(self.options.program).next_step()
        return f"Step {answer.stands.number}: {answer.stands.name}"

What can't be done raises ModuleError with the reason, for the user to read.
"""

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any

from mycodo.methods import Answer, Passed

# The Function that comes with Mycodo and runs a program that others read by, and its options for the program
# and for the time of day a new day begins at
RUN_MODULE, PROGRAM, DAY_BEGINS, WAIT_FOR_CLOCK = "run_program", "program", "day_begins", "wait_for_clock"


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

    @property
    def passed(self) -> tuple[Passed, ...]:
        """The steps it passed by itself since this was asked last, the oldest first: each is given once. At
        most as many as the program has steps, the last ones, however long Mycodo was off."""
        found = (Passed.from_plain(one) for one in self._ask("passed", {}).get("passed", ()))
        return tuple(one for one in found if one is not None)

    def freeze(self) -> Answer:
        """Let its time stand, until ``resume()``."""
        return self._answer("freeze")

    def resume(self) -> Answer:
        return self._answer("resume")

    def next_step(self) -> Answer:
        """Go to the beginning of the next step now. After the last one it's finished, or goes round."""
        return self._answer("next_step")

    def previous_step(self) -> Answer:
        """Go to the beginning of the step before. In the first step, to the beginning of that."""
        return self._answer("previous_step")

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
        found = self._ask(do, given)
        self.said = str(found.get("said") or "")
        return Answer.from_plain(found.get("answer") or {})
