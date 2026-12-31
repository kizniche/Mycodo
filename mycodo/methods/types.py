"""What the methods package is made of."""

import dataclasses
import datetime
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Any

# What a point gives: a number, on or off, or None for "nothing from here"
Value = float | bool | None

# The most points a schedule can have
MOST_POINTS = 1000
# The most things to do that a step of a program can have
MOST_TASKS = 20
# The most values a program can have beside its own
MOST_OTHERS = 20
# The longest a cycle, a program's round or its running for so long can be, in seconds: 100 years. And the years a
# date can be in. Far past what anyone needs, and far within what a date can be counted to: a year typed as 0026
# isn't one, and what's worked out from one leaves the calendar.
LONGEST = 36525 * 86400.0
YEARS = (1900, 2200)
# The most methods that can be laid over one, and how many deep they can be laid over each other
MOST_LAID = 20
MOST_DEEP = 10


# Why something is off in a frozen step where somebody should be there
FROZEN = "It's frozen in a step where somebody should be there"


class MethodError(ValueError):
    """A method that can't be used as it is, in words for whoever made it.

    ``row`` is the point it's about, counted from 1, when it's about one.
    """

    def __init__(self, message: str, row: int | None = None) -> None:
        super().__init__(message)
        self.row = row


def check_year(when: datetime.datetime, what: str, row: int | None = None) -> None:
    """Raises MethodError for a date that's too far away to be meant."""
    first, last = YEARS
    if not first <= when.year <= last:
        raise MethodError(f"{what} is in the year {when.year}: it has to be from {first} to {last}", row)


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


@dataclass(frozen=True, slots=True, kw_only=True)
class Method:
    """What every method has, a schedule and a program alike. These are given by name."""

    # Its ID and name, for one that's named by another and for the words of an answer
    id: str = ""
    name: str = ""
    # What its values are: on and off, or numbers. Numbers are of a kind of measurement, by its name, or
    # plain ones (""). Of a kind they can be differences ("2 above"), which is what shifts another.
    on_off: bool = False
    kind: str = ""
    difference: bool = False
    # The lowest and highest it can give
    lowest: float | None = None
    highest: float | None = None
    # The methods laid over it
    laid: tuple[Laid, ...] = ()
    _hash: int = field(default=0, init=False, repr=False, compare=False)
    # What check() says is wrong with it: None until it's asked, "" for nothing
    _checked: str | None = field(default=None, init=False, repr=False, compare=False)

    def _tuples(self, *names: str) -> None:
        """Makes a tuple of what was given as a list, so the method can be hashed."""
        for name in ("laid", *names):
            if not isinstance(getattr(self, name), tuple):
                object.__setattr__(self, name, tuple(getattr(self, name)))

    def _hash_once(self) -> int:
        if not self._hash:
            found = hash(tuple(getattr(self, each.name) for each in fields(self) if each.compare))
            object.__setattr__(self, "_hash", found or 1)
        return self._hash


@dataclass(frozen=True, slots=True)
class Schedule(Method):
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
    # Every: the cycle's length in seconds, and when the first one began. Without a start it counts from
    # the start of what reads it.
    length: float = 0.0
    start: datetime.datetime | None = None
    # Week: the day it begins on, 0 for Monday
    week_begins: int = 0
    # Once: what it gives after its last point
    end: End = End.FINISHED
    end_value: float | bool | None = None

    def __post_init__(self) -> None:
        self._tuples("points")

    def __hash__(self) -> int:
        return self._hash_once()


class Counted(StrEnum):
    """How a step's length is counted."""

    # Exact time, in seconds: a mash
    TIME = "time"
    # Whole days: it's over when the day changes after its last one, and its first can be short
    DAYS = "days"


class Does(StrEnum):
    """What the value does in a step."""

    STAY = "stay"
    # In a line from its value to the next step's
    LINE = "line"
    # It follows a schedule
    FOLLOW = "follow"


