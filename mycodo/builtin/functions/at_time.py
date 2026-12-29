"""At Set Times: runs its Actions at times of day, and at sunrise or sunset, on the days that are chosen.

A time is one moment of the real clock. In an hour that the clocks skip it's the moment they jump, and in one
that comes twice it's the first. What it keeps is the last of its times that it was there for, so none runs
twice when the clock is set back a little or Mycodo starts again, and one that just went by isn't left out.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from mycodo.methods.schedule import moment
from mycodo.module import Function, FunctionModule, ModuleError
from mycodo.zone import system_zone

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TIME, SUNRISE, SUNSET = "time", "sunrise", "sunset"

MODULE: FunctionModule = {
    "kind": "function",
    "id": "at_time",
    "name": "At Set Times",
    "manufacturer": "Mycodo",
    "description": "Runs its Actions at times of day, at sunrise or at sunset, on the days you choose: lights on "
    "half an hour before sunset, a feeding at 8:00 and 18:00.",
    "guide": [
        "Add a time, then the Actions it's to run, activate each of them, and activate this Function. All its times "
        "run the same Actions: lights that go on at sunset and off at 2:00 are two of these Functions.",
        "For sunrise and sunset, Mycodo has to know where it is: enter that under System.",
        "What an Action switched without a time stays so until something else switches it. When Mycodo starts again, "
        "the output goes to its default state, and this Function does nothing until its next time.",
    ],
    "period": None,
    "actions": True,
    "clock": "wait_for_clock",
    "options": [
        {
            "id": "times",
            "type": "group_list",
            "label": "Times",
            "min_items": 1,
            "options": [
                {
                    "id": "at",
                    "type": "select",
                    "label": "At",
                    "choices": [
                        {"value": TIME, "label": "A time of day"},
                        {"value": SUNRISE, "label": "Sunrise"},
                        {"value": SUNSET, "label": "Sunset"},
                    ],
                    "default": TIME,
                    "required": True,
                },
                {
                    "id": "time",
                    "type": "time_of_day",
                    "label": "Time",
                    "required": True,
                    "show_if": {"option": "at", "equals": TIME},
                },
                {
                    "id": "minutes",
                    "type": "integer",
                    "label": "Minutes before or after",
                    "min": -720,
                    "max": 720,
                    "default": 0,
                    "unit": "min",
                    "show_if": {"option": "at", "in": [SUNRISE, SUNSET]},
                    "help": "-30 is half an hour before it, 30 half an hour after it.",
                },
            ],
        },
        {
            "id": "days",
            "type": "multi_select",
            "label": "On these days",
            "choices": [{"value": day.lower(), "label": day} for day in DAYS],
            "default": [day.lower() for day in DAYS],
            "help": "A sunset belongs to the day it ends, also with minutes after it that go past midnight.",
        },
        {
            "id": "missed",
            "type": "duration",
            "label": "Runs late by up to",
            "min": 0,
            "max": 43200,
            "default": 300,
            "help": "For a time that came while Mycodo was off or starting. One that's longer ago is left out. "
            "0 leaves out every one.",
        },
        {
            "id": "wait_for_clock",
            "type": "boolean",
            "label": "Wait until the clock is right",
            "default": True,
            "help": "A computer without a clock of its own doesn't know the time until it has it from the network.",
        },
    ],
}

# What's kept: the last of its times that it was there for, or when it was activated; whether it's one of its
# times; and what its settings were
AFTER, WAS_ONE, SETTINGS = "after", "was_one", "settings"
# A run is never on the second itself: this late is on time
ON_TIME = timedelta(seconds=10)
# What's kept is further ahead than this only when the clock was wrong
AHEAD = timedelta(hours=1)
# It looks again at least this often: the clock that counts and the one on the wall drift apart
LOOKS = 3600.0
# How far it looks for its next time: near the poles there's no sunrise for months
FURTHEST = 400


class AtTime(Function):
    @classmethod
    def validate(cls, options: Any) -> None:
        if not options.days:
            raise ModuleError("Choose at least one day")
        found = [_same(one) for one in options.times if one.at != TIME or one.time is not None]
        if len(set(found)) < len(found):
            raise ModuleError("A time is in the list twice")

    def setup(self) -> None:
        self._last = ""
        self._days = {DAYS.index(day.capitalize()) for day in self.options.days}

    def run(self) -> None:
        now, today = datetime.now(UTC), datetime.now(system_zone()).date()
        self._wrong = ""
        after = self._after(now)
        # The days around today: a time can be up to 12 hours before or after the sun's
        near = sorted(
            one for days in range(-2, 2) for one in self._on(today + timedelta(days=days)) if after < one[0] <= now
        )
        if near:
            self._came(*near[-1], now)
        when, what = self._next(now, today)
        self.problem(self._wrong)
        if when is None:
            self.show(f"{self._last}No time to come")
            self.run_again(LOOKS)
            return
        self.show(
            f"{self._last}Next: {_in_words(when, today)} ({what})"
            if what
            else f"{self._last}Next: {_in_words(when, today)}"
        )
        self.run_again(min((when - now).total_seconds(), LOOKS))

    def _after(self, now: datetime) -> datetime:
        """The moment after which its times count."""
        settings = [_same(one) for one in self.options.times] + [sorted(self._days)]
        try:
            after = datetime.fromisoformat(str(self.run_state.get(AFTER))).astimezone(UTC)
        except ValueError:
            after = None
        ahead = AHEAD if self.run_state.get(WAS_ONE) else timedelta()
        if after is None or self.run_state.get(SETTINGS) != _plain(settings) or after > now + ahead:
            # Just activated, or its times are others now, or the clock was wrong: nothing before now counts
            self.run_state[SETTINGS] = _plain(settings)
            self._keep(now, False)
            return now
        return after

    def _keep(self, when: datetime, was_one: bool) -> None:
        self.run_state[AFTER] = when.isoformat()
        self.run_state[WAS_ONE] = was_one

    def _came(self, when: datetime, what: str, now: datetime) -> None:
        """One of its times has come. Of several, the last: they all run the same Actions."""
        # Before the Actions, so it's never run twice
        self._keep(when, True)
        said = f"{when.astimezone(system_zone()):%H:%M}" + (f" ({what})" if what else "")
        if now - when > max(timedelta(seconds=float(self.options.missed)), ON_TIME):
            self._last = f"Left out {said}: that was too long ago. "
            self.log.warning("Left out %s: that was too long ago", said)
        elif self.run_actions(message=what[:1].upper() + what[1:] if what else said):
            self._last = f"Ran its Actions for {said}. "
        else:
            self._last = f"Its Actions still ran at {said}: left out. "

    def _next(self, now: datetime, today: date) -> tuple[datetime | None, str]:
        """The first of its times to come, and what it is."""
        found: list[tuple[datetime, str]] = []
        last = FURTHEST
        for days in range(-2, FURTHEST):
            if days > last:
                break
            coming = [one for one in self._on(today + timedelta(days=days)) if one[0] > now]
            if coming and not found:
                # The next day can have an earlier one: minutes before its sunrise
                last = days + 2
            found += coming
        return min(found) if found else (None, "")

    def _on(self, day: date) -> list[tuple[datetime, str]]:
        """Its times on a day, each with what it is."""
        if day.weekday() not in self._days:
            return []
        found = []
        for one in self.options.times:
            if one.at == TIME:
                found.append((moment(system_zone(), day, one.time), ""))
                continue
            try:
                sun = self.sun(day)
            except ModuleError as error:
                # Its other times still count
                self._wrong = str(error)
                continue
            when = sun.rise if one.at == SUNRISE else sun.set
            if when is not None:
                found.append((when + timedelta(minutes=one.minutes), _what(one)))
        return found


def _same(one: Any) -> str:
    return f"{one.time}" if one.at == TIME else f"{one.at} {one.minutes}"


def _plain(settings: list[Any]) -> str:
    return "; ".join(str(one) for one in settings)


def _what(one: Any) -> str:
    minutes = one.minutes
    return one.at if not minutes else f"{abs(minutes)} min {'before' if minutes < 0 else 'after'} {one.at}"


def _in_words(when: datetime, today: date) -> str:
    local = when.astimezone(system_zone())
    if local.date() == today:
        return f"today at {local:%H:%M}"
    if local.date() == today + timedelta(days=1):
        return f"tomorrow at {local:%H:%M}"
    return f"{DAYS[local.weekday()]}, {local:%Y-%m-%d} at {local:%H:%M}"
