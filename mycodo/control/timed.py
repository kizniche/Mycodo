"""A set time at a setpoint: 60 minutes at 66 degrees, counted from when it's 66 degrees.

It's a program of one step that waits for the measurement, so what counts is the same as in a program
(``mycodo.methods.process``). At its end it waits, and what holds the measurement says what that means: its outputs
off, or going on. Nothing in it goes by the clock on the wall, except how long Mycodo was off where nothing else says
so.
"""

import secrets
import time
from collections.abc import MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mycodo import methods
from mycodo.methods import Away, Counts, Ends, Measured, MethodError, Place, Program, Record, Soak, Step
from mycodo.module import ModuleError, Reading, uptime

# Its place is asked for at one and the same moment always: its time is only what it's told
MOMENT = datetime(2000, 1, 1, tzinfo=UTC)
# This start of Mycodo. A device that's started again in it wasn't off.
RUN = secrets.token_hex(8)
# Seconds between two times that its place is saved, while nothing happens to it
SAVED_EVERY = 60.0
# Seconds in which the clock is right after a start, or it's told that it stands: until then it may go on by itself
CLOCK_COMES_WITHIN = 300.0
# What's kept: the place, when it ran last, and what was told of it
RECORD, RAN, TOLD = "record", "ran", "told"
REACHED, OVER, STANDS = "reached", "over", "stands"


@dataclass(frozen=True)
class Settings:
    # How long, in seconds, and how far from the setpoint is close enough
    seconds: float
    near: float
    away: Away = Away.WAIT
    # Seconds that Mycodo can have been off for it to go on by itself
    goes_on_within: float = 3600.0


@dataclass(frozen=True)
class Now:
    """How it stands."""

    # Seconds that are left, and whether they count now
    left: float
    counts: bool = False
    reached: bool = False
    # It was there, and is further away than that again
    away: bool = False
    over: bool = False
    # It waits since Mycodo was off, for so many seconds if that's known
    stands: bool = False
    off: float | None = None
    # What happened since it was asked last, each once: REACHED, OVER, STANDS
    news: tuple[str, ...] = ()