class Ends(StrEnum):
    """How a step ends."""

    # When its time is over
    TIME = "time"
    # When its time is over it stands at its end, until a user says "next step"
    USER = "user"


class Counts(StrEnum):
    """When a step's time counts."""

    # From when the step begins
    ALWAYS = "always"
    # While what's measured is at the step's value: 60 minutes at 66 degrees, however long the heating takes
    NEAR = "near"


class Side(StrEnum):
    """Where what's measured has to be for a step that waits for it."""

    # Close enough to the value
    NEAR = "near"
    # At the value or further that way, however far: water that boils is at 96 degrees or more
    ABOVE = "above"
    BELOW = "below"


class Overdue(StrEnum):
    """What a program does when the longest time of a step is over."""

    # It stands and gives nothing, until somebody says that it goes on
    STOP = "stop"
    # It goes on with the next step
    NEXT = "next"


class Of(StrEnum):
    """What the moment of a task is counted from, by the step's time."""

    # So long after the step's beginning
    BEGIN = "begin"
    # So long before its end
    END = "end"


class Away(StrEnum):
    """What the time of a step does when what's measured leaves its value again."""

    WAIT = "wait"
    GO_ON = "go_on"
    OVER = "over"


class Repeat(StrEnum):
    """How often a program runs."""

    ONCE = "once"
    TIMES = "times"
    # For so long of its own time, which can end in the middle of a round
    FOR = "for"
    UNTIL = "until"
    FOREVER = "forever"


class Ended(StrEnum):
    """What ended a step of a program."""

    # Its time was over, and what it waits for was there or done before that
    TIME = "time"
    # It only waited for a value, and that was reached
    REACHED = "reached"
    # Something was done that it waited for, or that ends it: by a user, or by what a sensor said
    DONE = "done"
    SENSOR = "sensor"
    # A user said "Next step"
    NEXT = "next"
    # It had lasted the longest it can
    LONGEST = "longest"
    # The program was over in the middle of it
    PROGRAM = "program"


@dataclass(frozen=True, slots=True)
class Task:
    """Something the user does in a step: add the hops, water the plants."""

    id: str
    text: str = ""
    # Seconds after the step's beginning or before its end
    after: float = 0.0
    of: Of = Of.BEGIN
    # The step doesn't end before it's done, or ends once it's done: one of the two or neither
    waits: bool = False
    ends: bool = False
    # What ticks it off by itself once it has come: a value of the program that's measured, by its ID ("" is the
    # program's own), and what that has to be: on or off, or at or beyond a number on one side. None: only a user does.
    by: str | None = None
    to: Value = None
    side: Side = Side.ABOVE
    # Seconds before it comes that it's told of, and after which it's told of again until it's done. 0: not
    heads_up: float = 0.0
    again: float = 0.0


@dataclass(frozen=True, slots=True)
class Other:
    """A value that a program has beside its own: the hot water's temperature, whether a pump is on. Each step has one
    of it, or nothing, for all of the step."""

    # What it's found by: the same in every program that has a value of this name
    id: str
    name: str = ""
    # As a method's own: on and off, or numbers, of a kind of measurement or plain ones
    on_off: bool = False
    kind: str = ""
    lowest: float | None = None
    highest: float | None = None
    # How far from it is close enough, for the steps that wait for it and don't say
    near: float | None = None


