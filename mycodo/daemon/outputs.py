"""Running one Output: switching its channels, with what Mycodo does for every output alike.

An Output's module only switches hardware: ``set(channel, state, amount, duration)``. Everything
else is done here, once, whatever the module:

- What a channel is set to when its device starts and stops. What it should be at in between, when
  several want something of it, is decided in sharing.py.
- "On for N seconds": a timer of its own per channel on the loop's clock, which never jumps. An off
  that fails when its time comes is tried again until it works.
- Limits for whoever asks: a shortest time on, a shortest time off, a longest time on.
- A hold: a user keeps a channel off (or on) until they release it, and nothing else switches it.
- What the hardware reports, where a module can read it back, kept apart from what was asked.
- The record: a channel's state is stored when it changes, with what changed it in the device's log.

Channels that are never on together are the daemon's to check: it knows every device's channels.

A module that isn't Mycodo's own runs in a process that can end at any moment. What its channels are at
isn't known then, though what they should be at is. So the module is started again, and each channel is
set to that: what should be off first, and soon. What should be on waits longer each time the process
ends, so a module that ends whenever it switches something on doesn't switch it again and again.
"""

import asyncio
import contextlib
import logging
import math
from collections.abc import Awaitable, Callable, Iterable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from mycodo.daemon.calling import Calls, Ended
from mycodo.daemon.context import DeviceContext
from mycodo.daemon.runner import (
    ERROR,
    RETRY_INTERVAL,
    SETUP_TIMEOUT,
    STOP_TIMEOUT,
    Runner,
    Status,
    in_words,
    reason,
)
from mycodo.daemon.turns import Turns
from mycodo.module import ModuleError
from mycodo.registry import LoadedModule
from mycodo.services import DeviceInfo
from mycodo.services.devices import LIMIT_MAX, STATE_MEASUREMENTS, channel_label

# Seconds a module's set() and get() may take
SWITCH_TIMEOUT = 15.0
# Seconds between looks at what the hardware reports, for a module that can read it back
CHECK_INTERVAL = 30.0
# The least of them, where an option of the module says how many
LOOK_LEAST = 1.0
# What's recorded for a channel whose state isn't known: after Mycodo ended without switching it
UNKNOWN = -1.0
ON, OFF = "on", "off"
# What switches a channel when nobody asks
STARTUP, SHUTDOWN, TIMER, LONGEST, OUTSIDE = "startup", "shutdown", "its timer", "its longest time on", "outside Mycodo"
DOSE_OVER = "the end of its amount"
# A channel's setting that nothing is switched, and what's said of one that was left so when it started
KEEP, LEFT = "keep", f"{STARTUP} (left as it was)"
# What switched one that switches others, when one of those was switched by itself
MEMBERS = "its outputs"
# What switches a channel off whose switching on failed: it can be on all the same
NOT_KNOWN = "Mycodo, since it wasn't known to be off"
# What asked, for a request that doesn't say
ASKED = "a request that didn't say who"
# The saved state a hold is kept in, so a channel held for maintenance is still held after a restart
HOLD_KEY = "hold:"
# The saved state of when a channel goes off by itself, for one that a start of Mycodo leaves as it is: nothing else
# would end it then
ENDS_KEY = "ends:"
# Seconds an Output started again while the daemon runs may take to be set up and still carry on
# as it was. Later, how long it was out of Mycodo's hands is as good as not known: it starts as
# it's set to start.
RESUME_WITHIN = 30.0
# Seconds before an off that failed is tried again: twice as long after each try, up to the most
OFF_AGAIN, OFF_AGAIN_MOST = 1.0, 30.0
# Seconds between tries to switch on a channel that starts as on, while one it's never on together
# with is only just off, or isn't known to be. After one that failed, as for an off.
START_AGAIN = 1.0
# Seconds an Output whose module's process has ended has to be set up once more when Mycodo stops
LAST_START = 20.0
# Option types that say what a module drives: a changed one is other hardware, which starts as
# it's set to start, not as the hardware before it was
HARDWARE_OPTIONS = frozenset({"gpio_pin", "i2c", "spi", "uart", "bluetooth"})


class Refused(ModuleError):
    """A channel that isn't switched, with why: it's held, a limit isn't over, or something it's
    never on together with is on, or may be.

    ``passes``: what's in the way can be over in a moment, with nobody switching anything.
    ``wait``: the seconds until it is, where that's known.
    ``about``: the message without those seconds in it: the same each time it's refused for this.
    """

    def __init__(self, message: str, passes: bool = False, wait: float | None = None, about: str = "") -> None:
        super().__init__(message)
        self.passes, self.wait, self.about = passes, wait, about or message


class NotSwitched(Refused):
    """An Output that switches others isn't what was asked, since some of them couldn't be switched.

    ``rest_done``: those that couldn't be switched before are now, and others aren't what was asked any more.
    """

    def __init__(self, message: str, wait: float | None = None, rest_done: bool = False) -> None:
        super().__init__(message, wait=wait)
        self.rest_done = rest_done


class NotRunning(ModuleError):
    """The Output isn't set up, or is stopping: nothing can be switched."""


class NotKnown(NotRunning):
    """The module's process ended: it isn't known what a channel is at. It's set again once it runs."""


@dataclass
class ChannelState:
    """One channel of a running Output: what it's set to, since when, by what."""

    id: str
    device_id: str
    number: int
    # What it's called where it's said: the device's name, and the channel's where there are several
    label: str
    type: str
    settings: dict[str, Any]
    # The measurement its state is recorded in, where that's recorded
    measurement_id: str | None = None
    # An amount that's given once, such as a volume: it isn't given again when the Output is started again
    dose: bool = False
    # None until it's been set: not known
    on: bool | None = None
    # A PWM channel's duty cycle, or an amount channel's amount
    amount: float | None = None
    since: datetime | None = None
    # When it goes off by itself
    until: datetime | None = None
    # What set it
    by: str = ""
    hold: str | None = None
    hold_by: str = ""
    # What the hardware says, where it can be asked: True, False, a duty cycle, or None
    reported: bool | float | None = None
    # A switch that failed, or hardware that reports something else than was asked
    problem: str = ""
    # By the loop's clock: when it last went on and off, the duty cycle it had while on
    on_at: float | None = None
    off_at: float | None = None
    # When it was last set off from anything but off: also from not known, as when Mycodo starts. What
    # it's never on together with waits from then.
    last_on_at: float | None = None
    last_amount: float = 100.0
    # Its last switch failed: it may have been done or not, so it isn't known what the channel is at
    unsure: bool = False
    # On, and setting it to something else failed: it can be at that all the same
    unsure_how: bool = False
    # Its module's process ended since it was set: it isn't known what it's at, only what it should be at
    lost: bool = False
    # Left as it was when its Output started: there's nothing to set it to. What it's at isn't known until the
    # hardware says so, or something switches it
    left: bool = False
    # Held off or overridden to off as it stops: it's off then, whatever it's set to stop as
    stays_off: bool = False
    # How many times switching it off has failed: tried again until it works
    overdue: int = 0
    # Of one that's to carry on from this: a user switched it off since, and was told it's off when it starts
    asked_off: bool = False
    # The time of its last recorded state
    recorded_at: datetime | None = None
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)
    # Changed by every new timer and every timer that's ended: a timer that ran out while the channel
    # was switched meanwhile sees it isn't the channel's any more, and does nothing
    timer_number: int = 0
    # Of an Output that switches others: what it's at follows from them, and whether some of them are at
    # something else, or it isn't known what at
    follows: bool = False
    partly: bool = False
    # Of the same: one of them that's on goes off by itself soon, at an end from before Mycodo was started again
    ending: bool = False
    # Of the same: at least one of them is on, though this one may count as off
    lingers: bool = False
    # What the timer is for: its own time, the longest time on, a deferred off
    timer_by: str = ""
    # True from the moment it's asked to go on until its module has done it or failed: for channels
    # that are never on together, which are checked meanwhile
    going_on: bool = False

    @property
    def state(self) -> str:
        if self.lost:
            return "unknown"
        if self.on:
            return ON
        # Off, and its last switch failed: it can have gone on, and only the answer was lost
        return "unknown" if self.on is None or self.unsure else OFF

    @property
    def may_be_on(self) -> bool | None:
        """For what it's never on together with: whether it's on, or about to be, or None when that
        isn't known. What the hardware reports counts too: a relay that didn't go off is on."""
        if self.on or self.going_on or self.lingers or (self.reported is not None and float(self.reported) > 0.5):
            return True
        return None if self.on is None or self.unsure or self.partly else False

    @property
    def off_waits(self) -> bool:
        """On, and switched off already: only its shortest time on isn't over."""
        return bool(self.on) and self.timer_by not in ("", TIMER, LONGEST)

    def value(self) -> float:
        """What's recorded: 1 or 0, the duty cycle, also inverted where that's set, or the amount."""
        if self.state == "unknown":
            return UNKNOWN
        if self.type == "on_off":
            return 1.0 if self.on else 0.0
        amount = float(self.amount or 0.0) if self.on else 0.0
        return 100.0 - amount if self.type == "pwm" and self.settings.get("record_inverted") else amount

    def as_dict(self) -> dict[str, Any]:
        return {
            "channel": self.id,
            "device": self.device_id,
            "number": self.number,
            "label": self.label,
            # on_off, pwm or amount. Not "type": that's what an event is
            "kind": self.type,
            "state": self.state,
            "amount": self.amount if self.on else (0.0 if self.type == "pwm" and self.on is False else None),
            "since": self.since.isoformat() if self.since else None,
            "until": self.until.isoformat() if self.until else None,
            "by": self.by,
            "hold": self.hold,
            "hold_by": self.hold_by,
            "overdue": self.overdue > 0,
            "partly": self.partly,
            "reported": self.reported,
            "problem": self.problem,
        }


