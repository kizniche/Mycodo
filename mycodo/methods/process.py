"""A program's steps that count by what's measured: 60 minutes at 66 degrees, counted from when it's 66 degrees.

``place()`` in program.py says where a program stands and measures nothing. ``told()`` here is told what was
measured, and moves such a step on: whoever runs the program calls it at each new value and once a period, and has
the place written down. Between two of those the step stands at what it was told.

**A step that stays at a value** is reached when what's measured is close enough to it, or went from one side of it
to the other. From then on its time counts while that's close enough. When it leaves that again the time waits, goes
on, or starts over, as the program says.

**A step whose value goes in a line** counts while what's measured isn't further behind the line than close enough:
below one that rises, above one that falls. So its value is never further ahead than that. It begins where the
measurement is: a kiln that's still at 80 degrees goes on from there, on a line that begins at 20.

A step can wait for another value of the program than its own, each with its own measurement, and it can be reached at
the value or beyond it, on one side: water that boils is at 96 degrees or more. Then it's away again once it's further
back than close enough.

No measurement isn't a wrong one: nothing counts then, whatever the program says of one that's away.
"""

import dataclasses
import datetime
from collections.abc import Mapping

from mycodo.methods.program import (
    MOST_WALKED,
    close_enough,
    counts_near,
    has_come,
    is_line,
    left_of_it,
    length_now,
    place,
    to_reach,
    waited_value,
    waits_by,
)
from mycodo.methods.soak import NOT_YET, PLACED, Soak
from mycodo.methods.types import Away, Is, Place, Program, Record, Side

# Seconds it has to be away for its time to start over: one wrong reading in 55 minutes isn't that
AWAY_FOR = 60.0


@dataclasses.dataclass(frozen=True, slots=True)
class Measured:
    """A value that was measured, in the unit of the program's value it's for, and when: in seconds since 1970."""

    value: float
    at: float


def told(
    program: Program,
    record: Record,
    at: datetime.datetime,
    measured: Measured | Mapping[str, Measured] | None,
    passed: float | None,
    day_begins: datetime.time | None = None,
    *,
    most: int = MOST_WALKED,
) -> Place:
    """Where a program stands at a moment, as ``place()``, once it was told what's measured.

    At most one step that counts by it is entered at one telling. What was left over of the time at the end of one
    isn't given to the next: that has to be reached first, or begins now.

    :param measured: the newest value for the program's own, or None when there's none that's new enough. Or the newest
        ones by the ID of the program's value that each is for, its own under ""
    :param passed: seconds since it was told last, by a clock that never jumps. None: it wasn't, since Mycodo started
    """
    found = place(program, record, at, day_begins, most=most)
    if found.what is not Is.VALUE or found.frozen or found.waiting or found.cut or found.behind:
        return found
    index = found.index
    if not counts_near(program.steps[index]):
        return found
    by = program.steps[index].by
    its = measured.get(by) if isinstance(measured, Mapping) else measured if not by else None
    moved = _told(program, found.record, index, its, max(passed or 0.0, 0.0))
    # It stands at what it has until it's told again. When it's over by that, it's over now, and the next begins now.
    assert moved.counting_since is not None
    moved = dataclasses.replace(moved, counting_since=max(at.astimezone(datetime.UTC), moved.counting_since))
    after = place(program, moved, at, day_begins, most=most)
    return dataclasses.replace(after, passed=(*found.passed, *after.passed))


def _told(program: Program, record: Record, index: int, measured: Measured | None, passed: float) -> Record:
    soak, reach, by = Soak.of_more(record.more), to_reach(program, index), waits_by(program.steps[index])
    if (soak.of, soak.by) != (reach, by):
        # The step begins, or its value is another one since the program was changed: that's to be reached. The time
        # it has had stays, and so do what was added to it, and what was to do in it and was done. None of the time
        # since the last telling is this one's.
        came = _came(program, record, index)
        soak = Soak(of=reach, by=by, added=soak.added, longer=soak.longer, stood=soak.stood, done=soak.done, came=came)
        passed = 0.0
    if measured is None:
        # What was away isn't known to be so any more
        soak = dataclasses.replace(soak, fits=False, on=False, away=None)
        return dataclasses.replace(record, more=soak.more())
    step = program.steps[index]
    # A program that runs for so long can be over in the middle of the step
    left = left_of_it(program, record, index)
    most = length_now(step, record) if left is None else min(length_now(step, record), max(left, 0.0))
    if is_line(program, index):
        soak, counted = _in_a_line(program, record, index, soak, measured, passed, most)
    else:
        soak, counted = _at_a_value(program, record, index, soak, measured, passed, most)
    if step.within > 0 and soak.waited >= step.within:
        soak = dataclasses.replace(soak, late=True)
    soak = dataclasses.replace(soak, seen=measured.value, seen_at=measured.at)
    return dataclasses.replace(record, counted=counted, more=soak.more())


