"""Where a program stands, in words: what a run shows, and the pages of what uses a program."""

from datetime import datetime

from mycodo.methods.types import Answer, Is


def _when(moment: datetime) -> str:
    """A time as it's read: with its date when that isn't today."""
    local = moment.astimezone()
    return local.strftime("%H:%M" if local.date() == datetime.now().date() else "%Y-%m-%d %H:%M")


def says(answer: Answer) -> str:
    """Where a program stands, in a line."""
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
    if stands.frozen:
        parts.append("frozen")
    elif stands.waiting:
        parts.append('waits for "Next step"')
    elif stands.ends is not None:
        parts.append(f"until {_when(stands.ends)}")
    line = ", ".join(parts)
    return line[0].upper() + line[1:]