@dataclass(frozen=True)
class Step:
    """What a channel is switched to, for ``follow()``."""

    on: bool
    amount: float | None = None
    # Seconds, then it goes off by itself
    duration: float | None = None
    by: str = ""
    # Tried before, and it failed: what's wrong was said then
    again: bool = False
    # A hold ends with it
    release: bool = False
    # Called in the channel's turn, once it's done
    done: Callable[[ChannelState], None] | None = None


@dataclass(frozen=True)
class Resume:
    """What an Output that's started again carries on from: its channels as they were, by number, and
    when the one before it stopped, by the loop's clock."""

    channels: Mapping[int, ChannelState]
    stopped_at: float


class OutputRunner(Runner):
    """An Output: its channels are switched when asked, and by their own timers."""

    def __init__(
        self,
        module: LoadedModule,
        context: DeviceContext,
        on_change: Callable[[str, Status], None] | None = None,
        on_channel: Callable[[ChannelState], None] | None = None,
        blocked: Callable[[ChannelState], Refused | None] | None = None,
        resume: "Resume | None" = None,
        not_known: bool = False,
        starts_off: Callable[[str, bool, bool], str | None] | None = None,
        wants_off: Callable[[str, bool], str | None] | None = None,
        kept_off: Callable[[str], str | None] | None = None,
        stays_off: Callable[[str], bool] | None = None,
        ends_with: Callable[[str], float | None] | None = None,
        on_longest: Callable[[str, bool], None] | None = None,
        setup_timeout: float = SETUP_TIMEOUT,
        stop_timeout: float = STOP_TIMEOUT,
        retry_interval: float = RETRY_INTERVAL,
        check_interval: float = CHECK_INTERVAL,
        calls: Calls | None = None,
    ) -> None:
        """
        :param on_channel: told a channel's state whenever something of it changes
        :param blocked: says why a channel can't go on now, when something it's never on together with
            keeps it off: the daemon's, which knows every device's channels
        :param resume: for an Output started again while the daemon runs (its module's settings
            changed, what it drives didn't): its channels as they were a moment ago, which it
            carries on as, timers and holds too. Never when Mycodo starts: then every channel
            starts as it's set to start.
        :param not_known: True when it was stopped before and couldn't be set to what it stops as: what a
            channel is at isn't known until it's set
        :param starts_off: says for a channel's ID what wants it off now, whatever it was at or is set
            to start as, or None
        :param wants_off: the same once its module's process has ended, for a channel that was on
        :param kept_off: says for a channel's ID what keeps it from starting as on, when it doesn't carry on as it
            was, or None
        :param stays_off: whether a user keeps a channel off by its ID, other than by a hold on itself: it isn't
            switched on when it stops
        :param ends_with: when an Output that switches a channel goes off by itself, and the channel with it, by the
            loop's clock, or None
        :param on_longest: told a channel's ID when its longest time on is over, and once more when it's
            off only later: then with True
        """
        super().__init__(module, context, on_change, setup_timeout, stop_timeout, calls)
        self._on_channel, self._blocked = on_channel, blocked
        self._resume = resume
        self._starts_off, self._wants_off, self._on_longest = starts_off, wants_off, on_longest
        self._kept_off, self._stays_off, self._ends_with = kept_off, stays_off, ends_with
        self._retry_interval, self._check_interval = retry_interval, check_interval
        self._closing = False
        # Channels that couldn't be set to what they stop as
        self.unset: list[int] = []
        # When it was asked to stop, by the loop's clock, and its channels then when it was stopped
        # to be started again at once
        self.stopped_at: float | None = None
        self.kept: Resume | None = None
        # True once every channel was set to what it starts as
        self._started = False
        # How many times it was set up to have its channels set
        self.starts = 0
        # When each channel goes off, as it was last saved, by the loop's clock and by what. And what was saved of
        # one before it started, while it isn't known what time it is
        self._noted: dict[int, tuple[float, str]] = {}
        self._unclear: dict[int, dict[str, Any]] = {}
        # Whether Mycodo stops, and this one in a moment
        self.stops = False
        # Since when one was on that was left as it was, by the loop's clock
        self._on_since: dict[int, float] = {}
        # Set while its module's process has ended and there isn't another, and set when a channel has to
        # go off now, though the next process isn't due yet
        self._gone, self._wake = asyncio.Event(), asyncio.Event()
        # The channels that did so since a start worked: each does it once, however often it's asked off
        self._woke: set[int] = set()
        # The channels whose dose was given, or may have been, by this start
        self._given: set[int] = set()
        # Until when nothing is switched on after the process ended several times, by the loop's clock
        self._ons_at = 0.0
        context.bus.keeps_pins = self._calls.can_end
        self._timed: set[asyncio.Task[None]] = set()
        # Switches under way, each until it's done
        self._under_way: set[asyncio.Task[ChannelState]] = set()
        # Whether the module can say what the hardware is at
        self._reads = "get" in module.methods
        # Several channels are switched at the same time only by a module that can: an async def one
        self._turns = Turns(self._calls.is_async("set") and (not self._reads or self._calls.is_async("get")))
        self.channels: dict[int, ChannelState] = {}
        self._describe(self.device)
        for channel in self.channels.values():
            channel.unsure = not_known

    def _describe(self, device: DeviceInfo) -> None:
        """Each channel's name, settings and where it's recorded, as the device has them now."""
        for channel in device.channels:
            kind = STATE_MEASUREMENTS.get(channel.type, ("",))[0]
            recorded = next(
                (
                    one.id
                    for one in device.measurements
                    if one.channel == channel.number and one.kind == kind and one.enabled
                ),
                None,
            )
            label = channel_label(device.name, len(device.channels), channel.name, channel.number)
            dose = channel.type == "amount" and not self._is_a_level(channel.number)
            known = self.channels.get(channel.number)
            if known is None:
                self.channels[channel.number] = ChannelState(
                    id=channel.id,
                    device_id=device.id,
                    number=channel.number,
                    label=label,
                    type=channel.type,
                    settings=dict(channel.settings or {}),
                    measurement_id=recorded,
                    dose=dose,
                )
            else:
                known.label, known.settings, known.measurement_id = label, dict(channel.settings or {}), recorded

    def _is_a_level(self, number: int) -> bool:
        """Whether an amount is one that's set again, as its module declares: itself, or by an option."""
        level = next(
            (one.get("level", False) for one in self._module.declaration["channels"] if one["channel"] == number), False
        )
        if not isinstance(level, str):
            return bool(level)
        for options in (self._context.channels[number].options, self._context.options):
            if hasattr(options, level):
                return bool(getattr(options, level))
        return False

    def _tasks(self) -> set[asyncio.Task[Any]]:
        return super()._tasks() | set(self._timed)

    def _turn_for_a_command(self) -> contextlib.AbstractAsyncContextManager[Any]:
        # With nothing being switched meanwhile
        return self._turns.turn()

    def start(self) -> None:
        """Set the module up and each channel to what it starts as, in the background. Returns at once."""
        if self._task is None and not self._stopped:
            self._task = asyncio.create_task(self._run(), name=f"device-{self.device.id}")

    async def _run(self) -> None:
        while not self._stopped:
            await self._begin()
            if self._stopped or not await self._watch():
                return

    async def _begin(self) -> None:
        """Set the module up, and each channel to what it should be at: tried until it works."""
        loop = asyncio.get_running_loop()
        wait = self._calls.rest()
        while not self._stopped:
            await self._wait(wait)
            async with self._turns.turn():
                rest = self._calls.rest()
                try:
                    self._wake.clear()
                    self._ons_at = loop.time() + rest if rest > 0 else 0.0
                    self._calls.hurry()
                    try:
                        if await self._calls.begin():
                            self._ready = False
                    finally:
                        # Not before: only here it's sure that the last process's end was told
                        self._gone.clear()
                    await self._set_up()
                    if self._stopped:
                        return
                    # Before its channels are set: once the last one is, who asks for them looks at this
                    self.starts += 1
                    await self._set_channels(ons=rest <= 0)
                    if self._gone.is_set():
                        raise Ended(self.status.message)
                    self._started, self._resume = True, None
                    self._woke.clear()
                    for channel in self.channels.values():
                        self._note_end(channel)
                    self._all_right()
                    return
                except Exception as error:
                    wait = await self._not_begun(error)

    async def _not_begun(self, error: Exception) -> float:
        """Returns the seconds until it's tried again."""
        if not self._gone.is_set():
            self._failed(error)
        if not self._started:
            # From the beginning next time: what setup() opened may be what failed
            self._carry_on_what_was_given()
            for channel in self.channels.values():
                self._no_timer(channel)
            await self._tear_down()
        if not self._gone.is_set() and not isinstance(error, Ended):
            return max(self._retry_interval, self._calls.rest())
        if self._resume is not None:
            # What its channels should be at was known all along: that isn't too long ago to carry on
            self._resume = replace(self._resume, stopped_at=asyncio.get_running_loop().time())
        return self._calls.rest()

    def _carry_on_what_was_given(self) -> None:
        """A dose isn't given again because the start it was given in didn't work: the next one, also of
        another runner, carries on from it."""
        given = {number: self._as_left(self.channels[number]) for number in self._given}
        self._given.clear()
        if given:
            before = self._resume or Resume({}, asyncio.get_running_loop().time())
            self._resume = replace(before, channels={**before.channels, **given})

    def _as_left(self, channel: ChannelState) -> ChannelState:
        """A channel for the next one to carry on from."""
        was = replace(channel, timer=None)
        if channel.on is None and channel.number in self._given:
            # Nobody knows whether it was given: it's ended
            was = replace(was, on=True, unsure=True, lost=True, overdue=1, timer_by=STARTUP)
        return was

    async def _wait(self, seconds: float) -> None:
        """Wait before it's tried again. Not for long while a channel should be off."""
        if self._calls.can_end and seconds > OFF_AGAIN_MOST:
            if self._started:
                offs = any(self._goes_off(one) for one in self.channels.values() if not self._is_left(one))
            else:
                offs = any(not on for on, _, _ in self._how_to_start())
            if offs:
                seconds = OFF_AGAIN_MOST
        if seconds > 0:
            self._next_try(seconds)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(seconds):
                    await self._wake.wait()
            self._next_try(None)

    async def _watch(self) -> bool:
        """See to it that it goes on as it should. Returns whether its module's process ended: False when
        there's nothing to watch."""
        loop = asyncio.get_running_loop()
        every = self._looks_every()
        look_at = loop.time() + every
        while not self._stopped and (self._reads or self._calls.can_end):
            wait = min(look_at, self._ons_at or math.inf) - loop.time()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(max(wait, 0.0) if wait < math.inf else None):
                    await self._gone.wait()
            if self._gone.is_set():
                return True
            if self._ons_at and loop.time() >= self._ons_at:
                self._ons_at = 0.0
                await self._switch_the_others_on()
            if loop.time() >= look_at:
                await self._look_at_each()
                look_at = loop.time() + every
        return False

    def _looks_every(self) -> float:
        """Seconds between looks at what the hardware is at. Endless for a module that can't say, or isn't to."""
        option = self._module.declaration.get("look_every")
        if not self._reads or option is None:
            return self._check_interval if self._reads else math.inf
        every = getattr(self._context.options, option, None)
        if every is None:
            # Emptied: as if it had never been filled in
            every = next(one.get("default") for one in self._module.options if one["id"] == option) or 0.0
        return max(every, LOOK_LEAST) if every > 0 else math.inf

    async def _look_at_each(self) -> None:
        for channel in self.channels.values():
            # A turn for each: an off whose time comes meanwhile waits for one look, not for all
            async with self._turns.turn(channel.number):
                if self._stopped or self._closing or self._gone.is_set():
                    return
                try:
                    await self._look(channel)
                except Exception as error:
                    self._context.log.warning("%scouldn't be asked what it's at: %s", _in_log(channel), reason(error))

    # Its module's process ended

    def ended(self, why: str, called: bool) -> None:
        if self._stopped or self._closing or self._gone.is_set():
            return
        self._ready = False
        self._gone.set()
        # When the next is started isn't said with it: that can be sooner, for an off
        self._failed(ModuleError(why))
        for channel in self.channels.values():
            if channel.on is None:
                continue
            known = channel.state != "unknown"
            channel.lost = channel.unsure = True
            channel.unsure_how, channel.reported = bool(channel.on), None
            channel.problem = "It isn't known what it's at: its module's process ended"
            if channel.overdue and channel.timer is not None:
                # The next process is what switches it off, not this try
                channel.timer.cancel()
                channel.timer = None
                channel.timer_number += 1
            if known and self._started:
                self._record(channel)
            self._tell(channel)

    @property
    def _is_gone(self) -> bool:
        """Whether its module is started again when it can be: what should be off then is taken note of."""
        return self._calls.can_end and not (self._ready and self._calls.is_there)

    def _off_when_back(self, channel: ChannelState, by: str, force: bool = False) -> NotKnown:
        """Take note of an off that can't be done now. Returns what whoever asked for it is told."""
        if channel.hold is not None and not force:
            raise Refused(f"{channel.label} is held {channel.hold} by {channel.hold_by or 'a user'}: release it first")
        if channel.on and not channel.overdue or self._started and self._is_left(channel):
            shortest = channel.settings.get("min_on") or 0.0
            left = channel.on_at + shortest - asyncio.get_running_loop().time() if channel.on_at is not None else 0.0
            if left > 0 and not force:
                self._off_later(channel, left, f"{by or 'a request'}, once its shortest time on was over", True)
            else:
                self._no_timer(channel)
                channel.overdue, channel.timer_by = 1, by
                self._start_soon(channel)
            self._tell(channel)
        if channel.type == "amount" and not self._started:
            # Nothing else keeps an off of an amount (sharing.py): the start that works does it
            before = self._resume or Resume({}, asyncio.get_running_loop().time())
            was = before.channels.get(channel.number)
            if was is None or was.on is None:
                # It was never set, and would start as it's set to. What it's at isn't known until the off works.
                off = replace(channel, timer=None, on=False, unsure=True, overdue=1, timer_by=by)
                self._resume = replace(before, channels={**before.channels, channel.number: off})
            elif was.on and channel.on:
                was.until, was.timer_by, was.overdue = channel.until, channel.timer_by, channel.overdue
            elif was.on:
                was.overdue, was.timer_by = 1, by
        return NotKnown(
            f"{channel.label} can't be switched off now, and is as soon as its module runs again: {self.status.message}"
        )

    def _start_soon(self, channel: ChannelState) -> None:
        """Don't wait for the next try to start: a channel has to go off."""
        if channel.number not in self._woke:
            self._woke.add(channel.number)
            self._wake.set()

    def _keep_an_off(
        self,
        number: int,
        state: str | None,
        amount: float | None,
        duration: float | None,
        by: str,
        force: bool,
        taken: Callable[[ChannelState], None] | None,
    ) -> None:
        """An off that's asked for while the module's process is gone, or starting: it's kept, and NotKnown is
        raised. At once and not in the channel's turn, since starting can take long. Nothing is switched then."""
        if not self._is_gone or self._stopped or self._closing or duration is not None:
            return
        channel = self._channel(number)
        if self._wanted(channel, state, amount)[0]:
            return
        later = self._off_when_back(channel, by, force)
        if taken is not None:
            taken(channel)
        if channel.on is None:
            # It hasn't started yet, and starts as off now
            self._start_soon(channel)
        raise later

    def _goes_off(self, channel: ChannelState) -> bool:
        """Whether a channel that isn't known since the process ended should be off now."""
        if not channel.on or _should_be_off(channel) or channel.hold == OFF:
            return True
        by = self._wants_off(channel.id, channel.hold == ON) if self._wants_off is not None else None
        if by is None:
            return False
        if channel.hold == ON:
            self._release(channel)
        self._no_timer(channel)
        channel.overdue, channel.timer_by = 1, by
        return True

    @staticmethod
    def _is_left(channel: ChannelState) -> bool:
        """Whether a channel was left as it is, and it isn't known yet what that is. Not one that should be off:
        that's still to be done, also when the hardware says meanwhile that it's on."""
        return channel.on is None and channel.left and channel.hold != OFF and not channel.overdue

    def _waits(self, channel: ChannelState) -> bool:
        """Whether a channel is still to be set after its module was started again. A dose isn't given
        again, because it isn't known whether it was: only an off is done."""
        if channel.on is None:
            return not self._is_left(channel)
        given = channel.dose and channel.on and not (_should_be_off(channel) or channel.hold == OFF)
        return channel.lost and not given

    async def _set_channels(self, ons: bool) -> None:
        """Set each channel once the module is set up: what should be off first.

        :param ons: False to switch nothing on yet
        """
        if not self._started:
            resume = self._resume
            for on, channel, start in sorted(self._how_to_start(), key=lambda one: one[0]):
                if self._gone.is_set():
                    # At the channel before: this one isn't asked, so what it's at isn't in doubt
                    raise Ended(self.status.message)
                if ons or not on:
                    await start()
                elif resume is not None and (was := resume.channels.get(channel.number)) is not None and was.on:
                    self._still_to_carry_on(channel, was)
            return
        for channel in sorted(self.channels.values(), key=lambda one: not self._goes_off(one)):
            if self._waits(channel) and (ons or self._goes_off(channel)):
                await self._set_again(channel)

    async def _set_again(self, channel: ChannelState) -> None:
        """Set a channel to what it should be at. When that fails, its own timer or who asks for it tries it
        again. Raises only when the process has ended again."""
        try:
            if not self._goes_off(channel):
                await self._carry_on(channel, replace(channel, timer=None))
                return
            by = channel.timer_by or (channel.hold_by if channel.hold == OFF else "") or channel.by
            if by == LONGEST and channel.hold == ON:
                self._release(channel)
            await self._switched(channel, False, self._amount_for(channel, False, None), None, by, force=True)
        except Exception:
            if self._gone.is_set():
                raise

    async def _switch_the_others_on(self) -> None:
        """What wasn't switched on since the process ended, now that it can be."""
        for channel in self.channels.values():
            async with self._turns.turn(channel.number):
                if self._stopped or self._closing or self._gone.is_set():
                    return
                if channel.on is not None and self._waits(channel):
                    with contextlib.suppress(Exception):
                        await self._set_again(channel)
                elif channel.on is None and not channel.left:
                    start = next(start for _, _, start in self._how_to_start(channel.number))
                    # What went wrong is the channel's problem, and in the log
                    with contextlib.suppress(Exception):
                        await start()
        if not self._gone.is_set():
            self._all_right()

    # What it starts as

    def _how_to_start(self, only: int | None = None) -> list[tuple[bool, ChannelState, Callable[[], Awaitable[None]]]]:
        """For each channel whether it starts as on, the channel, and what does it."""
        # Kept until a start worked: when one fails, the next still knows how the channels were
        resume = self._resume
        if resume is not None:
            gone = asyncio.get_running_loop().time() - resume.stopped_at
            # A channel that should be off by now is switched off, however long it took, and one whose off
            # waits for its shortest time on is once that's over. And a dose was given, or is over, however
            # long ago: what it's set to start as is for Mycodo's start.
            kept = {
                number: was
                for number, was in resume.channels.items()
                if _should_be_off(was)
                or was.off_waits
                or was.asked_off
                or (was.on is not None and number in self.channels and self.channels[number].dose)
            }
            if gone > RESUME_WITHIN and len(kept) < len(resume.channels):
                self._context.log.warning(
                    "Started again %s after it stopped, which is too long to carry on as it was: each "
                    "channel that was to stay on or off starts as it's set to start",
                    in_words(gone),
                )
                self._resume = resume = Resume(kept, resume.stopped_at)
        return [
            self._how_it_starts(channel, resume.channels.get(channel.number) if resume is not None else None)
            for channel in self.channels.values()
            if only is None or channel.number == only
        ]

    def _how_it_starts(
        self, channel: ChannelState, was: ChannelState | None
    ) -> tuple[bool, ChannelState, Callable[[], Awaitable[None]]]:
        saved = self._context.state
        # Nothing of a start that failed
        channel.hold, channel.hold_by, channel.left = None, "", False
        held_on = was is not None and was.hold == ON
        off_by = self._starts_off(channel.id, held_on, self._calls.can_end) if self._starts_off is not None else None
        if off_by is not None and held_on:
            saved.pop(HOLD_KEY + channel.id, None)
        if was is not None and was.on and was.hold == OFF and not was.overdue:
            # Held off and not off yet: that's done, whatever else it was at
            was = replace(was, until=datetime.now(UTC), timer_by=was.hold_by)
        if off_by is not None and was is not None and was.on:
            # Something that wants it off came while it was started again
            was = replace(was, until=datetime.now(UTC), timer_by=off_by, hold=None if was.hold == ON else was.hold)
        if was is not None and was.on is not None:
            as_it_was = was
            # Nothing is switched on for a dose: it was given
            on = bool(was.on) and not channel.dose and not _should_be_off(was)
            return on, channel, lambda: self._carry_on(channel, as_it_was)

        async def off(by: str) -> None:
            await self._switched(channel, False, self._amount_for(channel, False, None), None, by, force=True)

        held = saved.get(HOLD_KEY + channel.id)
        if isinstance(held, Mapping) and held.get("hold") == OFF:
            # Held off when the Output stopped: still held off, which is safe whatever happened since
            held_by = str(held.get("by", ""))

            async def held_off() -> None:
                await off(f"{STARTUP} (held by {held_by})")
                channel.hold, channel.hold_by = OFF, held_by
                self._tell(channel)

            return False, channel, held_off
        if isinstance(held, Mapping):
            # Held on: not brought back. How long the system was off isn't known, and switching
            # something on because it was on then can be dangerous. It starts as it's set to.
            saved.pop(HOLD_KEY + channel.id, None)
            self._context.log.warning(
                "%swas held on by %s when it stopped: it starts as it's set to start, not held",
                _in_log(channel),
                held.get("by", "a user"),
            )
        if off_by is None and self._kept_off is not None:
            off_by = self._kept_off(channel.id)
        if off_by is None and was is not None and was.left and was.overdue:
            # Left as it was, and its off was still being tried
            off_by = was.timer_by
        if off_by is not None:
            wanted_by = off_by
            return False, channel, lambda: off(wanted_by)
        wanted = channel.settings.get("default", OFF)
        if wanted == KEEP or (was is not None and was.left):
            kept = saved.get(ENDS_KEY + channel.id)
            if isinstance(kept, dict) and self._left_of(kept) <= 0:
                # Its time was over while Mycodo didn't run
                ended_by = str(kept.get("by", TIMER))
                return False, channel, lambda: off(ended_by)
            return False, channel, lambda: self._leave_it(channel, was, kept if isinstance(kept, dict) else None)
        if isinstance(wanted, int | float) and not isinstance(wanted, bool):
            on, amount = wanted > 0, float(wanted)
        else:
            on, amount = wanted == ON, None

        async def as_set() -> None:
            if on and channel.dose:
                # From now it may have been given
                self._given.add(channel.number)
            try:
                await self._switched(channel, on, self._amount_for(channel, on, amount), None, STARTUP, force=True)
            except Refused as error:
                # Something it's never on together with is on already, or not known to be off. When Mycodo
                # starts, nothing is known until each Output has set its channels. Off now, so the other
                # can know this one is, and on as soon as it can be (sharing.py).
                self._given.discard(channel.number)
                self._context.log.warning("%s", error)
                await off(STARTUP)

        return on, channel, as_set

    # When it goes off, over a restart

    def _left_of(self, kept: dict[str, Any]) -> float:
        """The seconds left of a time that was saved. All of them while it isn't known what time it is."""
        lasts = kept.get("lasts")
        if not isinstance(lasts, int | float):
            return 0.0
        return (left_of(kept) or 0.0) if self._context.clock_right else float(lasts)

    def _goes_on_ending(self, channel: ChannelState, kept: dict[str, Any]) -> None:
        """It goes off when it would have if Mycodo had gone on running."""
        by, left = str(kept.get("by", TIMER)), max(self._left_of(kept), 0.0)
        self._off_later(channel, left, by, by not in (TIMER, LONGEST))
        if isinstance(was_on := kept.get("on"), int | float):
            # Its longest time on goes on counting
            self._on_since[channel.number] = asyncio.get_running_loop().time() - was_on - (kept["lasts"] - left)
        if not self._context.clock_right:
            self._unclear[channel.number] = kept

    def _note_end(self, channel: ChannelState) -> None:
        """Keep when a channel goes off, for one that would be left on by the next start. Saved when it changes, not
        when it stops: the power can be cut."""
        if channel.number in self._unclear:
            # What was saved still counts
            return
        now, key, saved = asyncio.get_running_loop().time(), ENDS_KEY + channel.id, self._context.state
        kept = channel.settings.get("default", OFF) == KEEP and not channel.dose
        ends: list[tuple[float, str]] = []
        if channel.overdue:
            # Its off was asked for and couldn't be done: the next start does it
            ends.append((0.0, channel.timer_by))
        elif not self._started and channel.timer is None:
            return
        elif self._closing or self.stops:
            # As it was before it stops, unless that switched it off
            if channel.on is False:
                saved.pop(key, None)
            return
        elif channel.timer is not None:
            ends.append((channel.timer.when(), channel.timer_by))
        if channel.on and self._ends_with is not None and (with_it := self._ends_with(channel.id)) is not None:
            ends.append((with_it, TIMER))
        if ends and kept:
            when, by = min(ends)
            before = self._noted.get(channel.number)
            if before is None or before[1] != by or abs(before[0] - when) > 1.0:
                self._noted[channel.number] = when, by
                noted = {"by": by, "at": datetime.now(UTC).isoformat(), "clock": self._context.clock_right}
                was_on = now - channel.on_at if channel.on and channel.on_at is not None else 0.0
                saved[key] = noted | {"lasts": max(when - now, 0.0), "on": max(was_on, 0.0)}
        elif channel.until is None or not kept:
            # Not one whose time is over just now: that's gone once it's off
            self._noted.pop(channel.number, None)
            saved.pop(key, None)

    def note_end(self, number: int) -> None:
        """An Output that switches one goes off at another time now, or not by itself any more."""
        if not self._stopped:
            self._note_end(self.channels[number])

    def clock_was_moved(self, seconds: float, was_right: bool) -> None:
        super().clock_was_moved(seconds, was_right)
        if not self._context.clock_right or self._stopped or self._closing:
            return
        self._noted.clear()
        for channel in self.channels.values():
            if (kept := self._unclear.pop(channel.number, None)) is not None:
                self._goes_on_ending(channel, kept)
                self._tell(channel)
            else:
                self._note_end(channel)

    async def _leave_it(
        self, channel: ChannelState, was: ChannelState | None, kept: dict[str, Any] | None = None
    ) -> None:
        """Switch nothing as it starts. What it's at is what the hardware says, where it can be asked.

        :param kept: when it goes off, where it was on for a time
        """
        channel.left, channel.by = True, LEFT
        if kept is not None:
            self._goes_on_ending(channel, kept)
        try:
            await self._look(channel)
        except Exception as error:
            if self._gone.is_set():
                raise
            self._context.log.warning("%scouldn't be asked what it's at: %s", _in_log(channel), reason(error))
        if channel.on is None:
            if was is not None and was.left:
                # It wasn't known before either
                channel.recorded_at = was.recorded_at
            else:
                # What was recorded last may not be so any more
                self._record(channel)
            self._context.log.info("%sleft as it was: it isn't known what it's at", _in_log(channel))
            self._tell(channel)

    def _as_it_was(self, channel: ChannelState, was: ChannelState) -> None:
        channel.on, channel.amount, channel.last_amount = was.on, was.amount, was.last_amount
        channel.on_at, channel.off_at, channel.since, channel.by = was.on_at, was.off_at, was.since, was.by
        channel.recorded_at, channel.last_on_at, channel.left = was.recorded_at, was.last_on_at, was.left
        # What isn't known of it, or is wrong with it, still isn't until a switch works: what it's never
        # on together with stays off meanwhile
        channel.problem, channel.unsure, channel.lost = was.problem, was.unsure, was.lost
        channel.reported = was.reported if self._reads else None

    def _still_to_carry_on(self, channel: ChannelState, was: ChannelState) -> None:
        """A channel that was on, of an Output that switches nothing on yet: it is when it does. Its time
        goes on meanwhile."""
        self._as_it_was(channel, was)
        channel.lost = channel.unsure = channel.unsure_how = True
        channel.hold, channel.hold_by = was.hold, was.hold_by
        if was.until is not None:
            left = (was.until - datetime.now(UTC)).total_seconds()
            self._off_later(channel, max(left, 0.0), was.timer_by, was.timer_by not in (TIMER, LONGEST))
        self._tell(channel)

    async def _carry_on(self, channel: ChannelState, was: ChannelState) -> None:
        """A channel of an Output started again while the daemon runs: as it was, with the time left
        on its timer, its longest time on counted from when it went on, and its hold. Nothing
        changes, so nothing is recorded or said, unless its module's process had ended."""
        self._as_it_was(channel, was)
        if channel.value() != was.value():
            # It's recorded in another way from now: inverted, or no longer
            self._record(channel)
        if channel.dose and was.on and was.on_at is not None and not _should_be_off(was):
            longest = channel.settings.get("max_on") or math.inf
            if asyncio.get_running_loop().time() - was.on_at >= longest:
                was = replace(was, until=datetime.now(UTC), timer_by=LONGEST)
        if _should_be_off(was):
            # Its time was over meanwhile, or its off is being tried again: that goes on
            if was.timer_by == LONGEST and was.hold == ON:
                # A channel held on isn't held past its longest time on
                self._context.state.pop(HOLD_KEY + channel.id, None)
            else:
                channel.hold, channel.hold_by = was.hold, was.hold_by
            # At once: a timer would wait until every channel's start has worked
            channel.overdue, channel.timer_by = was.overdue, was.timer_by
            try:
                await self._switched(
                    channel,
                    False,
                    self._amount_for(channel, False, None),
                    None,
                    was.timer_by,
                    force=True,
                    again=was.overdue > 0,
                )
            except Exception:
                if self._gone.is_set():
                    raise
                if not self._started:
                    self._off_again(channel, was.timer_by, was.overdue)
            self._tell(channel)
            return
        if was.on and channel.dose:
            # Given already, or it isn't known whether it was. Its time goes on.
            if was.until is not None:
                time = (was.until - datetime.now(UTC)).total_seconds()
                self._off_later(channel, max(time, 0.0), was.timer_by, was.timer_by not in (TIMER, LONGEST))
            self._keep_to_the_longest(channel)
            channel.hold, channel.hold_by = was.hold, was.hold_by
            self._tell(channel)
            return
        on = bool(was.on)
        left = (was.until - datetime.now(UTC)).total_seconds() if was.until is not None else None
        duration = max(left, 0.001) if on and left is not None and was.timer_by == TIMER else None
        try:
            await self._switched(channel, on, self._amount_for(channel, on, was.amount), duration, was.by, force=True)
        except Exception:
            if on or self._gone.is_set():
                raise
            self._off_again(channel, was.by, 0)
        if on and left is not None and was.timer_by not in (TIMER, LONGEST, ""):
            # An off that was asked for and waits for its shortest time on
            self._off_later(channel, max(left, 0.001), was.timer_by, True)
        channel.hold, channel.hold_by = was.hold, was.hold_by
        self._tell(channel)

    async def switch(
        self,
        number: int,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        by: str = "",
        force: bool = False,
        taken: Callable[[ChannelState], None] | None = None,
        again: bool = False,
    ) -> ChannelState:
        """Set a channel: "on" or "off", a duty cycle for a PWM channel, optionally for some seconds.

        Raises Refused when it's held, a limit isn't over yet, or something it's never on
        together with is on, and ModuleError when the device isn't running or the module fails.

        :param by: what asked, for the record: "the user kyle", "the function Humidity PID"
        :param force: for a user's own hold and for starting and stopping: a hold and the shortest
            times don't keep it from being switched
        :param taken: called in the channel's turn once it's done, or an off is taken: one that failed is
            tried again until it works
        :param again: it's tried again: what's wrong was said the first time
        """
        self._keep_an_off(number, state, amount, duration, by, force, taken)
        return await self._to_the_end(
            number, lambda: self._switch(number, state, amount, duration, by, force, taken, again)
        )

    async def follow(self, number: int, step: Callable[[ChannelState], Step | None]) -> ChannelState:
        """Switch a channel to what ``step`` says once it's its turn, or leave it for None. Raises as
        ``switch()`` does, and NotRunning when the Output isn't."""

        async def do() -> ChannelState:
            channel = self._channel(number)
            if self._is_gone and not (self._stopped or self._closing):
                what = step(channel)
                if what is not None and not what.on:
                    if what.release:
                        self._release(channel)
                    raise self._off_when_back(channel, what.by, what.release)
            self._must_run()
            what = step(channel)
            if what is None:
                return channel
            if what.release:
                self._release(channel)
            await self._switched(
                channel,
                what.on,
                self._amount_for(channel, what.on, what.amount),
                what.duration,
                what.by,
                force=what.release,
                again=what.again,
            )
            if what.done is not None:
                what.done(channel)
            return channel

        return await self._to_the_end(number, do)

    async def _in_its_turn(self, name: str, values: Mapping[str, Any]) -> Any:
        """A command of the module: not before its channels were set to what they start as."""
        self._must_run()
        if not self._started:
            raise NotRunning(f"{self.device.name} isn't running: it hasn't started yet")
        return await super()._in_its_turn(name, values)

    def _must_run(self) -> None:
        if self._stopped or self._closing:
            raise NotRunning(f"{self.device.name} is stopping")
        if not self._ready or not self._calls.is_there:
            why = f": {self.status.message}" if self.status.message else ""
            raise NotRunning(f"{self.device.name} isn't running{why}")

    def _release(self, channel: ChannelState) -> None:
        channel.hold, channel.hold_by = None, ""
        self._context.state.pop(HOLD_KEY + channel.id, None)

    async def _to_the_end(self, number: int, what: Callable[[], Awaitable[ChannelState]]) -> ChannelState:
        """Do something in a channel's turn. When whoever asked stops waiting, it isn't begun any more;
        once it has begun it's finished, so it's known what the channel is at."""
        begun = False

        async def in_turn() -> ChannelState:
            nonlocal begun
            async with self._turns.turn(number):
                begun = True
                return await what()

        doing = asyncio.create_task(in_turn(), name=f"switch-{self.device.id}")
        self._under_way.add(doing)
        doing.add_done_callback(self._no_longer_under_way)
        try:
            return await asyncio.shield(doing)
        except asyncio.CancelledError:
            if not begun:
                doing.cancel()
            raise

    def _no_longer_under_way(self, done: "asyncio.Task[ChannelState]") -> None:
        self._under_way.discard(done)
        if not done.cancelled():
            # Looked at here, for one that nobody waits for any more
            done.exception()

    async def _switch(
        self,
        number: int,
        state: str | None,
        amount: float | None,
        duration: float | None,
        by: str,
        force: bool,
        taken: Callable[[ChannelState], None] | None,
        again: bool = False,
    ) -> ChannelState:
        self._keep_an_off(number, state, amount, duration, by, force, taken)
        self._must_run()
        channel = self._channel(number)
        on, amount = self._wanted(channel, state, amount)
        if duration is not None:
            check_duration(duration)
            if not on:
                raise ModuleError("A time is for switching on, and is more than 0 seconds")
        try:
            await self._switched(channel, on, amount, duration, by, force, again)
        except Refused:
            raise
        except Exception:
            if not on and taken is not None:
                taken(channel)
            raise
        if on and not channel.on and channel.by != DOSE_OVER:
            raise self._was_too_long(channel)
        if taken is not None:
            taken(channel)
        return channel

    @staticmethod
    def _was_too_long(channel: ChannelState) -> Refused:
        """For an "on" that came in the moment its longest time on was over."""
        return Refused(
            f"{channel.label}: its longest time on is over, so it was switched off just now. Ask again if it's to go on"
        )

    async def hold(
        self, number: int, hold: str | None, by: str = "", taken: Callable[[ChannelState], None] | None = None
    ) -> ChannelState:
        """Keep a channel off or on until it's released (None): nothing else switches it meanwhile.

        Holding off always works, and counts from when it's asked for: a switch off that fails is raised,
        and tried again until it works. Holding on keeps to the channel's limits, and its longest time on
        still switches it off.
        """
        if hold not in (None, ON, OFF):
            raise ModuleError('A hold is "on", "off", or None to release it')
        saving: Future[None] | None = None
        failed: Exception | None = None

        async def do() -> ChannelState:
            nonlocal saving, failed
            if self._stopped or self._closing:
                raise ModuleError(f"{self.device.name} is stopping")
            channel = self._channel(number)
            key = HOLD_KEY + channel.id
            if hold is None:
                if channel.hold is not None:
                    self._context.log.info("%sreleased by %s", _in_log(channel), by or ASKED)
                channel.hold, channel.hold_by = None, ""
                saving = self._context.state.save(key, None, gone=True)
            else:
                on = hold == ON
                if on or not self._is_gone:
                    self._must_run()
                before, channel.hold, channel.hold_by = (channel.hold, channel.hold_by), None, ""
                try:
                    if not on and self._is_gone:
                        raise self._off_when_back(channel, by, force=True)
                    await self._switched(channel, on, self._amount_for(channel, on, None), None, by, force=not on)
                except Exception as error:
                    if on:
                        # Refused, or it failed: whoever held it before still does
                        channel.hold, channel.hold_by = before
                        self._tell(channel)
                        raise
                    failed = error
                if on and not channel.on:
                    # No hold is left either, if it was held on before
                    self._release(channel)
                    self._tell(channel)
                    raise self._was_too_long(channel)
                channel.hold, channel.hold_by = hold, by
                if taken is not None:
                    taken(channel)
                saving = self._context.state.save(key, {"hold": hold, "by": by})
                self._context.log.info("%sheld %s by %s", _in_log(channel), hold, by or ASKED)
            if self._resume is not None and number in self._resume.channels:
                # It hasn't started yet: when it does, it's held as it is now
                was = self._resume.channels[number]
                was.hold, was.hold_by = channel.hold, channel.hold_by
            self._tell(channel)
            return channel

        # Holding off is only taken note of while the module's process is gone, and starting can take long
        channel = await (do() if hold == OFF and self._is_gone else self._to_the_end(number, do))
        assert saving is not None
        # Waited for once the channel's turn is over: an off whose time comes doesn't wait for the database
        try:
            await asyncio.shield(asyncio.wrap_future(saving))
        except Exception as error:
            done = f"held {hold}" if hold is not None else "released"
            first = f"{reason(failed)}. " if failed is not None else ""
            raise ModuleError(
                f"{first}{channel.label} is {done}, but that couldn't be saved, so it's forgotten when Mycodo is "
                f"started again: {reason(error)}"
            ) from error
        if failed is not None:
            raise failed
        return channel

    @property
    def is_starting(self) -> bool:
        """Its channels aren't set yet, and nothing went wrong with that."""
        return not (self._started or self._stopped or self._closing) and self.status.state != ERROR

    def same_hardware(self, device: DeviceInfo) -> bool:
        """Whether a device's settings changed in nothing its module was set up with: then names and
        Mycodo's own channel settings are taken up as it runs, and nothing is switched."""
        mine = self.device

        def set_up_with(one: DeviceInfo) -> tuple[Any, ...]:
            return (
                one.module,
                one.options,
                one.options_version,
                tuple((channel.id, channel.number, channel.type, channel.options) for channel in one.channels),
            )

        return set_up_with(mine) == set_up_with(device)

    def drives_same(self, device: DeviceInfo) -> bool:
        """Whether a device whose module's settings changed still drives what it did: the same
        module and channels, and the same pins and bus addresses. Then it's started again carrying
        on as it was; otherwise its channels stop as they're set to stop, and start as they're set
        to start. An address or a topic in a text option counts as the same device."""
        mine = self.device
        if mine.module != device.module or [(one.number, one.type) for one in mine.channels] != [
            (one.number, one.type) for one in device.channels
        ]:
            return False
        return all(
            mine.options.get(option["id"]) == device.options.get(option["id"])
            for option in self._module.options
            if option["type"] in HARDWARE_OPTIONS
        )

    def refresh(self, device: DeviceInfo) -> None:
        """Take up a device's name, its channels' names and Mycodo's own settings for them, as it runs."""
        self.device = self._context.device = device
        self._context.renamed(device)
        self._calls.refresh()
        before = {channel.number: channel.value() for channel in self.channels.values()}
        self._describe(device)
        for channel in self.channels.values():
            if channel.value() != before.get(channel.number, channel.value()):
                # It's recorded in another way from now: inverted, or no longer
                self._record(channel)
            if channel.overdue:
                # Its off is being tried again: no limit changes that
                self._tell(channel)
                continue
            self._keep_to_the_longest(channel)
            self._tell(channel)

    def _keep_to_the_longest(self, channel: ChannelState) -> None:
        """Its longest time on, for a channel that isn't switched and may have another one now."""
        longest = channel.settings.get("max_on") or 0.0
        if not longest and channel.timer_by == LONGEST:
            # Its longest time on was taken away while it was on
            self._no_timer(channel)
        if channel.on and longest and channel.on_at is not None:
            # A longest time on that's new, or shorter now, counts from when it went on
            left = longest - (asyncio.get_running_loop().time() - channel.on_at)
            ends = channel.until - datetime.now(UTC) if channel.until else None
            if ends is None or ends.total_seconds() > left:
                self._off_later(channel, max(left, 0.0), LONGEST)

    async def only_stop(self) -> bool:
        """For an Output a daemon left as it was when it ended without stopping: set the module up
        and each channel to what it stops as, with nothing of what it starts as in between."""
        try:
            async with self._turns.turn():
                await self._set_up()
                self._started = True
        except BaseException:
            # What it could set up is let go of, and its thread ends
            await super().stop()
            raise
        stopped = await self.stop()
        return stopped and not self.unset

    async def stop(self, keep: bool = False) -> bool:
        """Set each channel to what it stops as, then stop the device. Channels that couldn't be set
        are in ``unset``.

        :param keep: leave each channel as it is, for an Output that's started again at once and
            carries on as it was: nothing is switched off and on again in between
        """
        self._closing = True
        self.stopped_at = asyncio.get_running_loop().time()
        if self._is_gone and self._task is not None:
            # It's being started again, which can take long. Not for a module whose setup() can't be ended:
            # that one has the turns until it's over, and is waited for below.
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=self._stop_timeout)
        if keep:
            # As they are once a switch under way has finished, with their timers' ends: the timers
            # themselves end with this runner
            async with self._turns.turn():
                if self._started:
                    self.kept = Resume(
                        {number: self._as_left(channel) for number, channel in self.channels.items()}, self.stopped_at
                    )
                else:
                    # It never got as far as carrying on: the next one does. A start that never worked has
                    # set some channels, or none, and the next one starts from the beginning too, with what's
                    # held. All it takes over is a dose that was given.
                    self._carry_on_what_was_given()
                    self.kept = self._resume
        if not keep and not self._stopped:
            async with self._turns.turn():
                await self._shut_down()
        for channel in self.channels.values():
            self._no_timer(channel)
        return await super().stop()

    def _see_who_stays_off(self, channels: Iterable[ChannelState]) -> None:
        """What a user keeps off to work on isn't switched on because Mycodo stops."""
        for channel in channels:
            held = is_held_off(self._context.state.get(HOLD_KEY + channel.id))
            channel.stays_off = held or self._stays_off is not None and self._stays_off(channel.id)

    async def _shut_down(self) -> None:
        """Set each channel to what it stops as. When the module isn't set up, because its process has ended or
        its setup() failed, or its process ends now, that's tried once more if a channel may need it."""
        if self._resume is not None:
            # It never got as far as carrying on: a channel is still at what it was before
            for number, was in self._resume.channels.items():
                if (one := self.channels.get(number)) is not None and one.on is None:
                    self._as_it_was(one, was)
        self._see_who_stays_off(self.channels.values())
        left = [channel for channel in self.channels.values() if channel.settings.get("shutdown", OFF) != KEEP]
        for last in (False, True):
            if (self._is_gone or not self._ready) and any(_is_not_as_it_stops(channel) for channel in left):
                if self.stuck and self._calls.running is not None:
                    # A setup() of its start that's still going on: another can't be called meanwhile, and once
                    # that one has worked there's no need to
                    await asyncio.wait({self._calls.running}, timeout=self._stop_timeout)
                try:
                    async with asyncio.timeout(LAST_START):
                        self._calls.hurry()
                        await self._set_up()
                except Exception as error:
                    self._failed(error)
            if not self._ready:
                for channel in left:
                    if _is_not_as_it_stops(channel):
                        self._context.log.error(
                            "%scouldn't be set to what it stops as: the module isn't set up", _in_log(channel)
                        )
                        self._not_as_it_stops(channel)
                return
            for channel in sorted(left, key=_stops_on):
                wanted = channel.settings.get("shutdown", OFF)
                on = _stops_on(channel)
                amount = None if isinstance(wanted, str | bool) or channel.stays_off else float(wanted)
                try:
                    await self._switched(channel, on, self._amount_for(channel, on, amount), None, SHUTDOWN, force=True)
                    left.remove(channel)
                except Exception as error:
                    self._context.log.error(
                        "%scouldn't be set to what it stops as: %s", _in_log(channel), reason(error)
                    )
                    if self._is_gone and not last:
                        break
                    self._not_as_it_stops(channel)
            else:
                return

    @property
    def owes(self) -> bool:
        """Whether it was left for the next one to carry on from, and a channel isn't at what it stops as."""
        if self.kept is not None:
            self._see_who_stays_off(self.kept.channels.values())
        return self.kept is not None and any(
            was.settings.get("shutdown", OFF) != KEEP and _is_not_as_it_stops(was)
            for was in self.kept.channels.values()
        )

    def off_for_the_next(self, number: int, by: str, why: str, hold: bool = False) -> NotKnown:
        """Take note of an off for the one that carries on from this, which can't be started yet. Returns what
        whoever asked for it is told.

        :param why: why it can't be started
        :param hold: hold it off too
        """
        assert self.kept is not None
        label, was, now = self._channel(number).label, self.kept.channels[number], asyncio.get_running_loop().time()
        if hold:
            was.hold, was.hold_by = OFF, by
            self._context.state.save(HOLD_KEY + was.id, {"hold": OFF, "by": by}).add_done_callback(
                self._context.state.written
            )
        elif was.hold is not None:
            raise Refused(f"{label} is held {was.hold} by {was.hold_by or 'a user'}: release it first")
        was.asked_off = True
        if was.on is None:
            # It was never set, and would start as it's set to. What it's at isn't known until the off works.
            was.on = False
            was.unsure = True
            was.overdue, was.timer_by = 1, by
        elif was.on and not was.overdue:
            shortest = was.settings.get("min_on") or 0.0
            left = was.on_at + shortest - now if was.on_at is not None else 0.0
            if left > 0 and not hold:
                was.until, was.timer_by = (
                    datetime.now(UTC) + timedelta(seconds=left),
                    f"{by or 'a request'}, once its shortest time on was over",
                )
            else:
                was.overdue, was.timer_by = 1, by
        return NotKnown(f"{label} can't be switched off now, and is as soon as its Output runs again: {why}")

    def wont_go_on(self) -> None:
        """There's no next one to carry on from it after all: the channels that aren't at what they stop as are
        in ``unset`` then."""
        kept, self.kept = self.kept, None
        self._see_who_stays_off(self.channels.values())
        for number, was in (kept.channels if kept is not None else {}).items():
            channel = self.channels.get(number)
            if channel is None:
                continue
            if channel.on is None:
                self._as_it_was(channel, was)
            if channel.settings.get("shutdown", OFF) != KEEP and _is_not_as_it_stops(channel):
                self._context.log.error("%scouldn't be set to what it stops as", _in_log(channel))
                self._not_as_it_stops(channel)

    def _not_as_it_stops(self, channel: ChannelState) -> None:
        """A channel couldn't be set to what it stops as, and nobody looks after it from now."""
        self.unset.append(channel.number)
        if channel.state != "unknown":
            channel.lost = channel.unsure = True
            self._record(channel)

    def _channel(self, number: int) -> ChannelState:
        channel = self.channels.get(number)
        if channel is None:
            raise ModuleError(f"{self.device.name} has no channel {number}")
        return channel

    @staticmethod
    def _amount_for(channel: ChannelState, on: bool, amount: float | None) -> float | None:
        """The duty cycle a PWM channel gets when only on or off is said."""
        if channel.type != "pwm":
            return amount
        if not on:
            return 0.0
        return amount if amount else channel.last_amount

    def wanted(self, number: int, state: str | None, amount: float | None) -> tuple[bool, float | None]:
        """Whether what's asked of a channel is on, and its duty cycle or amount. Raises ModuleError for
        what makes no sense."""
        return self._wanted(self._channel(number), state, amount)

    def _wanted(self, channel: ChannelState, state: str | None, amount: float | None) -> tuple[bool, float | None]:
        if state not in (None, ON, OFF):
            raise ModuleError('A channel is set "on" or "off"')
        if amount is not None and (
            isinstance(amount, bool) or not isinstance(amount, int | float) or not math.isfinite(amount)
        ):
            raise ModuleError("An amount is a number")
        if channel.type == "on_off":
            if amount is not None:
                raise ModuleError(f"{channel.label} is on or off, and takes no amount")
            if state is None:
                raise ModuleError('A channel is set "on" or "off"')
            return state == ON, None
        if channel.type == "pwm":
            if amount is None:
                if state is None:
                    raise ModuleError("A PWM channel is set to a duty cycle, or on or off")
                return state == ON, self._amount_for(channel, state == ON, None)
            if not 0 <= amount <= 100 or state == OFF and amount > 0:
                raise ModuleError("A duty cycle is from 0 to 100, and 0 when it's off")
            return amount > 0, float(amount)
        # An amount of something, such as a volume: what it means is the module's
        if amount is None and state is None:
            raise ModuleError("A channel is set on or off, or to an amount")
        return state != OFF and (amount is None or amount != 0), amount

    async def _switched(
        self,
        channel: ChannelState,
        on: bool,
        amount: float | None,
        duration: float | None,
        by: str,
        force: bool,
        again: bool = False,
    ) -> ChannelState:
        """Switch a channel, in its turn. An off that doesn't work is tried again until it does, or
        something else switches the channel. So is one after an "on" that failed.

        :param again: True for such a try: what's wrong was said the first time
        """
        tried = channel.overdue > 0 and channel.timer_by == LONGEST
        if by == LONGEST and not on and not tried and self._on_longest is not None:
            # Once, when it's over: a user can say that it can go on again while its off is still tried
            self._on_longest(channel.id, False)
        tries = channel.overdue
        loop = asyncio.get_running_loop()
        now, settings = loop.time(), channel.settings
        if channel.hold is not None and not force:
            raise Refused(f"{channel.label} is held {channel.hold} by {channel.hold_by or 'a user'}: release it first")
        if on and by != SHUTDOWN and (wait := self._ons_at - now) > 0:
            about = f"{channel.label} isn't switched on yet: its module's process ended several times in a row"
            raise Refused(f"{about}. It can be in {in_words(wait)}", passes=True, wait=wait, about=about)
        turning_on, turning_off = on and not channel.on, not on and bool(channel.on)
        if turning_on:
            shortest = settings.get("min_off") or 0.0
            if not force and channel.off_at is not None and (wait := channel.off_at + shortest - now) > 0:
                raise Refused(
                    f"{channel.label} stays off for another {in_words(wait)}: its shortest time off",
                    wait=wait,
                    about=f"{channel.label} stays off until its shortest time off is over",
                )
            if self._blocked is not None and (why := self._blocked(channel)) is not None:
                raise why
            # From now: a channel it's never on together with that's asked on meanwhile sees it
            channel.going_on = True
        if turning_off and not force and channel.on_at is not None:
            left = channel.on_at + (settings.get("min_on") or 0.0) - now
            if left > 0:
                # It stays on until its shortest time on is over, and goes off then
                self._off_later(channel, left, f"{by or 'a request'}, once its shortest time on was over", True)
                self._tell(channel)
                return channel
        limit, by_timer = duration, TIMER
        longest = settings.get("max_on") or 0.0
        if on and longest:
            # Counted from when it went on: asking again doesn't start it over
            left = longest - (now - channel.on_at) if channel.on and channel.on_at is not None else longest
            if left <= 0:
                channel.going_on = False
                return await self._switched(channel, False, self._amount_for(channel, False, None), None, LONGEST, True)
            if limit is None or limit > left:
                limit, by_timer = left, LONGEST
        try:
            await self._set_module(channel, on, amount, limit)
        except NotSwitched:
            if on and limit is not None and channel.lingers:
                # Those that did go on are on for no longer than that
                self._off_later(channel, limit, by_timer)
            self._tell(channel)
            raise
        except Exception as error:
            if self._calls.can_end and not self._closing and not self._calls.is_there:
                self.ended(reason(error), True)
                if on and channel.on is None:
                    # Its first switch: it can have been done
                    channel.unsure = True
                if self._started and not on and (channel.on or channel.on is None and channel.left):
                    # Done once there's a process again, and by nobody else
                    self._no_timer(channel)
                    channel.overdue, channel.timer_by = tries + 1, by
                    self._start_soon(channel)
                self._tell(channel)
                raise NotKnown(
                    f"It isn't known whether {channel.label} was switched {ON if on else OFF}: {reason(error)}"
                ) from None
            channel.problem = reason(error)
            was_known = channel.state != "unknown"
            channel.unsure_how = on and bool(channel.on)
            if not (on and channel.on) and (on or channel.on is not False):
                # It can have been done, and only the answer was lost
                channel.unsure = True
            if again:
                self.status.errors += 1
                self._context.log.debug("%sfailed again: %s", _in_log(channel), reason(error))
            else:
                self._failed(error)
            if was_known and channel.state == "unknown" and self._started:
                self._record(channel)
            if self._started and not self._closing:
                if not on:
                    self._off_again(channel, by, tries, again)
                elif not channel.on and channel.type != "amount" and by != STARTUP:
                    # Nothing would end it if it did go on: neither its time nor its longest time on.
                    # An amount isn't on or off, and 0 is another value.
                    self._off_again(channel, NOT_KNOWN, tries, again)
            elif self._started and not on:
                # The Output that's started in its place tries it again
                self._no_timer(channel)
                channel.overdue, channel.timer_by = tries + 1, by
            self._tell(channel)
            raise
        finally:
            channel.going_on = False
        was, was_known = channel.on, channel.state != "unknown"
        if not on and (was is not False or channel.unsure):
            channel.last_on_at = now
        # Set to what it was at before that wasn't known any more: since then, all the same
        as_before = channel.lost and was == on and channel.amount == amount
        channel.unsure = channel.unsure_how = channel.lost = False
        changed = was != on or not was_known or (channel.type != "on_off" and channel.amount != amount)
        channel.on, channel.amount, channel.by, channel.problem = on, amount, by, ""
        if on and channel.type == "pwm" and amount:
            channel.last_amount = amount
        if turning_on:
            channel.on_at = now
        elif turning_off:
            channel.off_at = now
        if changed and not as_before or channel.since is None:
            channel.since = datetime.now(UTC)
        self._no_timer(channel)
        if not on:
            # Until the hardware was asked too
            channel.overdue = tries
        if on and limit is not None:
            self._off_later(channel, limit, by_timer)
        if changed:
            self._record(channel)
            self._say(channel, limit if on else None, by)
        await self._look(channel, just_set=True, again=again)
        if not self._closing and not on and channel.reported is not None and channel.may_be_on:
            # The module had nothing to say against it, and the hardware is still on
            self._off_again(channel, by, tries)
        else:
            channel.overdue = 0
            if tried and self._on_longest is not None:
                self._on_longest(channel.id, True)
            if self._started:
                # After a switch that failed, one that works says the device is all right again
                self._all_right()
        self._tell(channel)
        return channel

    def _all_right(self) -> None:
        """Running as it should, unless a channel should be off by now and isn't, or one isn't on yet."""
        if self._gone.is_set():
            return
        late = next((channel for channel in self.channels.values() if channel.overdue), None)
        if late is not None:
            self._set(ERROR, f"{_in_log(late)}{_overdue(late)}: {late.problem}")
        elif self._calls.can_end and any(self._waits(channel) for channel in self.channels.values()):
            if not self._ons_at:
                # It's at it: the others are set in a moment
                return
            wait = in_words(self._ons_at - asyncio.get_running_loop().time())
            self._set(ERROR, f"Its process ended several times in a row: nothing is switched on for another {wait}")
        else:
            super()._running()

    def _running(self) -> None:
        self._all_right()

    async def _set_module(self, channel: ChannelState, on: bool, amount: float | None, duration: float | None) -> None:
        await self._calls.call("set", SWITCH_TIMEOUT, channel.number, ON if on else OFF, amount, duration)

    async def _look(self, channel: ChannelState, just_set: bool = False, again: bool = False) -> None:
        """Ask the module what the hardware is at, where it can say.

        :param again: for an off that's tried again: what's wrong was said the first time
        """
        if not self._reads or not self._ready or (not just_set and self._waits(channel)):
            return
        try:
            said = _said_by_get(await self._calls.call("get", SWITCH_TIMEOUT, channel.number))
        except Exception as error:
            if just_set:
                self._context.log.warning("%scouldn't be asked what it's at: %s", _in_log(channel), reason(error))
                # What it reported was from before
                channel.reported = None
                return
            raise
        if said is None:
            channel.reported = None
            return
        if channel.type == "on_off" or isinstance(said, str | bool):
            reported: bool | float = said in (ON, True, 1)
            differs = reported != bool(channel.on)
        else:
            reported = float(said)
            differs = abs(reported - (channel.amount or 0.0 if channel.on else 0.0)) > 0.5
        channel.reported = reported
        if channel.on is None and not just_set:
            # Left as it was, and only now it's known what that is
            self._is_at(channel, reported, LEFT)
            return
        if not differs:
            was_known = channel.state != "unknown"
            channel.unsure = channel.unsure_how = channel.lost = False
            # It answers, and it's at what it should be: what failed before is over
            over = bool(channel.problem) and not just_set and not channel.overdue
            if over or channel.problem.startswith("Asked"):
                channel.problem = ""
            if not was_known:
                self._record(channel)
            tried = channel.overdue and not just_set and not channel.on
            if tried:
                # It's off, whatever became of the last try
                channel.problem = ""
                self._no_timer(channel)
            if tried or over:
                self._all_right()
            if tried or over or not was_known:
                self._tell(channel)
            return
        if channel.dose and channel.on and channel.amount is not None and not reported:
            # All of it was given, a small amount before this first look. Nobody switched it off
            self._is_at(channel, reported, DOSE_OVER)
            self._all_right()
            return
        if just_set:
            # Right after it was set: the hardware didn't do it
            channel.problem = f"Asked {_shown(channel)}, and it reports {_reported(reported)}"
            self._context.log.log(logging.DEBUG if again else logging.ERROR, "%s%s", _in_log(channel), channel.problem)
            return
        if channel.overdue and reported:
            # It should be off and isn't: that's not something else that switched it on
            return
        # Later: something else switched it. What it is now is what's recorded.
        self._is_at(channel, reported, OUTSIDE)
        self._all_right()

    def _is_at(self, channel: ChannelState, reported: bool | float, by: str) -> None:
        """Take over what the hardware says a channel is at, which wasn't switched from here."""
        channel.unsure = channel.lost = False
        channel.on = bool(reported) if isinstance(reported, bool) else reported > 0
        if channel.type != "on_off":
            channel.amount = None if isinstance(reported, bool) else reported
        now = asyncio.get_running_loop().time()
        since = self._on_since.pop(channel.number, now)
        if channel.on:
            channel.on_at = since if by == LEFT else now
        else:
            channel.off_at = channel.last_on_at = now
        channel.by, channel.since, channel.problem = by, datetime.now(UTC), ""
        if by != LEFT or not channel.on:
            # One that was left as it is and turns out to be on still goes off when its time is over
            self._no_timer(channel)
        longest = channel.settings.get("max_on") or 0.0
        if channel.on and longest and channel.until is None:
            self._off_later(channel, longest, LONGEST)
        self._record(channel)
        self._say(channel, None, by)
        self._tell(channel)

    def _off_later(self, channel: ChannelState, seconds: float, by: str, due: bool = False) -> None:
        """
        :param due: True for an off that was asked for and only waited for the shortest time on: it's
            done when its time comes, and not weighed against that time again
        """
        self._no_timer(channel)
        loop = asyncio.get_running_loop()
        channel.until = datetime.now(UTC) + timedelta(seconds=seconds)
        channel.timer_by = LONGEST if by == LONGEST else (TIMER if by == TIMER else by)
        channel.timer = loop.call_later(seconds, self._timer_ran_out, channel, by, due, channel.timer_number)

    def _no_timer(self, channel: ChannelState) -> None:
        if channel.timer is not None:
            channel.timer.cancel()
        channel.timer, channel.until, channel.timer_by, channel.overdue = None, None, "", 0
        channel.timer_number += 1
        self._unclear.pop(channel.number, None)

    def _timer_ran_out(self, channel: ChannelState, by: str, due: bool, number: int) -> None:
        if number != channel.timer_number or self._stopped or self._closing:
            return
        channel.timer = None
        task = asyncio.create_task(self._timed_off(channel, by, due, number), name=f"timer-{channel.id}")
        self._timed.add(task)
        task.add_done_callback(self._timed.discard)

    async def _timed_off(self, channel: ChannelState, by: str, due: bool, number: int) -> None:
        async with self._turns.turn(channel.number, first=True):
            if number != channel.timer_number:
                # Switched while this waited for its turn: the switch said what happens next
                return
            if self._stopped or self._closing:
                # Its time stays noted: the Output that's started in its place sees that it's over
                return
            if not (channel.on or channel.overdue or channel.lingers or self._is_left(channel)):
                channel.until = None
                self._note_end(channel)
                return
            if self._started and self._is_gone:
                # Kept, and done as soon as there's a process again
                if by == LONGEST and self._on_longest is not None and not channel.overdue:
                    self._on_longest(channel.id, False)
                try:
                    self._off_when_back(channel, by, force=due or by == LONGEST)
                except Refused as error:
                    # Held on by a user since the timer was set
                    self._no_timer(channel)
                    self._context.log.info("%s", error)
                return
            if not self._ready:
                # Another channel couldn't be set, and the module is set up again: from the beginning
                return
            if by == LONGEST and channel.hold == ON:
                # A channel held on isn't held past its longest time on
                self._release(channel)
            try:
                await self._switched(
                    channel,
                    False,
                    self._amount_for(channel, False, None),
                    None,
                    by,
                    force=due or by == LONGEST,
                    again=channel.overdue > 0,
                )
            except Refused as error:
                # Held on by a user since the timer was set: it stays on
                self._no_timer(channel)
                self._context.log.info("%s", error)
                self._all_right()
                self._tell(channel)
            except Exception:  # noqa: S110
                # What went wrong is the channel's problem, and in the log. It's tried again.
                pass

    def _off_again(self, channel: ChannelState, by: str, failed: int, again: bool = False) -> None:
        """An off that didn't work: tried again until it does, something else switches the channel, or the
        Output stops. What it switches (a heater, a valve) may be on until then.

        :param failed: how many times it has been tried again already
        :param again: what's wrong was said before
        """
        wait = min(OFF_AGAIN * 2.0 ** min(failed, 20), OFF_AGAIN_MOST)
        self._off_later(channel, wait, by, True)
        channel.overdue = failed + 1
        if not failed:
            self._context.log.log(
                logging.DEBUG if again else logging.ERROR,
                "%s%s: %s. It's switched off again until it is, by %s",
                _in_log(channel),
                _overdue(channel),
                channel.problem,
                by or ASKED,
            )
        self._all_right()
        self._tell(channel)

    def _record(self, channel: ChannelState) -> None:
        if channel.measurement_id is None:
            return
        at = datetime.now(UTC)
        if channel.recorded_at is not None and at <= channel.recorded_at:
            # Two changes in one tick of the clock: the store keeps one value per time, and both count
            at = channel.recorded_at + timedelta(microseconds=1)
        channel.recorded_at = at
        self._context.record(channel.measurement_id, channel.value(), at)

    def _say(self, channel: ChannelState, duration: float | None, by: str) -> None:
        for_how_long = f" for {in_words(duration)}" if duration is not None else ""
        self._context.log.info("%s%s%s, by %s", _in_log(channel), _shown(channel), for_how_long, by or ASKED)

    def _tell(self, channel: ChannelState) -> None:
        self._note_end(channel)
        if self._on_channel is not None:
            self._on_channel(channel)