@dataclass(frozen=True, slots=True)
class Step:
    """One step of a program."""

    # Its own ID, which a place is kept by: a step put in before it doesn't move the place
    id: str
    name: str = ""
    # How long it lasts: seconds, or whole days. 0 seconds is a jump.
    length: float = 0.0
    counted: Counted = Counted.TIME
    does: Does = Does.STAY
    # Stay and line: its value. None says "nothing from here".
    value: Value = None
    # Follow: the ID of the schedule
    schedule: str = ""
    ends: Ends = Ends.TIME
    # Near: how far from the value is still close enough, where that's another than the program's
    counts: Counts = Counts.ALWAYS
    near: float | None = None
    # Near: seconds in which it should be reached, or in a line how long it can be behind in all. 0: no matter.
    within: float = 0.0
    tasks: tuple[Task, ...] = ()
    # Near: which value has to be measured, by its ID, where that's not the program's own, and on which side of it
    by: str = ""
    side: Side = Side.NEAR
    # The program's other values in this step, by their IDs. One that isn't here says "nothing from here".
    others: tuple[tuple[str, Value], ...] = ()
    # The longest it can last in all, in seconds from its beginning, also while it waits. 0: as long as it takes.
    longest: float = 0.0
    then: Overdue = Overdue.STOP
    # Somebody should be there: what isn't measured is off while it's frozen, and it never goes on by itself after
    # Mycodo was off
    attended: bool = False


@dataclass(frozen=True, slots=True)
class Program(Method):
    """Steps that run in order once it's started."""

    steps: tuple[Step, ...] = ()
    repeat: Repeat = Repeat.ONCE
    # Times: how many rounds. For: seconds of its own time. Until: a moment, with its zone.
    times: int = 1
    lasts: float = 0.0
    until: datetime.datetime | None = None
    # What it gives when it's over
    end: End = End.FINISHED
    end_value: float | bool | None = None
    # For its steps that count by what's measured: how far from the value is close enough, in its own unit, and
    # what the time does when that's left again
    near: float | None = None
    away: Away = Away.WAIT
    # The values it has beside its own
    others: tuple[Other, ...] = ()

    def __post_init__(self) -> None:
        self._tuples("steps", "others")

    def __hash__(self) -> int:
        return self._hash_once()


def _when(text: Any) -> datetime.datetime | None:
    if not isinstance(text, str):
        return None
    try:
        found = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def _number(found: Any) -> float | None:
    return float(found) if isinstance(found, int | float) and not isinstance(found, bool) else None


def _value(found: Any) -> Value:
    return found if isinstance(found, bool) else _number(found)


def _whole(found: Any) -> int:
    return found if isinstance(found, int) and not isinstance(found, bool) and found >= 0 else 0


