"""What the methods package is made of."""

import datetime
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Any

# What a point gives: a number, on or off, or None for "nothing from here"
Value = float | bool | None

# The most points a schedule can have
MOST_POINTS = 1000


class MethodError(ValueError):
    """A method that can't be used as it is, in words for whoever made it.

    ``row`` is the point it's about, counted from 1, when it's about one.
    """

    def __init__(self, message: str, row: int | None = None) -> None:
        super().__init__(message)
        self.row = row


class TooMuchToDraw(ValueError):
    """A stretch of time with more points in it than a drawing is asked for point by point."""


class Cycle(StrEnum):
    """What a schedule repeats over."""

    ONCE = "once"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"
    # Any length, counted in real time from a start
    EVERY = "every"


class Then(StrEnum):
    """How a point's value goes on to the next point."""

    STAY = "stay"
    LINE = "line"


class End(StrEnum):
    """What a schedule that runs once gives after its last point."""

    FINISHED = "finished"
    LAST = "last"
    VALUE = "value"


# A point's day in a month cycle that means the month's last day
LAST_DAY = 0


@dataclass(frozen=True, slots=True)
class Point:
    """A value, and where in the cycle it stands. Which of the places count depends on the cycle."""

    value: Value
    then: Then = Then.STAY
    # Day, week, month and year
    time: datetime.time = datetime.time(0)
    # Week: 0 is Monday
    weekday: int = 0
    # Month and year. In a month cycle LAST_DAY is the month's last day
    day: int = 1
    # Year
    month: int = 1
    # Once: a date and time by the wall clock, without a zone
    at: datetime.datetime | None = None
    # Every: seconds after the cycle begins
    after: float = 0.0


@dataclass(frozen=True, slots=True)
class Sine:
    """Mycodo 8's sine wave: amplitude * sin(frequency * (angle - shift_angle)) + shift_y, angle 0 to 360."""

    amplitude: float
    frequency: float
    shift_angle: float
    shift_y: float


@dataclass(frozen=True, slots=True)
class Bezier:
    """Mycodo 8's cubic Bezier curve. The cycle goes from x3 to x0."""

    shift_angle: float
    x0: float
    y0: float
    x1: float
    y1: float
    x2: float
    y2: float
    x3: float
    y3: float


@dataclass(frozen=True, slots=True)
class Schedule:
    """Points that repeat by the clock, or a shape in their place.

    What's worked out for one is kept under it, so it's looked up at every value. Its hash goes over
    every point, and is worked out once. For that the points are a tuple: a list given for them is
    made one.

    Two that differ only in True, 1 and 1.0 are equal, since Python says so of those values. Their
    moments are the same, so those are kept under either. Whether one is sound isn't the same (on and
    off can't be 1), so that's kept on the schedule itself.
    """

    cycle: Cycle
    points: tuple[Point, ...] = ()
    shape: Sine | Bezier | None = None
    # Its values are on and off, not numbers
    on_off: bool = False
    # Every: the cycle's length in seconds, and when the first one began. Without a start it counts from
    # the start of what reads it.
    length: float = 0.0
    start: datetime.datetime | None = None
    # Week: the day it begins on, 0 for Monday
    week_begins: int = 0
    # Once: what it gives after its last point
    end: End = End.FINISHED
    end_value: float | bool | None = None
    # The lowest and highest it can give
    lowest: float | None = None
    highest: float | None = None
    _hash: int = field(default=0, init=False, repr=False, compare=False)
    # What check() says is wrong with it: None until it's asked, "" for nothing
    _checked: str | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.points, tuple):
            object.__setattr__(self, "points", tuple(self.points))

    def __hash__(self) -> int:
        if not self._hash:
            found = hash(tuple(getattr(self, each.name) for each in fields(self) if each.compare))
            object.__setattr__(self, "_hash", found or 1)
        return self._hash


class Is(StrEnum):
    """What an answer is."""

    VALUE = "value"
    # "Nothing from here": what uses it switches its outputs off, and it's no error
    NOTHING = "nothing"
    NOT_STARTED = "not_started"
    FINISHED = "finished"
    # It can't say, with why: an error to show
    NO_VALUE = "no_value"


@dataclass(frozen=True, slots=True)
class Answer:
    """What a method gives at one moment. Every part has a default, since it's sent to a user's module too."""

    what: Is = Is.NO_VALUE
    value: float | bool | None = None
    why: str = ""
    # The value is on its way along a line or a shape: ask again to follow it
    moving: bool = False
    # When the value next changes other than along a line
    next_change: datetime.datetime | None = None
    # When it finishes, or finished
    finishes: datetime.datetime | None = None

    def plain(self) -> dict[str, Any]:
        """As plain data, for the socket to a user's module and for the web API."""
        return {
            "what": self.what.value,
            "value": self.value,
            "why": self.why,
            "moving": self.moving,
            "next_change": self.next_change.isoformat() if self.next_change else None,
            "finishes": self.finishes.isoformat() if self.finishes else None,
        }

    @classmethod
    def from_plain(cls, data: Mapping[str, Any]) -> "Answer":
        """From plain data. What's missing has its default, and what isn't known is left out."""

        def when(text: Any) -> datetime.datetime | None:
            if not isinstance(text, str):
                return None
            try:
                return datetime.datetime.fromisoformat(text)
            except ValueError:
                return None

        what = data.get("what")
        value = data.get("value")
        if not isinstance(value, bool):
            value = float(value) if isinstance(value, int | float) else None
        return cls(
            what=Is(what) if isinstance(what, str) and what in set(Is) else Is.NO_VALUE,
            value=value,
            why=str(data.get("why") or ""),
            moving=data.get("moving") is True,
            next_change=when(data.get("next_change")),
            finishes=when(data.get("finishes")),
        )
