"""How long the computer has been on: a time that setting the clock doesn't change, and that goes on over a
restart of Mycodo. For a module that saves when something was, and wants to know later how long ago that is::

    self.run_state["dosed"] = uptime.now().plain()
    ...
    ago = uptime.since(self.run_state.get("dosed"))   # None: the computer was started since, or it isn't known
"""

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


@dataclass(frozen=True)
class Moment:
    # Which start of the computer it's of. Empty: that can't be said
    boot: str
    # Seconds since then
    seconds: float

    def plain(self) -> list[Any]:
        """To save it."""
        return [self.boot, round(self.seconds, 1)]


def now() -> Moment:
    try:
        boot = BOOT_ID.read_text(encoding="utf-8").strip()
    except OSError:
        boot = ""
    return Moment(boot, time.monotonic())


def since(saved: Any) -> float | None:
    """The seconds since a moment that was saved, or None when it isn't known."""
    if not isinstance(saved, list | tuple) or len(saved) != 2:
        return None
    boot, seconds = saved
    here = now()
    if not here.boot or boot != here.boot or isinstance(seconds, bool) or not isinstance(seconds, int | float):
        return None
    return max(here.seconds - seconds, 0.0)