@dataclass(frozen=True, slots=True)
class Record:
    """The place a program is at: what's kept and saved. Every moment in it is in UTC.

    ``place()`` works out from it where the program stands at a moment, and gives it back walked
    forward. It's the same record wherever it's kept: by a Function for itself, or by a run that others
    read by.
    """

    # When the program began, and whether that was "now" or a date that's set. A moment that was made
    # by "now" is moved along when the system's clock is set; a date that's set isn't.
    began: datetime.datetime | None = None
    began_now: bool = True
    # The step it's in, by the step's ID, with its number beside it, counted from 0: where it was
    # when a changed program has no step of that ID any more. And the round, counted from 0.
    step: str = ""
    number: int = 0
    round: int = 0
    # When that step was entered, and whether the clock was right then. Kept as it is: a cycle that
    # counts from it and the day in the step go by it.
    entered: datetime.datetime | None = None
    clock_right: bool = True
    # Since when it's counting, which is another moment after a Resume, and the seconds and the days
    # counted in the step before that
    counting_since: datetime.datetime | None = None
    counted: float = 0.0
    days: int = 0
    # Since when it's frozen
    frozen_since: datetime.datetime | None = None
    # It stands at the step's end and waits for the user
    waiting: bool = False
    # When it was over
    finished: datetime.datetime | None = None
    # The step's part, read with defaults (``Soak`` in process.py), and that it stands after Mycodo was off
    more: Mapping[str, Any] = field(default_factory=dict)

    def plain(self) -> dict[str, Any]:
        """As plain data, to save and to send."""

        def text(when: datetime.datetime | None) -> str | None:
            return when.isoformat() if when else None

        return {
            "began": text(self.began),
            "began_now": self.began_now,
            "step": self.step,
            "number": self.number,
            "round": self.round,
            "entered": text(self.entered),
            "clock_right": self.clock_right,
            "counting_since": text(self.counting_since),
            "counted": self.counted,
            "days": self.days,
            "frozen_since": text(self.frozen_since),
            "waiting": self.waiting,
            "finished": text(self.finished),
            "more": dict(self.more),
        }

    @classmethod
    def from_plain(cls, data: Mapping[str, Any]) -> "Record":
        """From plain data. What's missing or isn't what it should be has its default."""
        more = data.get("more")
        return cls(
            began=_when(data.get("began")),
            began_now=data.get("began_now") is not False,
            step=str(data.get("step") or ""),
            number=_whole(data.get("number")),
            round=_whole(data.get("round")),
            entered=_when(data.get("entered")),
            clock_right=data.get("clock_right") is not False,
            counting_since=_when(data.get("counting_since")),
            counted=max(_number(data.get("counted")) or 0.0, 0.0),
            days=_whole(data.get("days")),
            frozen_since=_when(data.get("frozen_since")),
            waiting=data.get("waiting") is True,
            finished=_when(data.get("finished")),
            more=dict(more) if isinstance(more, Mapping) else {},
        )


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
class Passed:
    """A step that a place was walked through."""

    step: str
    # The step's number, counted from 0, and the round, counted from 0
    number: int
    round: int
    entered: datetime.datetime | None
    left: datetime.datetime
    name: str = ""
    # It counted by what's measured, and that was at its value
    reached: bool = False
    # What was to do in it by then and wasn't done: the ID and the text of each task
    undone: tuple[tuple[str, str], ...] = ()
    # It was over since it lasted the longest it can
    overdue: bool = False
    # What ended it, and what was done for that, where something was
    ended: Ended = Ended.TIME
    by: str = ""

    def plain(self) -> dict[str, Any]:
        entered = self.entered.isoformat() if self.entered else None
        return {
            "step": self.step,
            "number": self.number,
            "round": self.round,
            "entered": entered,
            "left": self.left.isoformat(),
            "name": self.name,
            "reached": self.reached,
            "undone": [list(one) for one in self.undone],
            "overdue": self.overdue,
            "ended": self.ended.value,
            "by": self.by,
        }

    @classmethod
    def from_plain(cls, data: Mapping[str, Any]) -> "Passed | None":
        """From plain data, or None for what isn't one."""
        left = _when(data.get("left"))
        if left is None:
            return None
        return cls(
            str(data.get("step") or ""),
            _whole(data.get("number")),
            _whole(data.get("round")),
            _when(data.get("entered")),
            left,
            str(data.get("name") or ""),
            data.get("reached") is True,
            tuple((str(one[0]), str(one[1])) for one in listed(data.get("undone")) if len(listed(one)) == 2),
            data.get("overdue") is True,
            Ended(data["ended"]) if data.get("ended") in set(Ended) else Ended.TIME,
            str(data.get("by") or ""),
        )


def listed(found: Any) -> list[Any]:
    """What's a list in plain data, or an empty one."""
    return list(found) if isinstance(found, list | tuple) else []


@dataclass(frozen=True, slots=True)
class ToDo:
    """A task of the step a program is in."""

    task: str
    text: str = ""
    # Its moment has come, and it was done. It can be done before that.
    due: bool = False
    done: bool = False
    # The step waits for it at its end
    waits: bool = False
    # When it comes, where the step's time goes by the clock now, and in how many seconds of the step's time. None: it
    # has come, or that isn't known.
    at: datetime.datetime | None = None
    left: float | None = None
    # The step is over once it's done
    ends: bool = False
    # Seconds after which it's told of again until it's done. 0: once is enough
    again: float = 0.0

    def plain(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "text": self.text,
            "due": self.due,
            "done": self.done,
            "waits": self.waits,
            "at": self.at.isoformat() if self.at else None,
            "left": self.left,
            "ends": self.ends,
            "again": self.again,
        }

    @classmethod
    def from_plain(cls, data: Mapping[str, Any]) -> "ToDo":
        return cls(
            str(data.get("task") or ""),
            str(data.get("text") or ""),
            data.get("due") is True,
            data.get("done") is True,
            data.get("waits") is True,
            _when(data.get("at")),
            _number(data.get("left")),
            data.get("ends") is True,
            _number(data.get("again")) or 0.0,
        )


