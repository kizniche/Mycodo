"""Runs its Actions every so often, if wanted only between two times of day.

While Mycodo runs it counts on a clock that isn't set, so setting the system's clock neither holds it up nor
hurries it. The time of its next run is kept by the system's clock too, only to carry over a restart: a
timer of three days goes on counting. What was kept counts when the clock was right as it was written and
is right now. It never waits longer than one interval, or than the time until its first run.
"""

import time
from datetime import UTC, datetime, timedelta
from datetime import time as time_of_day
from typing import Any

from mycodo.module import Function, FunctionModule, ModuleError

MODULE: FunctionModule = {
    "kind": "function",
    "id": "timer",
    "name": "Timer",
    "manufacturer": "Mycodo",
    "description": "Runs its Actions every so often: every 10 minutes, every 3 days. If wanted, only between two "
    "times of day.",
    "guide": [
        "Say how often, add the Actions it's to run, activate each of them, and activate the timer. A pump that "
        "runs for 5 minutes every 2 hours is Every 7200 seconds, with an Output Action that's on for 300 seconds.",
    ],
    "period": None,
    "actions": True,
    "clock": "wait_for_clock",
    "options": [
        {
            "id": "every",
            "type": "duration",
            "label": "Every",
            "min": 1,
            "max": 31622400,
            "required": True,
            "help": "From the beginning of one run to the beginning of the next: 600 is 10 minutes, 86400 a day.",
        },
        {
            "id": "first",
            "type": "select",
            "label": "First run",
            "choices": [
                {"value": "after", "label": "After that time"},
                {"value": "now", "label": "As soon as it's activated"},
                {"value": "other", "label": "After another time"},
            ],
            "default": "after",
        },
        {
            "id": "first_after",
            "type": "duration",
            "label": "First run after",
            "min": 1,
            "max": 31622400,
            "required": True,
            "show_if": {"option": "first", "equals": "other"},
            "help": "Two timers of the same interval don't run at the same moment when one begins later: two pumps "
            "that take turns every hour, with 1800 for the second.",
        },
        {
            "id": "missed",
            "type": "select",
            "label": "A run that came due while Mycodo was off",
            "choices": [
                {"value": "once", "label": "Is made up for once, when Mycodo is back"},
                {"value": "skip", "label": "Is left out"},
            ],
            "default": "once",
        },
        {
            "id": "between",
            "type": "boolean",
            "label": "Only between two times of day",
            "default": False,
            "help": "A run that comes due outside of them is left out.",
        },
        {
            "id": "from_time",
            "type": "time_of_day",
            "label": "From",
            "required": True,
            "show_if": {"option": "between", "equals": True},
        },
        {
            "id": "to_time",
            "type": "time_of_day",
            "label": "To",
            "required": True,
            "show_if": {"option": "between", "equals": True},
            "help": "A time before the first one is on the next day: from 22:00 to 06:00.",
        },
        {
            "id": "wait_for_clock",
            "type": "boolean",
            "label": "Wait until the clock is right",
            "default": True,
            "show_if": {"option": "between", "equals": True},
            "help": "A computer without a clock of its own doesn't know the time until it has it from the network.",
        },
    ],
}

NEXT_AT, CLOCK_RIGHT, HAS_RUN = "next_at", "clock_right", "has_run"


def within(now: time_of_day, first: time_of_day, last: time_of_day) -> bool:
    """Whether a time of day is between two, the second on the next day when it's the earlier one."""
    if first <= last:
        return first <= now < last
    return now >= first or now < last


class Timer(Function):
    @classmethod
    def validate(cls, options: Any) -> None:
        if options.between and options.from_time is not None and options.from_time == options.to_time:
            raise ModuleError(
                "From and To are the same time, so it would never run. For the whole day, leave "
                '"Only between two times of day" off'
            )

    def setup(self) -> None:
        # When it's run next, on the clock that isn't set, and whether the system's clock was right at the
        # last run
        self._due: float | None = None
        self._right = False
        self._last = ""

    def run(self) -> None:
        now, wall, every, right = time.monotonic(), datetime.now(UTC), float(self.options.every), self.clock_right
        if self._due is None:
            self._due = now + self._first(wall, every, right)
        elif right and not self._right:
            # The clock is right now: what was kept with a right clock counts again
            kept = self._kept(wall, every)
            if kept is not None:
                self._due = now + kept
        self._right = right
        fired = now >= self._due
        if fired:
            if self.options.first == "other" and not self.run_state.get(HAS_RUN):
                self.run_state[HAS_RUN] = True
            self._its_time()
            self._due += every
            if self._due <= now:
                # Runs that came due while one took long, or the computer slept, are left out
                self._due = now + every - (now - self._due) % every
        left = max(self._due - now, 0.0)
        self._keep(wall + timedelta(seconds=left), right, fired)
        self.run_again(left)
        at = datetime.now() + timedelta(seconds=left)
        today = at.date() == datetime.now().date()
        self.show(f"{self._last}Next at {at:%H:%M:%S}" if today else f"{self._last}Next on {at:%Y-%m-%d %H:%M}")

    def _first(self, wall: datetime, every: float, right: bool) -> float:
        """Seconds until the first run since it was started."""
        kept = self._kept(wall, every) if right else None
        if kept is not None:
            return kept
        if NEXT_AT in self.run_state:
            # It was running before, and what was kept can't be gone by: a whole interval from now
            return self._longest(every)
        return 0.0 if self.options.first == "now" else self._longest(every)

    def _longest(self, every: float) -> float:
        """How long it can be until the next run: before the first one, that can be a time of its own."""
        first = self.options.first == "other" and not self.run_state.get(HAS_RUN)
        return float(self.options.first_after) if first else every

    def _kept(self, wall: datetime, every: float) -> float | None:
        """Seconds until the run that was kept. None when none was, or not with a right clock."""
        if not self.run_state.get(CLOCK_RIGHT):
            return None
        try:
            left = (datetime.fromisoformat(str(self.run_state.get(NEXT_AT))) - wall).total_seconds()
        except (TypeError, ValueError):
            return None
        if left > 0:
            return min(left, self._longest(every))
        if self.options.missed == "once":
            return 0.0
        # The next one, as if it had gone on counting
        return every - (-left) % every

    def _keep(self, at: datetime, right: bool, fired: bool) -> None:
        if not right and not fired and self.run_state.get(CLOCK_RIGHT):
            # What was kept with a right clock stays until the clock is right again, or until it has run:
            # from then on it counts from that run
            return
        kept = at.isoformat(timespec="seconds")
        if self.run_state.get(NEXT_AT) != kept or self.run_state.get(CLOCK_RIGHT) != right:
            self.run_state[NEXT_AT] = kept
            self.run_state[CLOCK_RIGHT] = right

    def _its_time(self) -> None:
        options, now = self.options, datetime.now()
        if options.between and not within(now.time(), options.from_time, options.to_time):
            self._last = f"Not between {options.from_time:%H:%M} and {options.to_time:%H:%M} at {now:%H:%M}. "
        elif self.run_actions():
            self._last = f"Ran its Actions at {now:%H:%M:%S}. "
        else:
            self._last = f"Its Actions still ran at {now:%H:%M:%S}: left out. "
