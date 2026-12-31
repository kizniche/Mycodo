"""Where a program stands, in words: what a run shows, and the pages of what uses a program."""

import math
from datetime import datetime

from mycodo.methods.types import Answer, Is, Stands
from mycodo.text import lasts, named


def _when(moment: datetime) -> str:
    """A time as it's read: with its date when that isn't today."""
    local = moment.astimezone()
    return local.strftime("%H:%M" if local.date() == datetime.now().date() else "%Y-%m-%d %H:%M")


def time_left(seconds: float) -> str:
    """What's left of a step, in whole minutes, and in seconds for the last one."""
    return lasts(math.ceil(seconds / 60) * 60 if seconds > 60 else math.ceil(seconds))


def _by_the_measurement(stands: Stands, goal: str) -> list[str]:
    """What a step says that counts by what's measured."""
    left = [f"{time_left(stands.left)} left"] if stands.left else []
    if not stands.line and not stands.reached:
        said = [f"until it's at {goal}" if goal else "until its value is reached"]
    elif stands.counting:
        said = left
    elif stands.line or not stands.away:
        # Also where nothing is measured: whether it's away isn't known then
        said = ["waits for the measurement", *left]
    else:
        said = [f"waits until it's back at {goal}" if goal else "waits until it's back at its value", *left]
    return [*said, "later than it should be"] if stands.late and not stands.reached else said


def says(answer: Answer, goal: str = "") -> str:
    """Where a program stands, in a line.

    :param goal: the value that's to be measured in the step, with its unit, where that's known
    """
    stands = answer.stands
    if answer.what is Is.NOT_STARTED:
        return f"Starts {_when(answer.next_change)}" if answer.next_change else answer.why or "It hasn't started"
    if stands is None:
        return answer.why
    if stands.finished:
        # One that's read by a run finishes at a moment that only the run knows
        return f"Finished {_when(answer.finishes)}" if answer.finishes else "Finished"
    parts = [f"Day {stands.run_day} of {stands.run_days}"] if stands.run_days else []
    parts.append(stands.name or f"step {stands.number} of {stands.of}")
    if stands.round > 1:
        parts.append(f"round {stands.round}")
    if stands.days:
        parts.append(f"day {stands.day} of {stands.days}")
    if stands.cut:
        parts.append(f"stands since Mycodo was off{f' for {time_left(stands.off)}' if stands.off else ''}")
        parts.append('waits for "Resume"')
    elif stands.frozen:
        parts.append("frozen")
    elif stands.waits_for:
        parts.append(f"waits until {named(stands.waits_for)} is done")
    elif stands.waiting:
        parts.append('waits for "Next step"')
    elif stands.near:
        parts += _by_the_measurement(stands, goal)
    elif stands.ends is not None:
        parts.append(f"until {_when(stands.ends)}")
    line = ", ".join(parts)
    return line[0].upper() + line[1:]