def is_held_off(hold: Any) -> bool:
    """Whether what's saved of a channel's hold is that it's held off."""
    return isinstance(hold, Mapping) and hold.get("hold") == OFF


def left_of(kept: Mapping[str, Any]) -> float | None:
    """The seconds that are left of a time that was saved, or None for one without an end. When the clock was set
    back meanwhile it's kept for longer, and never for longer than it was given. When it was saved with a clock that
    wasn't right, how long ago that was isn't known: it's the whole time again."""
    lasts = kept.get("lasts")
    if not isinstance(lasts, int | float):
        return None
    if kept.get("clock") is False:
        return float(lasts)
    gone = (datetime.now(UTC) - datetime.fromisoformat(str(kept["at"]))).total_seconds()
    return min(float(lasts), float(lasts) - gone)


def check_duration(duration: float) -> None:
    """Raises ModuleError for a time that isn't one."""
    if isinstance(duration, bool) or not isinstance(duration, int | float) or not math.isfinite(duration):
        raise ModuleError("A time on is a number of seconds")
    if duration <= 0:
        raise ModuleError("A time is for switching on, and is more than 0 seconds")
    if duration > LIMIT_MAX:
        raise ModuleError(f"A time on is at most {LIMIT_MAX:g} seconds (a week)")


def _said_by_get(said: Any) -> str | bool | float | None:
    """What a module's get() returned. Raises ModuleError for what a channel can't be at."""
    if said is None or isinstance(said, str | bool):
        return said
    if not isinstance(said, int | float) or not math.isfinite(said):
        raise ModuleError(f"get() returns on, off, a number or None, not {said!r:.100}")
    return said