class Timed:
    """Where the time is, kept for a Function in a mapping that outlives it."""

    def __init__(self, kept: MutableMapping[str, Any], key: str = "time") -> None:
        self._kept, self._key = kept, key
        self._asked_at: float | None = None
        # Since when it stands without knowing for how long Mycodo was off
        self._unknown_since: float | None = None
        self._saved_at = float("-inf")
        self._saved: dict[str, Any] = {}
        found = kept.get(key)
        self._state: dict[str, Any] = dict(found) if isinstance(found, dict) else {}

    def look(self, settings: Settings, setpoint: float, reading: Reading | None, clock_right: bool) -> Now:
        """Tell it what's measured, and get how it stands."""
        now, program = time.monotonic(), _program(settings, setpoint)
        record = self._record()
        if record.waiting and Soak.of_more(record.more).of != (setpoint,):
            # It was over, and is to be at something else now. Before the look at how long Mycodo was off: a power cut
            # right after that is one like any other.
            self._begin()
        self._after_off(program, settings, clock_right)
        record = self._record()
        measured = Measured(reading.value, reading.time.timestamp()) if reading is not None else None
        passed = None if self._asked_at is None else now - self._asked_at
        place = methods.told(program, record, MOMENT, measured, passed)
        self._asked_at = now
        found = self._found(place, now)
        self._keep(place.record, clock_right, now, bool(found.news) or place.record.waiting != record.waiting)
        return found

    def more_time(self, settings: Settings, setpoint: float, seconds: float) -> None:
        """Give it so much more time, or less with a minus. One that's over goes on."""
        program = _program(settings, setpoint)
        try:
            place = methods.more_time(program, self._record(), seconds, MOMENT)
        except MethodError as error:
            raise ModuleError(str(error).replace("A step", "It").replace("this step", "it")) from None
        self._put(place.record)
        self._told(OVER, place.waiting and OVER in self._was_told())

    def start_over(self) -> None:
        self._put(self._begin())

    def resume(self, settings: Settings, setpoint: float) -> bool:
        """Go on after Mycodo was off. False when it doesn't stand."""
        if not self.stands:
            return False
        self._put(methods.resume(_program(settings, setpoint), self._record(), MOMENT).record)
        self._told(STANDS, False)
        return True

    @property
    def stands(self) -> bool:
        return Soak.of_more(self._record().more).cut

    @property
    def over(self) -> bool:
        return self._record().waiting

    def forget(self) -> None:
        """There's no set time any more: the next one begins anew."""
        if self._state:
            self._state, self._saved, self._asked_at = {}, {}, None
            self._kept.pop(self._key, None)

    def save(self, clock_right: bool) -> None:
        """Save it as it is, as whoever has it stops."""
        if self._state:
            self._keep(self._record(), clock_right, time.monotonic(), True)

    # What it's kept as

    def _record(self) -> Record:
        found = self._state.get(RECORD)
        return Record.from_plain(found) if isinstance(found, dict) else self._begin()

    def _begin(self) -> Record:
        self._state = {key: value for key, value in self._state.items() if key == RAN}
        record = methods.begin(MOMENT)
        self._state[RECORD] = record.plain()
        # With the next look, not in a minute
        self._saved_at = float("-inf")
        return record

    def _put(self, record: Record) -> None:
        """What a user did with it. How long Mycodo was off before is of no matter from then on, unless that's still
        to be found out. It's kept with when that was: the power can go right after it."""
        self._state[RECORD] = record.plain()
        if not Soak.of_more(record.more).asks:
            self._state[RAN] = _ran(False)
        self._kept[self._key] = dict(self._state)
        # The next look keeps it again, as that knows whether the clock is right
        self._saved_at = float("-inf")

    def _keep(self, record: Record, clock_right: bool, now: float, at_once: bool) -> None:
        self._state[RECORD] = record.plain()
        if not Soak.of_more(record.more).asks:
            # Until it's known how long Mycodo was off, it's when it ran before that
            self._state[RAN] = _ran(clock_right)
        if at_once or now - self._saved_at >= SAVED_EVERY:
            self._kept[self._key] = dict(self._state)
            self._saved_at = now

    def _after_off(self, program: Program, settings: Settings, clock_right: bool) -> None:
        """After Mycodo was off for a short while it goes on, and after a longer one it stands until somebody says so.
        How long it was is known by the time the computer is on, and otherwise by the clock, once that's right."""
        ran, record = self._state.get(RAN), self._record()
        soak = Soak.of_more(record.more)
        if not isinstance(ran, dict) or record.waiting or (ran.get("run") == RUN and not soak.asks):
            return
        if soak.cut and not soak.asks:
            return
        off, at = uptime.since(ran.get("up")), _moment(ran.get("at")) if ran.get("right") is True else None
        if off is None and at is not None and clock_right:
            off = max((datetime.now(UTC) - at).total_seconds(), 0.0)
        asks = off is None and at is not None
        if asks and soak.asks:
            return
        if off is not None and off < settings.goes_on_within:
            record = methods.go_on(record)
        else:
            record = methods.cut(program, record, MOMENT, off, asks=asks).record
        self._state[RECORD] = record.plain()

    # What there is to say of it

    def _found(self, place: Place, now: float) -> Now:
        soak, news = Soak.of_more(place.record.more), []
        if not soak.asks:
            self._unknown_since = None
        elif self._unknown_since is None:
            self._unknown_since = now
        known = self._unknown_since is None or now - self._unknown_since >= CLOCK_COMES_WITHIN
        states = ((REACHED, soak.reached), (OVER, place.waiting), (STANDS, soak.cut and known))
        for what, is_so in states:
            if is_so and self._told(what, True):
                news.append(what)
        if not soak.reached:
            # Another setpoint, or it starts over: that's to be reached again
            self._told(REACHED, False)
        if not soak.cut:
            self._told(STANDS, False)
        if not place.waiting:
            self._told(OVER, False)
        return Now(
            left=0.0 if place.waiting else place.left or 0.0,
            counts=place.counting,
            reached=soak.reached,
            away=place.away,
            over=place.waiting,
            stands=soak.cut,
            off=soak.off,
            news=tuple(news),
        )

    def _was_told(self) -> list[str]:
        return list(self._state.get(TOLD) or [])

    def _told(self, what: str, is_so: bool) -> bool:
        """Note that something was told, or can be again. Returns whether that's new."""
        told = self._was_told()
        if (what in told) == is_so:
            return False
        self._state[TOLD] = [*told, what] if is_so else [one for one in told if one != what]
        return True


def _ran(clock_right: bool) -> dict[str, Any]:
    """When it ran last, which is now."""
    return {"run": RUN, "up": uptime.now().plain(), "at": datetime.now(UTC).isoformat(), "right": clock_right}


def _program(settings: Settings, setpoint: float) -> Program:
    step = Step("time", length=settings.seconds, value=setpoint, ends=Ends.USER, counts=Counts.NEAR, near=settings.near)
    # What its values are is of no matter here, only that they are something measured
    return Program(kind="setpoint", steps=(step,), away=settings.away)


def _moment(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if isinstance(text, str) else None
    except ValueError:
        return None
