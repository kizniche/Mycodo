"""Whether a device's newest value still says what it's at now."""

from datetime import UTC, datetime

# Seconds a value may be late by before it's old, whatever the period: a read takes its time
SLACK = 5.0


def age_of(time: str | datetime, now: datetime | None = None) -> float:
    """How many seconds ago a value was measured. Raises ValueError for a time that isn't one."""
    when = datetime.fromisoformat(time) if isinstance(time, str) else time
    return max(0.0, ((now or datetime.now(UTC)) - when).total_seconds())


def is_old(age: float, state: str, period: float | None, on_change: bool = False) -> bool:
    """Whether a value isn't to be taken for what it is now.

    :param age: seconds since it was measured
    :param state: how its device is doing: "running", "error", "starting"
    :param period: seconds between the device's reads, None for one that records values as they come
    :param on_change: it's stored only when it changes, so it holds for as long as the device runs
    """
    if on_change or period is None:
        # Nothing new isn't a sign of anything, while the device runs
        return state != "running"
    # A device in error has missed a read already, unless this value came with what failed
    return age > period * (1 if state == "error" else 2) + SLACK
