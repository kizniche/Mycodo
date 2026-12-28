"""Methods: a value that changes over time, for a setpoint or an output to follow.

A method is a schedule or a program. A schedule is points that repeat by the clock, over a day, a week,
a month, a year or any length, and what it gives follows from the time alone. A program is steps that
run once it's started.

This package works the values out and nothing else: it has no database and no clock of its own. A
method comes in as plain data and a time with its zone, and an answer goes out.
"""

from mycodo.methods.reading import check_laid, curve, value
from mycodo.methods.schedule import check
from mycodo.methods.types import (
    LAST_DAY,
    MOST_DEEP,
    MOST_LAID,
    MOST_POINTS,
    After,
    Answer,
    Bezier,
    Cycle,
    End,
    How,
    Is,
    Laid,
    MethodError,
    Part,
    Point,
    Schedule,
    Sine,
    Then,
    TooMuchToDraw,
    Value,
)

__all__ = [
    "LAST_DAY",
    "MOST_DEEP",
    "MOST_LAID",
    "MOST_POINTS",
    "After",
    "Answer",
    "Bezier",
    "Cycle",
    "End",
    "How",
    "Is",
    "Laid",
    "MethodError",
    "Part",
    "Point",
    "Schedule",
    "Sine",
    "Then",
    "TooMuchToDraw",
    "Value",
    "check",
    "check_laid",
    "curve",
    "value",
]
