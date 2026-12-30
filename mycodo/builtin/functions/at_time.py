"""At Set Times: runs its Actions at times of day, and at sunrise or sunset, on the days that are chosen.

A time is one moment of the real clock. In an hour that the clocks skip it's the moment they jump, and in one
that comes twice it's the first. What it keeps is the last of its times that it was there for, so none runs
twice when the clock is set back a little or Mycodo starts again, and one that just went by isn't left out.
"""

from datetime import UTC, date, datetime, timedelta
from datetime import time as time_of_day
from time import monotonic
from typing import Any

from mycodo.methods.schedule import moment
from mycodo.module import Function, FunctionModule, ModuleError, SetupError
from mycodo.sun import HORIZON
from mycodo.zone import system_zone

START_OF_DAY = time_of_day()
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TIME, SUNRISE, SUNSET = "time", "sunrise", "sunset"
# Which moment counts as sunrise and sunset: how far from straight above the sun is then, in degrees, and what
# that's called in the morning and in the evening
NORMAL, OWN = "normal", "own"
ZENITHS: dict[str, tuple[float, str, str]] = {
    NORMAL: (HORIZON, "sunrise", "sunset"),
    "civil": (96.0, "civil dawn", "civil dusk"),
    "nautical": (102.0, "nautical dawn", "nautical dusk"),
    "astronomical": (108.0, "astronomical dawn", "astronomical dusk"),
}
BY_THE_SUN: dict[str, Any] = {"option": "at", "in": [SUNRISE, SUNSET]}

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
        "Sunrise and sunset are worked out for the latitude and longitude you enter with each of them, without the "
        "internet. Two of these Functions can go by the sun of two different places.",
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
            "item_label": "Time",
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
                    "id": "latitude",
                    "type": "number",
                    "label": "Latitude",
                    "min": -90,
                    "max": 90,
                    "unit": "°",
                    "required": True,
                    "show_if": BY_THE_SUN,
                    "help": "Of the place whose sun it goes by, in degrees as a map shows it, such as 51.48. South of "
                    "the equator it has a minus. Two digits after the point are enough.",
                },
                {
                    "id": "longitude",
                    "type": "number",
                    "label": "Longitude",
                    "min": -180,
                    "max": 180,
                    "unit": "°",
                    "required": True,
                    "show_if": BY_THE_SUN,
                    "help": "In degrees, such as -0.01. West of Greenwich it has a minus: all of the Americas do.",
                },
                {
                    "id": "minutes",
                    "type": "integer",
                    "label": "Time offset",
                    "min": -720,
                    "max": 720,
                    "default": 0,
                    "unit": "min",
                    "show_if": BY_THE_SUN,
                    "help": "-30 is half an hour before it, 30 half an hour after it.",
                },
                {
                    "id": "days",
                    "type": "integer",
                    "label": "Date offset",
                    "min": -366,
                    "max": 366,
                    "default": 0,
                    "unit": "days",
                    "show_if": BY_THE_SUN,
                    "help": "Goes by the sun of another day of the year: 30 is the sunset as it is 30 days later, 182 "
                    "the one of the opposite season.",
                },
                {
                    "id": "zenith",
                    "type": "select",
                    "label": "Zenith",
                    "choices": [
                        {"value": NORMAL, "label": "90.8°: sunrise and sunset"},
                        {"value": "civil", "label": "96°: civil dawn and dusk"},
                        {"value": "nautical", "label": "102°: nautical dawn and dusk"},
                        {"value": "astronomical", "label": "108°: astronomical dawn and dusk"},
                        {"value": OWN, "label": "Another"},
                    ],
                    "default": NORMAL,
                    "required": True,
                    "show_if": BY_THE_SUN,
                    "help": "How low the sun is when it counts as risen or set: its angle from straight up, so 90 is "
                    "the horizon. A larger one is later in the evening and earlier in the morning. 90.8° is the "
                    "sunrise and sunset you know, and at 108° the sky is dark.",
                },
                {
                    "id": "zenith_angle",
                    "type": "number",
                    "label": "Zenith angle",
                    "min": 0,
                    "max": 180,
                    "default": 94,
                    "unit": "°",
                    "required": True,
                    "show_if": {"option": "zenith", "equals": OWN},
                    "help": "84 is while the sun is still up, a little above the horizon. 94 is once it's below it.",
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
# times; whether the clock was known to be right then; and what its times came from
AFTER, WAS_ONE, RIGHT, SETTINGS = "after", "was_one", "clock_right", "settings"
# A run is never on the second itself: this late is on time
ON_TIME = timedelta(seconds=10)
# What's kept is further ahead than this only when the clock was wrong
AHEAD = timedelta(hours=1)
# It looks again at least this often: the clock that counts and the one on the wall drift apart
LOOKS = 3600.0
# How far it looks for its next time: near the poles there's no sunrise for months
FURTHEST = 400
# Of how many places the sun of today is shown, to see whether the coordinates are right
PLACES = 3


class AtTime(Function):
    @classmethod
    def validate(cls, options: Any) -> None:
        if not options.days:
            raise ModuleError("Choose at least one day")
        found = [_same(one) for one in options.times if _is_whole(one)]
        if len(set(found)) < len(found):
            raise ModuleError("A time is in the list twice")

    def setup(self) -> None:
        if any(one.at != TIME and None in (one.latitude, one.longitude) for one in self.options.times):
            # Saved before each of them had its own
            raise SetupError("Enter the latitude and the longitude of each sunrise and sunset")
        self._last = ""
        # With a clock that isn't right yet: since when its times count, while what was kept before waits
        self._since: datetime | None = None
        # The clock at its last run, and what doesn't jump: they tell whether the clock was set ahead between
        self._seen: tuple[datetime, float] | None = None
        self._ahead = False
        self._days = {DAYS.index(day.capitalize()) for day in self.options.days}

    def run(self) -> None:
        now, today = datetime.now(UTC), datetime.now(system_zone()).date()
        passed = monotonic()
        if self._seen is not None:
            self._ahead = now - self._seen[0] - timedelta(seconds=passed - self._seen[1]) > ON_TIME
        self._seen = now, passed
        after = self._after(now)
        # The days around today: a time can be up to 12 hours before or after the sun's
        near = sorted(
            one for days in range(-2, 2) for one in self._on(today + timedelta(days=days)) if after < one[0] <= now
        )
        if near:
            self._came(*near[-1], now)
        when, what = self._next(now, today)
        # At midnight too: what it shows says "tomorrow", and is about the sun of that day
        midnight = moment(system_zone(), today + timedelta(days=1), START_OF_DAY)
        looks = min(LOOKS, max(1.0, (midnight - now).total_seconds()))
        sun_today = self._sun_today(today)
        if when is None:
            self.show(f"{self._last}No time to come{sun_today}")
            self.run_again(looks)
            return
        self.show(f"{self._last}Next: {_in_words(when, today)}{f' ({what})' if what else ''}{sun_today}")
        self.run_again(min((when - now).total_seconds(), looks))

    def _after(self, now: datetime) -> datetime:
        """The moment after which its times count."""
        settings = self._settings()
        try:
            after = datetime.fromisoformat(str(self.run_state.get(AFTER))).astimezone(UTC)
        except ValueError:
            after = None
        if after is None or self.run_state.get(SETTINGS) != settings:
            # Just activated, or its times are others now: nothing before now counts
            self.run_state[SETTINGS] = settings
            self._since = None
            self._keep(now, False)
            return now
        just = now - ON_TIME
        if not self._waits():
            self._since = None
        elif self._ahead:
            # Set by hand before anyone said that it's right: the time in between never was
            self._since = max(self._since or just, just)
        if self._since is not None:
            self._since = min(self._since, now)
            return self._since
        if after > now + (AHEAD if self.run_state.get(WAS_ONE) else timedelta()):
            return self._from(now)
        if not self.run_state.get(RIGHT) and (self.clock_right or self._ahead):
            # Kept by a clock that wasn't known to be right, and that may have jumped since, or has: what lies
            # between wasn't missed. One that has just come was on time
            self._keep(max(after, just), bool(self.run_state.get(WAS_ONE)) and after >= just)
            return max(after, just)
        return after

    def _settings(self) -> str:
        """What its times come from: others mean that none was missed before now."""
        return "; ".join([*(_same(one) for one in self.options.times), str(sorted(self._days))])

    def _waits(self) -> bool:
        """Whether what was kept by a right clock can't be gone by yet. It stays until the clock is right again,
        or until one of its times has come."""
        return bool(self.run_state.get(RIGHT)) and not self.clock_right

    def _from(self, now: datetime) -> datetime:
        """Count from now on, without one of its times having come."""
        if self._waits():
            self._since = now
        else:
            self._keep(now, False)
        return now

    def _keep(self, when: datetime, was_one: bool) -> None:
        self.run_state[AFTER] = when.isoformat()
        self.run_state[WAS_ONE] = was_one
        self.run_state[RIGHT] = self.clock_right

    def _came(self, when: datetime, what: str, now: datetime) -> None:
        """One of its times has come. Of several, the last: they all run the same Actions."""
        said = f"{when.astimezone(system_zone()):%H:%M}" + (f" ({what})" if what else "")
        if now - when > max(timedelta(seconds=float(self.options.missed or 0)), ON_TIME):
            # It didn't come: if the clock jumped by mistake and is set back, it still can
            self._from(now)
            self._last = f"Left out {said}: that was too long ago. "
            self.log.warning("Left out %s: that was too long ago", said)
            return
        # Before the Actions, so it's never run twice
        self._keep(when, True)
        if self.run_actions(message=what[:1].upper() + what[1:] if what else said):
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
            when = self._by_the_sun(one, day)
            if when is not None:
                found.append((when, _what(one)))
        return found

    def _by_the_sun(self, one: Any, day: date) -> datetime | None:
        """The moment one of its times is at on a day. None on a day without it."""
        place, days = (one.latitude, one.longitude, _zenith(one)), one.days or 0
        found = self.sun(day + timedelta(days=days), *place)
        when = found.rise if one.at == SUNRISE else found.set
        if when is None:
            return None
        if days:
            # As many whole days back as lie between the two noons, so that it's on this day
            when -= timedelta(days=round((found.noon - self.sun(day, *place).noon) / timedelta(days=1)))
        return when + timedelta(minutes=one.minutes or 0)

    def _sun_today(self, today: date) -> str:
        """Today's sunrise and sunset at its places, by the clock here."""
        said = []
        for latitude, longitude in dict.fromkeys(
            (one.latitude, one.longitude) for one in self.options.times if one.at != TIME
        ):
            found = self.sun(today, latitude, longitude)
            if found.rise is not None and found.set is not None:
                rise, set_ = (when.astimezone(system_zone()) for when in (found.rise, found.set))
                said.append(f"up {rise:%H:%M}, down {set_:%H:%M}")
            else:
                said.append("up all day" if found.up else "not up")
        more = "; ..." if len(said) > PLACES else ""
        return f". The sun today: {'; '.join(said[:PLACES])}{more}" if said else ""


def _is_whole(one: Any) -> bool:
    """Whether everything of one of its times is chosen: until it's activated something can be left open."""
    if one.at == TIME:
        return one.time is not None
    needed = (one.latitude, one.longitude, one.zenith, one.zenith_angle if one.zenith == OWN else 0)
    return one.at is not None and None not in needed


def _zenith(one: Any) -> float:
    return float(one.zenith_angle) if one.zenith == OWN else ZENITHS[one.zenith][0]


def _same(one: Any) -> str:
    if one.at == TIME:
        return f"{one.time}"
    return f"{one.at} {one.latitude} {one.longitude} {one.minutes or 0} {one.days or 0} {_zenith(one)}"


def _what(one: Any) -> str:
    _, rise, set_ = ZENITHS.get(one.zenith, ZENITHS[NORMAL])
    what = rise if one.at == SUNRISE else set_
    if one.zenith == OWN:
        what += f" at a zenith of {one.zenith_angle:g}°"
    minutes, days = one.minutes or 0, one.days or 0
    if minutes:
        what = f"{abs(minutes)} min {'before' if minutes < 0 else 'after'} {what}"
    if days:
        what += f", as {abs(days)} day{'s' * (abs(days) != 1)} {'earlier' if days < 0 else 'later'}"
    return what


def _in_words(when: datetime, today: date) -> str:
    local = when.astimezone(system_zone())
    if local.date() == today:
        return f"today at {local:%H:%M}"
    if local.date() == today + timedelta(days=1):
        return f"tomorrow at {local:%H:%M}"
    return f"{DAYS[local.weekday()]}, {local:%Y-%m-%d} at {local:%H:%M}"