def _came(program: Program, record: Record, index: int) -> tuple[str, ...]:
    """What's to do in the step and has come: that stays so, also when the step's time starts over."""
    tasks = program.steps[index].tasks
    return tuple(task.id for task in tasks if has_come(program, record, index, task, record.counted))


def _at_a_value(
    program: Program, record: Record, index: int, soak: Soak, measured: Measured, passed: float, most: float
) -> tuple[Soak, float]:
    step, counted = program.steps[index], record.counted
    value, near = float(waited_value(step) or 0.0), close_enough(program, step)
    crossed = False
    if step.side is Side.NEAR:
        there = abs(measured.value - value) <= near
        crossed = soak.seen is not None and (soak.seen - value) * (measured.value - value) < 0
    else:
        beyond = measured.value - value if step.side is Side.ABOVE else value - measured.value
        there = beyond >= (-near if soak.reached else 0.0)
    if not soak.reached:
        if not (there or crossed):
            return dataclasses.replace(soak, fits=False, on=False, waited=soak.waited + passed), counted
        soak = dataclasses.replace(soak, reached=True)
    fits = there or program.away is Away.GO_ON
    if fits and soak.fits:
        counted = max(min(counted + passed, most), counted)
    away = None if there else 0.0 if soak.away is None else soak.away + passed
    if program.away is Away.OVER and away is not None and away >= AWAY_FOR:
        came = _came(program, record, index)
        return dataclasses.replace(soak, reached=False, fits=False, on=False, away=None, came=came), 0.0
    return dataclasses.replace(soak, fits=fits, on=fits, away=away), counted


def _in_a_line(
    program: Program, record: Record, index: int, soak: Soak, measured: Measured, passed: float, most: float
) -> tuple[Soak, float]:
    step, counted = program.steps[index], record.counted
    first, last, length = to_reach(program, index)
    near, slope = close_enough(program, step), (last - first) / length

    def where(value: float) -> float:
        """The time of the line at which it's at a value."""
        return min(max((value - first) / slope, 0.0), most)

    ahead_by = near / abs(slope)
    if soak.line != PLACED:
        there, begins = where(measured.value), soak.line == NOT_YET
        # Not only on the word of one reading, where that takes it further than what's close enough
        far = abs(there - counted) > ahead_by
        agrees = soak.seen is not None and soak.seen_at != measured.at and abs(soak.seen - measured.value) <= near
        elsewhere = begins or (far and there < counted)
        if elsewhere and far and not agrees:
            return dataclasses.replace(soak, fits=False, on=False, waited=soak.waited + passed), counted
        if elsewhere:
            if there < counted:
                soak = dataclasses.replace(soak, came=_came(program, record, index))
            counted = there
        soak = dataclasses.replace(soak, line=PLACED, fits=False)
    # As far as it can go without what's measured being further behind than close enough
    furthest = where(measured.value + (near if slope > 0 else -near))
    fits = counted <= furthest and (measured.value - first) / slope >= -ahead_by
    gained = max(min(counted + passed, furthest) - counted, 0.0) if fits and soak.fits else 0.0
    counted += gained
    # At the furthest it goes on only as fast as what's measured does, or not at all
    on = fits and (counted < furthest or counted >= most or 0 < passed <= 2 * gained)
    waited = soak.waited + passed - gained
    return dataclasses.replace(soak, reached=soak.reached or fits, fits=fits, on=on, waited=waited), counted
