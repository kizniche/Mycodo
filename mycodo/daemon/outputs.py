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
"""

import asyncio
import contextlib
import inspect
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from mycodo.daemon.context import DeviceContext
from mycodo.daemon.runner import (
    ERROR,
    RETRY_INTERVAL,
    RUNNING,
    SETUP_TIMEOUT,
    STOP_TIMEOUT,
    Runner,
    Status,
    in_words,
    reason,
)
from mycodo.daemon.turns import Turns
from mycodo.module import ModuleError, Output
from mycodo.registry import LoadedModule
from mycodo.services import DeviceInfo
from mycodo.services.devices import LIMIT_MAX, STATE_MEASUREMENTS, channel_label

# Seconds a module's set() and get() may take
SWITCH_TIMEOUT = 15.0
# Seconds between looks at what the hardware reports, for a module that can read it back
CHECK_INTERVAL = 30.0
# What's recorded for a channel whose state isn't known: after Mycodo ended without switching it
UNKNOWN = -1.0
ON, OFF = "on", "off"
# What switches a channel when nobody asks
STARTUP, SHUTDOWN, TIMER, LONGEST, OUTSIDE = "startup", "shutdown", "its timer", "its longest time on", "outside Mycodo"
# What switches a channel off whose switching on failed: it can be on all the same
NOT_KNOWN = "Mycodo, since it wasn't known to be off"
# What asked, for a request that doesn't say
ASKED = "a request that didn't say who"
# The saved state a hold is kept in, so a channel held for maintenance is still held after a restart
HOLD_KEY = "hold:"
# Seconds an Output started again while the daemon runs may take to be set up and still carry on
# as it was. Later, how long it was out of Mycodo's hands is as good as not known: it starts as
# it's set to start.
RESUME_WITHIN = 30.0
# Seconds before an off that failed is tried again: twice as long after each try, up to the most
OFF_AGAIN, OFF_AGAIN_MOST = 1.0, 30.0
# Seconds between tries to switch on a channel that starts as on, while one it's never on together
# with is only just off, or isn't known to be. After one that failed, as for an off.
START_AGAIN = 1.0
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


class NotRunning(ModuleError):
    """The Output isn't set up, or is stopping: nothing can be switched."""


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
    # How many times switching it off has failed: tried again until it works
    overdue: int = 0
    # The time of its last recorded state
    recorded_at: datetime | None = None
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)
    # Changed by every new timer and every timer that's ended: a timer that ran out while the channel
    # was switched meanwhile sees it isn't the channel's any more, and does nothing
    timer_number: int = 0
    # What the timer is for: its own time, the longest time on, a deferred off
    timer_by: str = ""
    # True from the moment it's asked to go on until its module has done it or failed: for channels
    # that are never on together, which are checked meanwhile
    going_on: bool = False

    @property
    def state(self) -> str:
        if self.on:
            return ON
        # Off, and its last switch failed: it can have gone on, and only the answer was lost
        return "unknown" if self.on is None or self.unsure else OFF

    @property
    def may_be_on(self) -> bool | None:
        """For what it's never on together with: whether it's on, or about to be, or None when that
        isn't known. What the hardware reports counts too: a relay that didn't go off is on."""
        if self.on or self.going_on or (self.reported is not None and float(self.reported) > 0.5):
            return True
        return None if self.on is None or self.unsure else False

    @property
    def off_waits(self) -> bool:
        """On, and switched off already: only its shortest time on isn't over."""
        return bool(self.on) and self.timer_by not in ("", TIMER, LONGEST)

    def value(self) -> float:
        """What's recorded: 1 or 0, the duty cycle, or the amount."""
        if self.state == "unknown":
            return UNKNOWN
        if self.type == "on_off":
            return 1.0 if self.on else 0.0
        return float(self.amount or 0.0) if self.on else 0.0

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
        starts_off: Callable[[str, bool], str | None] | None = None,
        on_longest: Callable[[str], None] | None = None,
        setup_timeout: float = SETUP_TIMEOUT,
        stop_timeout: float = STOP_TIMEOUT,
        retry_interval: float = RETRY_INTERVAL,
        check_interval: float = CHECK_INTERVAL,
    ) -> None:
        """
        :param on_channel: told a channel's state whenever something of it changes
        :param blocked: says why a channel can't go on now, when something it's never on together with
            keeps it off: the daemon's, which knows every device's channels
        :param resume: for an Output started again while the daemon runs (its module's settings
            changed, what it drives didn't): its channels as they were a moment ago, which it
            carries on as, timers and holds too. Never when Mycodo starts: then every channel
            starts as it's set to start.
        :param starts_off: says for a channel's ID what wants it off now, whatever it was at or is set
            to start as, or None
        :param on_longest: told a channel's ID when its longest time on is over
        """
        super().__init__(module, context, on_change, setup_timeout, stop_timeout)
        self._on_channel, self._blocked = on_channel, blocked
        self._resume = resume
        self._starts_off, self._on_longest = starts_off, on_longest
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
        self._timed: set[asyncio.Task[None]] = set()
        # Switches under way, each until it's done
        self._under_way: set[asyncio.Task[ChannelState]] = set()
        # Whether the module can say what the hardware is at
        switches, reads = getattr(module.cls, "set", None), getattr(module.cls, "get", None)
        self._reads = reads is not Output.get
        # Several channels are switched at the same time only by a module that can: an async def one
        self._turns = Turns(
            inspect.iscoroutinefunction(switches) and (not self._reads or inspect.iscoroutinefunction(reads))
        )
        self.channels: dict[int, ChannelState] = {}
        self._describe(self.device)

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
                )
            else:
                known.label, known.settings, known.measurement_id = label, dict(channel.settings or {}), recorded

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
            async with self._turns.turn():
                try:
                    await self._set_up()
                    if self._stopped:
                        return
                    await self._start_states()
                    self._started, self._resume = True, None
                    self._all_right()
                    break
                except Exception as error:
                    self._failed(error)
                    # From the beginning next time: what setup() opened may be what failed
                    for channel in self.channels.values():
                        self._no_timer(channel)
                    await self._tear_down()
            await asyncio.sleep(self._retry_interval)
        while not self._stopped and self._reads:
            await asyncio.sleep(self._check_interval)
            for channel in self.channels.values():
                # A turn for each: an off whose time comes meanwhile waits for one look, not for all
                async with self._turns.turn(channel.number):
                    if self._stopped or self._closing:
                        return
                    try:
                        await self._look(channel)
                    except Exception as error:
                        self._context.log.warning(
                            "%scouldn't be asked what it's at: %s", _in_log(channel), reason(error)
                        )

    async def _start_states(self) -> None:
        saved = self._context.state
        # Kept until a start worked: when one fails, the next still knows how the channels were
        resume = self._resume
        if resume is not None:
            gone = asyncio.get_running_loop().time() - resume.stopped_at
            # A channel that should be off by now is switched off, however long it took
            due = {number: was for number, was in resume.channels.items() if _should_be_off(was)}
            if gone > RESUME_WITHIN and len(due) < len(resume.channels):
                self._context.log.warning(
                    "Started again %s after it stopped, which is too long to carry on as it was: each "
                    "channel that was to stay on or off starts as it's set to start",
                    in_words(gone),
                )
                self._resume = resume = Resume(due, resume.stopped_at)
        for channel in self.channels.values():
            # Nothing of a start that failed
            channel.hold, channel.hold_by = None, ""
            was = resume.channels.get(channel.number) if resume is not None else None
            held_on = was is not None and was.hold == ON
            off_by = self._starts_off(channel.id, held_on) if self._starts_off is not None else None
            if off_by is not None and held_on:
                saved.pop(HOLD_KEY + channel.id, None)
            if was is not None and was.on and was.hold == OFF and not was.overdue:
                # Held off and not off yet: that's done, whatever else it was at
                was = replace(was, until=datetime.now(UTC), timer_by=was.hold_by)
            if off_by is not None and was is not None and was.on:
                # Something that wants it off came while it was started again
                was = replace(was, until=datetime.now(UTC), timer_by=off_by, hold=None if was.hold == ON else was.hold)
            if was is not None and was.on is not None:
                await self._carry_on(channel, was)
                continue
            held = saved.get(HOLD_KEY + channel.id)
            if isinstance(held, Mapping) and held.get("hold") == OFF:
                # Held off when the Output stopped: still held off, which is safe whatever happened since
                by = str(held.get("by", ""))
                amount = self._amount_for(channel, False, None)
                await self._switched(channel, False, amount, None, f"{STARTUP} (held by {by})", force=True)
                channel.hold, channel.hold_by = OFF, by
                self._tell(channel)
                continue
            if isinstance(held, Mapping):
                # Held on: not brought back. How long the system was off isn't known, and switching
                # something on because it was on then can be dangerous. It starts as it's set to.
                saved.pop(HOLD_KEY + channel.id, None)
                self._context.log.warning(
                    "%swas held on by %s when it stopped: it starts as it's set to start, not held",
                    _in_log(channel),
                    held.get("by", "a user"),
                )
            if off_by is not None:
                await self._switched(channel, False, self._amount_for(channel, False, None), None, off_by, force=True)
                continue
            wanted = channel.settings.get("default", OFF)
            if isinstance(wanted, int | float) and not isinstance(wanted, bool):
                on, amount = wanted > 0, float(wanted)
            else:
                on, amount = wanted == ON, None
            try:
                await self._switched(channel, on, self._amount_for(channel, on, amount), None, STARTUP, force=True)
            except Refused as error:
                # Something it's never on together with is on already, or not known to be off. When Mycodo
                # starts, nothing is known until each Output has set its channels. Off now, so the other
                # can know this one is, and on as soon as it can be (sharing.py).
                self._context.log.warning("%s", error)
                await self._switched(channel, False, self._amount_for(channel, False, None), None, STARTUP, force=True)

    async def _carry_on(self, channel: ChannelState, was: ChannelState) -> None:
        """A channel of an Output started again while the daemon runs: as it was, with the time left
        on its timer, its longest time on counted from when it went on, and its hold. Nothing
        changes, so nothing is recorded or said."""
        channel.on, channel.amount, channel.last_amount = was.on, was.amount, was.last_amount
        channel.on_at, channel.off_at, channel.since, channel.by = was.on_at, was.off_at, was.since, was.by
        channel.recorded_at, channel.last_on_at = was.recorded_at, was.last_on_at
        # What isn't known of it, or is wrong with it, still isn't until a switch works: what it's never
        # on together with stays off meanwhile
        channel.problem, channel.unsure = was.problem, was.unsure
        channel.reported = was.reported if self._reads else None
        if _should_be_off(was):
            # Its time was over meanwhile, or its off is being tried again: that goes on
            if was.timer_by == LONGEST and was.hold == ON:
                # A channel held on isn't held past its longest time on
                self._context.state.pop(HOLD_KEY + channel.id, None)
            else:
                channel.hold, channel.hold_by = was.hold, was.hold_by
            self._off_later(channel, 0.0, was.timer_by, True)
            channel.overdue = was.overdue
            self._tell(channel)
            return
        on = bool(was.on)
        left = (was.until - datetime.now(UTC)).total_seconds() if was.until is not None else None
        duration = max(left, 0.001) if on and left is not None and was.timer_by == TIMER else None
        try:
            await self._switched(channel, on, self._amount_for(channel, on, was.amount), duration, was.by, force=True)
        except Exception:
            if on:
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
    ) -> ChannelState:
        """Set a channel: "on" or "off", a duty cycle for a PWM channel, optionally for some seconds.

        Raises Refused when it's held, a limit isn't over yet, or something it's never on
        together with is on, and ModuleError when the device isn't running or the module fails.

        :param by: what asked, for the record: "the user kyle", "the function Humidity PID"
        :param force: for a user's own hold and for starting and stopping: a hold and the shortest
            times don't keep it from being switched
        :param taken: called in the channel's turn once it's done, or an off is taken: one that failed is
            tried again until it works
        """
        return await self._to_the_end(number, lambda: self._switch(number, state, amount, duration, by, force, taken))

    async def follow(self, number: int, step: Callable[[ChannelState], Step | None]) -> ChannelState:
        """Switch a channel to what ``step`` says once it's its turn, or leave it for None. Raises as
        ``switch()`` does, and NotRunning when the Output isn't."""

        async def do() -> ChannelState:
            self._must_run()
            channel = self._channel(number)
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
        if not self._ready or self._instance is None:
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
    ) -> ChannelState:
        self._must_run()
        channel = self._channel(number)
        on, amount = self._wanted(channel, state, amount)
        if duration is not None:
            check_duration(duration)
            if not on:
                raise ModuleError("A time is for switching on, and is more than 0 seconds")
        try:
            await self._switched(channel, on, amount, duration, by, force)
        except Refused:
            raise
        except Exception:
            if not on and taken is not None:
                taken(channel)
            raise
        if on and not channel.on:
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
                if self._resume is not None and number in self._resume.channels:
                    # It hasn't started yet: it isn't held when it does
                    was = self._resume.channels[number]
                    was.hold, was.hold_by = None, ""
                saving = self._context.state.save(key, None, gone=True)
            else:
                if not self._ready or self._instance is None:
                    raise ModuleError(f"{self.device.name} isn't running")
                on = hold == ON
                before, channel.hold, channel.hold_by = (channel.hold, channel.hold_by), None, ""
                try:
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
            self._tell(channel)
            return channel

        channel = await self._to_the_end(number, do)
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
        self._describe(device)
        loop = asyncio.get_running_loop()
        for channel in self.channels.values():
            if channel.overdue:
                # Its off is being tried again: no limit changes that
                self._tell(channel)
                continue
            longest = channel.settings.get("max_on") or 0.0
            if not longest and channel.timer_by == LONGEST:
                # Its longest time on was taken away while it was on
                self._no_timer(channel)
            if channel.on and longest and channel.on_at is not None:
                # A longest time on that's new, or shorter now, counts from when it went on
                left = longest - (loop.time() - channel.on_at)
                ends = channel.until - datetime.now(UTC) if channel.until else None
                if ends is None or ends.total_seconds() > left:
                    self._off_later(channel, max(left, 0.0), LONGEST)
            self._tell(channel)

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
        if keep:
            # As they are once a switch under way has finished, with their timers' ends: the timers
            # themselves end with this runner
            async with self._turns.turn():
                if self._resume is not None:
                    # It never got as far as carrying on: the next one does
                    self.kept = self._resume
                elif self._started:
                    # Not of a start that never worked: that has set some channels, or none. The next one
                    # starts from the beginning too, with what's held.
                    self.kept = Resume(
                        {number: replace(channel, timer=None) for number, channel in self.channels.items()},
                        self.stopped_at,
                    )
        if not keep and not self._stopped and self._ready:
            async with self._turns.turn():
                for channel in self.channels.values():
                    wanted = channel.settings.get("shutdown", OFF)
                    if wanted == "keep":
                        continue
                    if isinstance(wanted, int | float) and not isinstance(wanted, bool):
                        on, amount = wanted > 0, float(wanted)
                    else:
                        on, amount = wanted == ON, None
                    try:
                        await self._switched(
                            channel, on, self._amount_for(channel, on, amount), None, SHUTDOWN, force=True
                        )
                    except Exception as error:
                        self.unset.append(channel.number)
                        self._context.log.error(
                            "%scouldn't be set to what it stops as: %s", _in_log(channel), reason(error)
                        )
        for channel in self.channels.values():
            self._no_timer(channel)
        return await super().stop()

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
            self._on_longest(channel.id)
        tries = channel.overdue
        loop = asyncio.get_running_loop()
        now, settings = loop.time(), channel.settings
        if channel.hold is not None and not force:
            raise Refused(f"{channel.label} is held {channel.hold} by {channel.hold_by or 'a user'}: release it first")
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
        except Exception as error:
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
                    self._off_again(channel, by, tries)
                elif not channel.on and channel.type != "amount" and by != STARTUP:
                    # Nothing would end it if it did go on: neither its time nor its longest time on.
                    # An amount isn't on or off, and 0 is another value.
                    self._off_again(channel, NOT_KNOWN, tries)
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
        channel.unsure = channel.unsure_how = False
        changed = was != on or not was_known or (channel.type != "on_off" and channel.amount != amount)
        channel.on, channel.amount, channel.by, channel.problem = on, amount, by, ""
        if on and channel.type == "pwm" and amount:
            channel.last_amount = amount
        if turning_on:
            channel.on_at = now
        elif turning_off:
            channel.off_at = now
        if changed or channel.since is None:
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
            if self._started:
                # After a switch that failed, one that works says the device is all right again
                self._all_right()
        self._tell(channel)
        return channel

    def _all_right(self) -> None:
        """Running as it should, unless a channel should be off by now and isn't."""
        late = next((channel for channel in self.channels.values() if channel.overdue), None)
        if late is None:
            self._set(RUNNING)
        else:
            self._set(ERROR, f"{_in_log(late)}{_overdue(late)}: {late.problem}")

    async def _set_module(self, channel: ChannelState, on: bool, amount: float | None, duration: float | None) -> None:
        instance = self._instance
        assert isinstance(instance, Output)
        await self._call(instance.set, SWITCH_TIMEOUT, channel.number, ON if on else OFF, amount, duration)

    async def _look(self, channel: ChannelState, just_set: bool = False, again: bool = False) -> None:
        """Ask the module what the hardware is at, where it can say.

        :param again: for an off that's tried again: what's wrong was said the first time
        """
        instance = self._instance
        if not self._reads or not isinstance(instance, Output) or not self._ready:
            return
        try:
            said = await self._call(instance.get, SWITCH_TIMEOUT, channel.number)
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
        if not differs:
            was_known, channel.unsure = channel.state != "unknown", False
            channel.unsure_how = False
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
        if just_set:
            # Right after it was set: the hardware didn't do it
            channel.problem = f"Asked {_shown(channel)}, and it reports {_reported(reported)}"
            self._context.log.log(logging.DEBUG if again else logging.ERROR, "%s%s", _in_log(channel), channel.problem)
            return
        if channel.overdue and reported:
            # It should be off and isn't: that's not something else that switched it on
            return
        # Later: something else switched it. What it is now is what's recorded.
        channel.unsure = False
        channel.on = bool(reported) if isinstance(reported, bool) else reported > 0
        if channel.type != "on_off":
            channel.amount = None if isinstance(reported, bool) else reported
        now = asyncio.get_running_loop().time()
        if channel.on:
            channel.on_at = now
        else:
            channel.off_at = channel.last_on_at = now
        channel.by, channel.since, channel.problem = OUTSIDE, datetime.now(UTC), ""
        self._no_timer(channel)
        longest = channel.settings.get("max_on") or 0.0
        if channel.on and longest:
            self._off_later(channel, longest, LONGEST)
        self._record(channel)
        self._say(channel, None, OUTSIDE)
        self._all_right()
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
            if not (channel.on or channel.overdue):
                channel.until = None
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

    def _off_again(self, channel: ChannelState, by: str, failed: int) -> None:
        """An off that didn't work: tried again until it does, something else switches the channel, or the
        Output stops. What it switches (a heater, a valve) may be on until then.

        :param failed: how many times it has been tried again already
        """
        wait = min(OFF_AGAIN * 2.0 ** min(failed, 20), OFF_AGAIN_MOST)
        self._off_later(channel, wait, by, True)
        channel.overdue = failed + 1
        if not failed:
            self._context.log.error(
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
        if self._on_channel is not None:
            self._on_channel(channel)


def check_duration(duration: float) -> None:
    """Raises ModuleError for a time that isn't one."""
    if isinstance(duration, bool) or not isinstance(duration, int | float) or not math.isfinite(duration):
        raise ModuleError("A time on is a number of seconds")
    if duration <= 0:
        raise ModuleError("A time is for switching on, and is more than 0 seconds")
    if duration > LIMIT_MAX:
        raise ModuleError(f"A time on is at most {LIMIT_MAX:g} seconds (a week)")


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


def _shown(channel: ChannelState) -> str:
    if channel.type == "on_off" or not channel.on or channel.amount is None:
        return channel.state
    return f"{channel.amount:g} %" if channel.type == "pwm" else f"{channel.amount:g}"


def _reported(said: bool | float) -> str:
    return (ON if said else OFF) if isinstance(said, bool) else f"{said:g}"