def _in_log(channel: ChannelState) -> str:
    """How a channel is named at the start of a line of its device's log, which names the device
    already: by its own name, where the device has several."""
    own = channel.label.split(": ", 1)[1] if ": " in channel.label else ""
    return f"{own}: " if own else ""


def _overdue(channel: ChannelState) -> str:
    """What's said of a channel that's switched off again and again."""
    if channel.state == "unknown":
        return "should be off, and it isn't known whether it is"
    return "should be off and isn't" if channel.may_be_on else "couldn't be switched off"


def _should_be_off(was: ChannelState) -> bool:
    """Whether a channel of an Output that's started again should be off by now."""
    return was.overdue > 0 or (bool(was.on) and was.until is not None and was.until <= datetime.now(UTC))


def _is_not_as_it_stops(channel: ChannelState) -> bool:
    """Whether a channel is on, may be, or should be on once it's stopped. Not one that was never set."""
    if channel.on is None:
        return channel.unsure or channel.left
    return channel.on or channel.state == "unknown" or _stops_on(channel)


def _stops_on(channel: ChannelState) -> bool:
    if channel.stays_off:
        return False
    wanted = channel.settings.get("shutdown", OFF)
    return wanted > 0 if isinstance(wanted, int | float) and not isinstance(wanted, bool) else wanted == ON


def _shown(channel: ChannelState) -> str:
    if channel.type == "on_off" or not channel.on or channel.amount is None:
        return channel.state
    return f"{channel.amount:g} %" if channel.type == "pwm" else f"{channel.amount:g}"


def _reported(said: bool | float) -> str:
    return (ON if said else OFF) if isinstance(said, bool) else f"{said:g}"