@dataclass(frozen=True, slots=True)
class Soon:
    """Something to do that comes soon enough to be told of now: in the step a program is in, or in one after it."""

    task: str
    text: str
    # The step it's in: its ID, its number from 1 and its name. And the round, from 1.
    step: str
    number: int
    name: str
    round: int
    # Seconds until it comes
    left: float

    def plain(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in ("task", "text", "step", "number", "name", "round", "left")}

    @classmethod
    def from_plain(cls, data: Mapping[str, Any]) -> "Soon":
        return cls(
            str(data.get("task") or ""),
            str(data.get("text") or ""),
            str(data.get("step") or ""),
            _whole(data.get("number")),
            str(data.get("name") or ""),
            _whole(data.get("round")) or 1,
            _number(data.get("left")) or 0.0,
        )


@dataclass(frozen=True, slots=True)
class Place:
    """Where a program stands at a moment: its record walked forward, and what follows from it."""

    # The record as it is at that moment: what to write down when it differs from the one given
    record: Record
    # The steps it was walked through on the way, in order
    passed: tuple[Passed, ...] = ()
    # It runs (a value), hasn't started, is finished, or can't be said (no value), with why
    what: Is = Is.NO_VALUE
    why: str = ""
    # The step it's in, counted from 0, and the step's time: what everything in the step goes by
    index: int = 0
    step_time: float = 0.0
    # The day in the step, from 1, or 0 where the step has no days
    day: int = 0
    # When the step ends, or the program if that's sooner. None while it's frozen, waits or is over.
    ends: datetime.datetime | None = None
    # The program's own time, in seconds: the lengths of the steps it has passed, as the program has
    # them, and the time in this one. What reads by it goes by this.
    time: float = 0.0
    # Until when that time goes on by the clock: the step's end, or in a step of days the next change of
    # day, where it can jump. None while it stands.
    steady_until: datetime.datetime | None = None
    # In a step of days it's at the 24 hours a day counts at most (the last hour of a day of 25): its
    # time stands until the day changes, which is ``steady_until``
    day_is_full: bool = False
    frozen: bool = False
    waiting: bool = False
    # It was walked through as many steps as it was to be at most, and isn't at the moment yet: the
    # record is to be written down and walked on
    behind: bool = False
    # Its time goes on now: by the clock, or for a step that counts by what's measured, as that's there
    counting: bool = False
    # It's at the end of its step's time as the program has it, and in it all the same: it waits for the user, or
    # got more time. What goes by its time is asked from before that end.
    at_end: bool = False
    # How long each step of the program lasts. Another one with the same steps goes by the number of the step.
    lengths: tuple[float, ...] = ()
    # Seconds of the step that are left, whether or not they count now. None in a step of days.
    left: float | None = None
    # In a step that counts by what's measured: that was at its value, which a line has none of, it's away from that
    # again as far as is known, and it wasn't in time
    reached: bool = False
    away: bool = False
    late: bool = False
    # It stands since Mycodo was off, and gives nothing. ``off``: for how many seconds that was, if it's known.
    # ``too_long``: it stands so since its step lasted the longest it can, and not for that.
    cut: bool = False
    off: float | None = None
    too_long: bool = False
    # Or since a user stopped it
    stopped: bool = False
    # When its step will have lasted the longest it can, while that goes on, and the seconds until then
    longest_at: datetime.datetime | None = None
    longest_left: float | None = None
    # Somebody should be there in its step
    attended: bool = False
    # The program's values that a user set for this step, by their IDs, "" for its own
    own: tuple[str, ...] = ()
    # What's to do in the step, in the order it comes. ``waits_for``: it waits at the step's end until these are done,
    # each by its text.
    to_do: tuple[ToDo, ...] = ()
    waits_for: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Stretch:
    """A stretch of time in a drawing, and the lowest and highest a method gives in it. None: no number."""

    begin: datetime.datetime
    end: datetime.datetime
    lowest: float | None
    highest: float | None


