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
# The most methods that can be laid over one, and how many deep they can be laid over each other
MOST_LAID = 20
MOST_DEEP = 10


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


class How(StrEnum):
    """How a method that's laid over another changes it."""

    # Its value is a percentage of the other's
    TIMES = "times"
    # Its value is a difference that's added
    PLUS = "plus"


class After(StrEnum):
    """What becomes of a method when one that's laid over it has finished."""

    # The last value of the one laid over goes on
    LAST = "last"
    # The whole is finished, as Mycodo 8's cascade was
    FINISHED = "finished"


@dataclass(frozen=True, slots=True)
class Laid:
    """One method laid over another: it scales or shifts it."""

    how: How
    # The ID of the method that's laid over
    method: str
    finished: After = After.LAST
    # The entry's own ID, which the rows that say who uses what are filed under
    id: str = ""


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
    # What every method has. Its ID and name, for one that's named by another and for the words of an answer.
    id: str = ""
    name: str = ""
    # What its values are: a kind of measurement by its name, or "" for a plain number. Of a kind they
    # can be differences ("2 above"), which is what shifts another.
    kind: str = ""
    difference: bool = False
    # The methods laid over it
    laid: tuple[Laid, ...] = ()
    _hash: int = field(default=0, init=False, repr=False, compare=False)
    # What check() says is wrong with it: None until it's asked, "" for nothing
    _checked: str | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.points, tuple):
            object.__setattr__(self, "points", tuple(self.points))
        if not isinstance(self.laid, tuple):
            object.__setattr__(self, "laid", tuple(self.laid))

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
class Part:
    """What one method that's laid over another gave to an answer."""

    how: How
    # The ID and the name of the method laid over
    method: str = ""
    name: str = ""
    # A value, or nothing, which is left out
    what: Is = Is.VALUE
    value: float | None = None

    def plain(self) -> dict[str, Any]:
        return {
            "how": self.how.value,
            "method": self.method,
            "name": self.name,
            "what": self.what.value,
            "value": self.value,
        }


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
    # "lowest" or "highest" when the value was kept at the method's lowest or highest, for the page to say
    limit: str = ""
    # With methods laid over it: what the method gave by itself, and what each of them gave
    own: float | None = None
    parts: tuple[Part, ...] = ()

    def plain(self) -> dict[str, Any]:
        """As plain data, for the socket to a user's module and for the web API."""
        return {
            "what": self.what.value,
            "value": self.value,
            "why": self.why,
            "moving": self.moving,
            "next_change": self.next_change.isoformat() if self.next_change else None,
            "finishes": self.finishes.isoformat() if self.finishes else None,
            "limit": self.limit,
            "own": self.own,
            "parts": [part.plain() for part in self.parts],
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

        def number(found: Any) -> float | None:
            return float(found) if isinstance(found, int | float) and not isinstance(found, bool) else None

        def kind(found: Any) -> Is | None:
            return Is(found) if isinstance(found, str) and found in set(Is) else None

        parts = []
        listed = data.get("parts")
        for each in listed if isinstance(listed, list) else []:
            # One that says something this version doesn't know is left out
            how = each.get("how") if isinstance(each, Mapping) else None
            if isinstance(how, str) and how in set(How):
                parts.append(
                    Part(
                        How(how),
                        str(each.get("method") or ""),
                        str(each.get("name") or ""),
                        kind(each.get("what")) or Is.VALUE,
                        number(each.get("value")),
                    )
                )

        what = data.get("what")
        value = data.get("value")
        if not isinstance(value, bool):
            value = number(value)
        limit = data.get("limit")
        return cls(
            what=kind(what) or Is.NO_VALUE,
            value=value,
            why=str(data.get("why") or ""),
            moving=data.get("moving") is True,
            next_change=when(data.get("next_change")),
            finishes=when(data.get("finishes")),
            limit=limit if limit in ("lowest", "highest") else "",
            own=number(data.get("own")),
            parts=tuple(parts),
        )
