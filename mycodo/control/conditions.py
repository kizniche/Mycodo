"""Whether something is so, over time: a value above a limit, a switch that's on, and several of them together.

There are three answers: it's so, it isn't, and that isn't known, since a sensor gives nothing. What a Function does
about the last one is its own decision: keep a pump off, but send no message.

Nothing here reads a clock or a sensor: every time is given, in seconds on a clock that isn't set.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

ABOVE, BELOW, BETWEEN, OUTSIDE = "above", "below", "between", "outside"


def beyond(how: str, value: float, limits: Sequence[float], back: float = 0.0, was: bool = False) -> bool:
    """Whether a value is above or below a limit, or between or outside of two.

    :param limits: the limit, or the lower one and the higher one
    :param back: how far it has to come back before it's over: a value that wavers around the limit would begin and
        end it each time
    :param was: whether it was so before
    """
    back = back if was else 0.0
    if how == ABOVE:
        return value > limits[0] - back
    if how == BELOW:
        return value < limits[0] + back
    low, high = limits
    if how == BETWEEN:
        return low - back <= value <= high + back
    return value < low + back or value > high - back


def together(answers: Iterable[bool | None], every: bool) -> bool | None:
    """Whether all of them are so, or any. None when it depends on one that isn't known."""
    found = list(answers)
    # One of these settles it, whatever isn't known
    settles = not every
    if settles in found:
        return settles
    return None if None in found else not settles


@dataclass
class Condition:
    """One of them, which can have to be so for a time before it counts."""

    # Seconds
    for_at_least: float = 0.0
    # What it was when that was known last, and since when it has been so
    was: bool = False
    since: float | None = None
    # What counts. None: it isn't known, or it's so, and hasn't been for long enough since that's known
    answer: bool | None = None
    # Since when it isn't known
    unknown_since: float | None = None

    def look(self, so: bool | None, now: float, unknown_for: float) -> None:
        """
        :param unknown_for: seconds it can be unknown in between without beginning anew
        """
        if so is None:
            self.answer = None
            if self.unknown_since is None:
                self.unknown_since = now
            return
        if self.unknown_since is not None and now - self.unknown_since >= unknown_for:
            self.since = None
        self.unknown_since = None
        self.was = so
        if not so:
            self.since, self.answer = None, False
            return
        if self.since is None:
            self.since = now
        if now - self.since >= self.for_at_least:
            self.answer = True
        elif self.answer:
            # It has to be so for longer now than it did
            self.answer = False

    @property
    def known(self) -> bool:
        return self.unknown_since is None

    @property
    def counts_at(self) -> float | None:
        """When it will have been so for long enough, if it stays so. None when it isn't, or has been."""
        if self.since is None or self.answer or not self.known:
            return None
        return self.since + self.for_at_least