@dataclass(frozen=True, slots=True)
class Stands:
    """Where a program stands, beside what it gives."""

    # The step: its ID, its number counted from 1, of how many, and its name
    step: str = ""
    number: int = 0
    of: int = 0
    name: str = ""
    # The round, counted from 1
    round: int = 1
    # The day in the step and of how many, and the day of the run and of how many. 0 where there are
    # no days to show: a program of minutes and hours.
    day: int = 0
    days: int = 0
    run_day: int = 0
    run_days: int = 0
    # When the step ends. None while it's frozen or waits.
    ends: datetime.datetime | None = None
    # It's a value also while it's frozen, or waits at a step's end for the user: for "next step", or until what's in
    # ``waits_for`` is done
    frozen: bool = False
    waiting: bool = False
    # It's over, also where it still gives a value: its last, or the one it has for its end
    finished: bool = False
    # Seconds of the step that are left, whether or not they count now. None: a step of days, or it's over.
    left: float | None = None
    # Whether the step's time counts by what's measured (``near``), and its value goes in a line. Then whether what's
    # measured was at its value yet, is known to be away from that again, and wasn't there in time. For every step
    # whether its time goes on now.
    near: bool = False
    line: bool = False
    counting: bool = False
    reached: bool = False
    away: bool = False
    late: bool = False
    # It stands since Mycodo was off, and gives nothing: "Resume" goes on with it. For how many seconds that was,
    # if it's known. ``too_long``: it stands so since the step lasted the longest it can.
    cut: bool = False
    off: float | None = None
    too_long: bool = False
    # Or since a user stopped it
    stopped: bool = False
    # What's to do in the step, in the order it comes, and the texts of those that it waits for at its end
    to_do: tuple[ToDo, ...] = ()
    waits_for: tuple[str, ...] = ()
    # For a step whose time counts by what's measured: the ID and the name of the value that's to be measured, where
    # that isn't the program's own, what it's to be, and on which side of it
    by: str = ""
    by_name: str = ""
    to: Value = None
    side: Side = Side.NEAR
    # Seconds until the step has lasted the longest it can. None: it can last as long as it takes.
    longest_left: float | None = None
    # Somebody should be there
    attended: bool = False
    # The program's values that a user set for this step, by their IDs, "" for its own: they aren't what it says
    own: tuple[str, ...] = ()
    # What comes soon enough to be told of now, and in how many seconds there's more of that, if it's known
    soon: tuple[Soon, ...] = ()
    soon_in: float | None = None

    def plain(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "number": self.number,
            "of": self.of,
            "name": self.name,
            "round": self.round,
            "day": self.day,
            "days": self.days,
            "run_day": self.run_day,
            "run_days": self.run_days,
            "ends": self.ends.isoformat() if self.ends else None,
            "frozen": self.frozen,
            "waiting": self.waiting,
            "finished": self.finished,
            "left": self.left,
            "near": self.near,
            "line": self.line,
            "counting": self.counting,
            "reached": self.reached,
            "away": self.away,
            "late": self.late,
            "cut": self.cut,
            "off": self.off,
            "too_long": self.too_long,
            "stopped": self.stopped,
            "to_do": [one.plain() for one in self.to_do],
            "waits_for": list(self.waits_for),
            "by": self.by,
            "by_name": self.by_name,
            "to": self.to,
            "side": self.side.value,
            "longest_left": self.longest_left,
            "attended": self.attended,
            "own": list(self.own),
            "soon": [one.plain() for one in self.soon],
            "soon_in": self.soon_in,
        }

    @classmethod
    def from_plain(cls, data: Mapping[str, Any]) -> "Stands":
        return cls(
            step=str(data.get("step") or ""),
            number=_whole(data.get("number")),
            of=_whole(data.get("of")),
            name=str(data.get("name") or ""),
            round=_whole(data.get("round")) or 1,
            day=_whole(data.get("day")),
            days=_whole(data.get("days")),
            run_day=_whole(data.get("run_day")),
            run_days=_whole(data.get("run_days")),
            ends=_when(data.get("ends")),
            frozen=data.get("frozen") is True,
            waiting=data.get("waiting") is True,
            finished=data.get("finished") is True,
            left=_number(data.get("left")),
            near=data.get("near") is True,
            line=data.get("line") is True,
            counting=data.get("counting") is True,
            reached=data.get("reached") is True,
            away=data.get("away") is True,
            late=data.get("late") is True,
            cut=data.get("cut") is True,
            off=_number(data.get("off")),
            to_do=tuple(ToDo.from_plain(one) for one in listed(data.get("to_do")) if isinstance(one, Mapping)),
            waits_for=tuple(str(one) for one in listed(data.get("waits_for"))),
            too_long=data.get("too_long") is True,
            stopped=data.get("stopped") is True,
            by=str(data.get("by") or ""),
            by_name=str(data.get("by_name") or ""),
            to=_value(data.get("to")),
            side=Side(data["side"]) if data.get("side") in set(Side) else Side.NEAR,
            longest_left=_number(data.get("longest_left")),
            attended=data.get("attended") is True,
            own=tuple(str(one) for one in listed(data.get("own"))),
            soon=tuple(Soon.from_plain(one) for one in listed(data.get("soon")) if isinstance(one, Mapping)),
            soon_in=_number(data.get("soon_in")),
        )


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
    # For a program: where it stands
    stands: Stands | None = None
    # For a program: what it gives beside its own value, by the ID of each. None: nothing from here.
    others: Mapping[str, Value] = field(default_factory=dict)
    # And which of those its step has a value for that's kept back: it's frozen, and somebody should be there. What goes
    # by one is off then, whatever else it would go by without it.
    off: tuple[str, ...] = ()

    def other(self, id: str) -> "Answer":
        """What it gives for one of its other values, as an answer of its own. With no ID it's this one."""
        if not id or self.what in (Is.NOT_STARTED, Is.FINISHED):
            return self
        if id not in self.others:
            why = self.why if self.what is Is.NO_VALUE and not self.others else f"The program has no value {id!r}"
            return dataclasses.replace(
                self, what=Is.NO_VALUE, value=None, why=why, moving=False, limit="", others={}, off=()
            )
        value, why, stands = self.others[id], "", self.stands
        if value is None and stands is not None:
            why = self.why if stands.cut else FROZEN if id in self.off else ""
        return Answer(
            Is.NOTHING if value is None else Is.VALUE,
            value,
            why=why,
            next_change=self.next_change,
            finishes=self.finishes,
            stands=self.stands,
        )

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
            "stands": self.stands.plain() if self.stands else None,
            "others": dict(self.others),
            "off": list(self.off),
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
        for each in listed(data.get("parts")):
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
        stands, others = data.get("stands"), data.get("others")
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
            stands=Stands.from_plain(stands) if isinstance(stands, Mapping) else None,
            others={str(id): _value(one) for id, one in others.items()} if isinstance(others, Mapping) else {},
            off=tuple(str(one) for one in listed(data.get("off"))),
        )
