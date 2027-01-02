"""Output channels that several Functions, users and Actions want something of.

For each channel there's one Demand (demand.py), which says what it should be at. Here that's carried
out: the channel's Output is asked to switch when the two differ, again when it couldn't be done yet
(a shortest time off, something it's never on together with, hardware that doesn't answer), and at the
moment something ends. How a channel is switched is the Output's (outputs.py).

What counts is decided in the channel's own turn, in the same moment it's switched. So a user's switch
and a Function's can't undo each other halfway.

An amount (a volume) isn't shared: it's given once, or refused.
"""

import asyncio
import logging
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from mycodo.daemon import outputs
from mycodo.daemon.context import SavedState
from mycodo.daemon.demand import (
    ASKED,
    DEFAULT,
    HAND,
    KEEP_OFF,
    LIMIT,
    OVERRIDE,
    WAITING,
    Decision,
    Demand,
    Override,
    Want,
)
from mycodo.daemon.demand import OFF as WANT_OFF
from mycodo.daemon.linked import LinkedRunner
from mycodo.daemon.outputs import (
    KEEP,
    LEFT,
    LONGEST,
    MEMBERS,
    OFF,
    ON,
    OUTSIDE,
    STARTUP,
    TIMER,
    ChannelState,
    NotRunning,
    NotSwitched,
    OutputRunner,
    Refused,
    Step,
    left_of,
)
from mycodo.daemon.runner import reason
from mycodo.module import About, Answer, ModuleError
from mycodo.services import DeviceInfo
from mycodo.services.devices import channel_label

logger = logging.getLogger(__name__)

# The saved state a manual override to off is kept in, so what was switched off to work on is still off
# when Mycodo starts again
OVERRIDE_KEY = "override:"
# Seconds after the moment something ends that it's looked at: the Output's own timer comes first
JUST_AFTER = 0.02
# Seconds before its Output's timer that a time a user gave is over here: once that timer has run out, it's
# over, and before then nothing is done about it
JUST_BEFORE = JUST_AFTER / 2
# Nothing is switched on for the last seconds of a time it's asked for
TOO_SHORT = 0.05
# What a hold on doesn't count against
ENDS_HOLD_ON = (KEEP_OFF, LIMIT)
# Whether something new was asked since a channel was last looked at, or only something happened
HAPPENED, NEW = 1, 2


@dataclass
class _Share:
    """One channel, what's wanted of it, and how far that's done."""

    channel_id: str
    device_id: str
    label: str
    type: str
    demand: Demand = field(default_factory=Demand)
    # Its shortest times on and off, in seconds
    min_on: float = 0.0
    min_off: float = 0.0
    # Whether it's sent what's asked for each time, though it's at that already: it can have missed it
    force: bool = False
    # The last request that was sent, or that needed nothing to be sent
    sent: int = 0
    # Why it isn't at what it should be yet
    waiting: str = ""
    # The same as it was found in the channel's turn: it's said once it's known what came of that
    held: str = ""
    # When that's over, where it's known
    waiting_until: float | None = None
    # When what's wanted could change by itself, as it was when the channel was last looked at in its turn
    changes: float | None = None
    # How often switching it on failed since it last worked, and when it's tried again
    failed: int = 0
    not_before: float = 0.0
    todo: int = 0
    task: "asyncio.Task[None] | None" = None
    timer: asyncio.TimerHandle | None = None
    # The end its Output was told for what it's on for, the number of the timer that made, and the duty
    # cycle asked for: None when it wasn't switched on from here
    told: tuple[float | None, int, float | None] | None = None
    # The decision that was last carried out: for a channel that can be only partly what it says it is
    carried: Decision | None = None
    # What it was last to be switched to, and the decision that couldn't be carried out for all of the outputs it
    # switches: tried again for the rest
    trying: Decision | None = None
    tried: Decision | None = None
    # The running Output it was last seen on
    runner: OutputRunner | None = None
    # How many times that had started: more once its module's process ended and it was set again
    starts: int = 0
    # When something outside Mycodo last switched it and to what, as far as that was taken up: two switches can
    # come in one tick of the clock
    outside: tuple[datetime | None, bool | None] | None = None
    # When its Output last set it to its default state as it started, as far as that was taken up
    startup: datetime | None = None
    # What was last published of it
    published: Any = None
    state: SavedState | None = None
    # An override to off that was brought back for a time, while it wasn't known what time it is: when
    # that's over is worked out once the clock is right
    unclear: Override | None = None


class Sharing:
    def __init__(
        self,
        find: Callable[[str], tuple[OutputRunner, int] | None],
        publish: Callable[[ChannelState], None],
        clock_is_right: Callable[[], bool] = lambda: True,
    ) -> None:
        """
        :param find: the running Output that has a channel, and the channel's number there
        :param publish: tells the pages that something of a channel changed
        :param clock_is_right: whether the system's clock says what time it is
        """
        self._find, self._publish, self._clock_is_right = find, publish, clock_is_right
        self._shares: dict[str, _Share] = {}
        # The Outputs whose channels are known, also those that only give amounts
        self._known: set[str] = set()
        self._stopped = False

    # What there is

    def know(self, device: DeviceInfo) -> None:
        """Take up an Output's channels with their settings, active or not."""
        self._known.add(device.id)
        there = set()
        for channel in device.channels:
            if channel.type not in ("on_off", "pwm"):
                continue
            there.add(channel.id)
            settings = channel.settings or {}
            label = channel_label(device.name, len(device.channels), channel.name, channel.number)
            share = self._shares.get(channel.id)
            order = tuple(str(one) for one in settings.get("order") or ())
            if share is None:
                share = self._shares[channel.id] = _Share(channel.id, device.id, label, channel.type)
                share.demand.default = _default(settings)
                share.demand.order = order
            else:
                share.label = label
                # Saving a setting switches nothing
                share.demand.set_default(_default(settings), _now())
                if order != share.demand.order:
                    # Except which Function decides: that's what the order is for, so the channel follows
                    share.demand.order = order
                    self._look_at(share)
            share.min_on, share.min_off = (float(settings.get(name) or 0.0) for name in ("min_on", "min_off"))
            share.force = bool(settings.get("force"))
            after = settings.get("after_max_on")
            share.demand.rest = float(after) if isinstance(after, int | float) else None
        for share in [one for one in self._shares.values() if one.device_id == device.id]:
            if share.channel_id not in there:
                self._forget(share)

    def forget(self, device_id: str) -> None:
        """An Output that was deleted."""
        self._known.discard(device_id)
        for share in self._of(device_id):
            self._forget(share)

    def knows(self, device_id: str) -> bool:
        return device_id in self._known

    def _forget(self, share: _Share) -> None:
        del self._shares[share.channel_id]
        self._end(share)

    @staticmethod
    def _end(share: _Share) -> None:
        if share.timer is not None:
            share.timer.cancel()
        if share.task is not None:
            share.task.cancel()

    async def stop(self) -> None:
        """Nothing is switched from here any more: the Outputs go to what they stop as."""
        self._stopped = True
        tasks = [share.task for share in self._shares.values() if share.task is not None]
        for share in self._shares.values():
            self._end(share)
        await asyncio.gather(*tasks, return_exceptions=True)

    def _of(self, device_id: str) -> list[_Share]:
        return [share for share in self._shares.values() if share.device_id == device_id]

    def _share(self, channel_id: str) -> _Share:
        share = self._shares.get(channel_id)
        if share is None:
            raise LookupError("There's no such channel of an Output that can be asked for")
        return share

    # Its Output starts, stops and switches

    def restore(self, device_id: str, state: SavedState) -> None:
        """An Output is about to start: with the overrides to off that were kept."""
        for share in self._of(device_id):
            share.state = state
            kept = state.get(OVERRIDE_KEY + share.channel_id)
            if not isinstance(kept, dict) or share.demand.override is not None:
                continue
            by, lasts = str(kept.get("by", "")), left_of(kept)
            if lasts is not None and not self._clock_is_right():
                # How long that was ago isn't known: it stays off until it is
                share.demand.take_over(WANT_OFF, by, _now(), None)
                share.unclear = share.demand.override
                continue
            if lasts is not None and lasts <= 0:
                self._forget_ended(share)
                continue
            share.demand.take_over(WANT_OFF, by, _now(), lasts)

    def clock_was_set(self) -> None:
        """The clock is right now, or jumped: overrides that were brought back get their end, and the
        others are saved with the time as it is now."""
        if not self._clock_is_right():
            return
        for share in self._shares.values():
            override, unclear = share.demand.override, share.unclear
            share.unclear = None
            if override is None or override.want.on or share.state is None:
                continue
            if override is unclear:
                kept = share.state.get(OVERRIDE_KEY + share.channel_id)
                lasts = left_of(kept) if isinstance(kept, dict) else None
                if lasts is not None and lasts <= 0:
                    share.demand.give_back()
                    self._forget_ended(share)
                elif lasts is not None:
                    share.demand.take_over(WANT_OFF, override.by, _now(), lasts)
            if share.demand.override is not None and share.demand.override.ends is not None:
                self._keep_saved(share)
            self._look_at(share)

    def _keep_saved(self, share: _Share) -> None:
        """Save an override again. What goes wrong with that is a line in the log."""
        saving = self._save(share)
        if saving is not None and share.state is not None:
            saving.add_done_callback(share.state.written)

    def starts_off(self, channel_id: str, held_on: bool = False, by_hand: bool = False) -> str | None:
        """For an Output that starts: what says that a channel is off now, whatever it was at or is set
        to start as. None when nothing does.

        :param held_on: it was held on, which only what ends a hold on counts against
        :param by_hand: also a user who switched it off since it began to start
        """
        share = self._shares.get(channel_id)
        if share is None:
            return None
        decision = share.demand.decide(_now())
        if decision.want.on or decision.source in ((DEFAULT, WAITING) if by_hand else (HAND, DEFAULT, WAITING)):
            return None
        if held_on and decision.source not in ENDS_HOLD_ON:
            return None
        return _by(decision)

    def overridden_off(self, channel_id: str) -> bool:
        """Whether a user's override keeps a channel off now, also one that was brought back."""
        share = self._shares.get(channel_id)
        decision = share.demand.decide(_now()) if share is not None else None
        return decision is not None and decision.source == OVERRIDE and not decision.want.on

    def is_kept_off(self, channel_id: str) -> bool:
        """Whether a Function keeps a channel off, also one that a user has on all the same for now."""
        share = self._shares.get(channel_id)
        return share is not None and bool(share.demand.kept_off_by())

    def kept_off(self, channel_id: str, by: str) -> None:
        """An Output starts a channel as off for what isn't one of those that ask: it stays so as after a switch
        by hand, unless something does ask."""
        share = self._shares.get(channel_id)
        if share is not None and share.demand.decide(_now()).source == DEFAULT:
            share.demand.switch(WANT_OFF, by, _now())

    def wants_off(self, channel_id: str, held_on: bool = False) -> str | None:
        """For an Output whose module's process ended: what says that a channel that was on is off now."""
        share = self._shares.get(channel_id)
        if share is None:
            return None
        decision = share.demand.decide(_now())
        if decision.want.on or held_on and decision.source not in ENDS_HOLD_ON:
            return None
        return _by(decision)

    def left(self, device_id: str) -> None:
        """An Output was stopped and doesn't carry on as it was. What a user switched on is over."""
        for share in self._of(device_id):
            share.demand.restarted(_now())
            share.told = None

    def ran_out(self, channel_id: str, late: bool = False) -> None:
        """A channel's longest time on is over.

        :param late: told before, and only now it's off: if it rests, it does so from now
        """
        share = self._shares.get(channel_id)
        if share is not None and (not late or share.demand.rests_until is not None):
            share.demand.ran_out(_now())

    def running(self, device_id: str) -> None:
        """An Output runs, or runs again."""
        for share in self._of(device_id):
            found = self._find(share.channel_id)
            if found is not None and (found[0] is not share.runner or found[0].starts != share.starts):
                share.runner, share.starts = found[0], found[0].starts
                self._started(share, found[0].channels[found[1]])
            self._look_at(share)

    @staticmethod
    def _started(share: _Share, channel: ChannelState) -> None:
        """Its Output set a channel as it started: to its default state, or to what it was at, with a timer
        of its own for the same end. That needn't be asked for again."""
        if not channel.on or channel.overdue or channel.off_waits:
            return
        if channel.timer is not None and channel.timer_by == TIMER:
            if share.told is None:
                return
            now = _now()
            if share.demand.decide(now).source == HAND:
                share.demand.hand_ends(channel.timer.when() - JUST_BEFORE)
                share.told = (share.demand.decide(now).until, channel.timer_number, None)
                return
        share.told = (share.told[0] if share.told is not None else None, channel.timer_number, None)

    def changed(self, channel: ChannelState) -> None:
        """Something of a channel changed: told by its Output, in the channel's turn."""
        share = self._shares.get(channel.id)
        if share is not None:
            now = _now()
            demand = share.demand
            if channel.on is not None:
                demand.is_at = Want(bool(channel.on), channel.amount if channel.on else None)
            self._forget_ended(share)
            free = not demand.controlled(now) and demand.override is None
            if channel.by in (STARTUP, LEFT) and channel.since != share.startup:
                # It started as it's set to, not as it was: what a user switched before is over. Only then:
                # it's told again with that for as long as nothing has switched it.
                share.startup = channel.since
                demand.by_hand_is_over()
            elif channel.by in (OUTSIDE, MEMBERS) and (channel.since, channel.on) != share.outside:
                share.outside = (channel.since, channel.on)
                if channel.follows and share.carried is None and demand.decide(now).source == ASKED:
                    # The first of its outputs runs now. Nobody switched it, so what an Action asked for before
                    # that still counts
                    pass
                elif free:
                    # As good as a switch by hand. Where something controls it, it's switched back.
                    timed = channel.until is not None and channel.timer_by == TIMER
                    # Without a timer its time is over just now, and it goes off in a moment
                    left = channel.timer.when() - now if channel.timer is not None else 0.0
                    lasts = left if timed else None
                    self._taken(share, channel, Want(bool(channel.on), channel.amount), channel.by, lasts)
                elif channel.by == MEMBERS and share.carried is not None and share.carried.want.on != channel.on:
                    # Not at once: two that switch the same output, and are asked for different things, would
                    # switch it to and fro as fast as it can be
                    share.not_before = now + outputs.OFF_AGAIN_MOST
                    sooner = share.timer.when() if share.timer is not None else share.not_before
                    self._later(share, min(share.not_before, sooner))
            if channel.hold == OFF and free and demand.decide(now).want.on:
                # Released later, it stays off until something switches it
                demand.switch(WANT_OFF, channel.hold_by, now)
            self._look_at(share, HAPPENED)
        for other in self._shares.values():
            if other.waiting and other is not share:
                # What it waits for can be over now
                self._look_at(other, HAPPENED)

    # Functions

    def control(self, channel_id: str, function: str, name: str, knows: bool = True) -> None:
        share = self._share(channel_id)
        share.demand.control(function, name, _now(), knows)
        self._look_at(share)

    def ask(
        self,
        channel_id: str,
        function: str,
        name: str,
        on: bool,
        amount: float | None = None,
        lasts: float | None = None,
        holds: bool = False,
        action: bool = False,
        lapses: float | None = None,
        going_on: bool = False,
    ) -> int:
        """Make a Function's request for a channel, or change it, and return its number. See ``Demand.ask()``."""
        share = self._share(channel_id)
        if amount is not None and not 0 <= amount <= 100:
            raise ValueError("A duty cycle is from 0 to 100")
        if share.type == "pwm" and on and amount is None:
            amount = self.last_amount(channel_id)
        want = Want(on, amount if share.type == "pwm" and on else None)
        number = share.demand.ask(function, name, want, _now(), lasts, holds, action, lapses, going_on)
        self._look_at(share)
        return number

    def device_of(self, channel_id: str) -> str | None:
        share = self._shares.get(channel_id)
        return share.device_id if share is not None else None

    def is_shared(self, channel_id: str) -> bool:
        """Whether a channel is one that can be asked for: on or off, or a duty cycle, not an amount."""
        return channel_id in self._shares

    def about(self, channel_id: str, function: str = "") -> About:
        """What's set for a channel. One that isn't known here takes amounts.

        :param function: who wants to know, and whether it asks for something itself
        """
        share = self._shares.get(channel_id)
        if share is None:
            found = self._find(channel_id)
            if found is None:
                return About("amount")
            channel = found[0].channels[found[1]]
            return About("amount", level=not channel.dose, reports=channel.dose and channel.reported is not None)
        decision = share.demand.decide(_now())
        override = " and ".join(decision.by) or "a user" if decision.source == OVERRIDE else ""
        asked = share.demand.asked(function, _now()) is not None
        return About(share.type, share.min_on, share.min_off, override, asked=asked)

    def wants(self, channel_id: str) -> bool | None:
        """Whether something other than a switch by hand wants a channel on now, or off. None when nothing does."""
        share = self._shares.get(channel_id)
        decision = share.demand.decide(_now()) if share is not None else None
        return None if decision is None or decision.source in (HAND, DEFAULT, WAITING) else decision.want.on

    def last_amount(self, channel_id: str) -> float:
        """The duty cycle that "on" alone means."""
        found = self._find(channel_id)
        return found[0].channels[found[1]].last_amount if found is not None else 100.0

    def type_of(self, channel_id: str) -> tuple[str, str]:
        """A channel's type, and what it's called."""
        share = self._share(channel_id)
        return share.type, share.label

    def asked(self, channel_id: str, function: str) -> bool | None:
        """Whether a Function asks for a channel to be on now, or off. None when it doesn't ask."""
        want = self._share(channel_id).demand.asked(function, _now())
        return want.on if want is not None else None

    def taken_over(self, channel_id: str, function: str, name: str, last: int) -> str:
        """Why what one of a Function's askers last asked of a channel isn't what's asked of it any more, in
        words. Nothing while it is: also while something else has the say for now, like a channel that's
        kept off, since it counts again afterwards.

        :param last: the number of what it last asked
        """
        demand, now = self._share(channel_id).demand, _now()
        decision = demand.decide(now)
        if decision.source == OVERRIDE:
            return f"{' and '.join(decision.by) or 'a user'} set a manual override"
        if demand.number(function, now) == last:
            return ""
        return self.replaced(channel_id, function, name, last) or "what it asked for has ended"

    def replaced(self, channel_id: str, function: str, name: str, last: int) -> str:
        """Who asked for something else since, in words. Nothing when nobody did, also when its time is over
        or its Output was deleted."""
        if (share := self._shares.get(channel_id)) is None:
            return ""
        demand = share.demand
        number = demand.number(function, _now())
        if number is not None:
            return "" if number == last else f"{name} asks for something else by now"
        if (taken := demand.taken_from(function)) is None:
            return ""
        how, by = taken
        return f"{by or 'a user'} switched it" if how == HAND else f"{by} asked for something else"

    def controls_only(self, function: str, channel_ids: Iterable[str]) -> None:
        """A Function that's started again with other settings controls these channels and no others."""
        these = set(channel_ids)
        for share in self._shares.values():
            if share.channel_id not in these:
                share.demand.uncontrol(function)

    def settle(self, function: str, asked: Iterable[str], kept_off: Iterable[str]) -> None:
        """A Function that was started again knows what it wants: what it asked for before and didn't now
        is over. Not what its Actions asked for."""
        asks, keeps = set(asked), set(kept_off)
        for share in self._shares.values():
            if share.channel_id not in asks:
                share.demand.withdraw(function, own=True)
            if share.channel_id not in keeps:
                share.demand.free(function)
            self._look_at(share)

    def rename(self, function: str, name: str) -> None:
        for share in self._shares.values():
            share.demand.rename(function, name)
            self._look_at(share)

    async def answer(self, channel_id: str, function: str, keep_off: bool = False) -> Answer:
        """Wait until what a Function asks of a channel is done, or it's known why it isn't.

        :param keep_off: for one that keeps it off, whatever it asks for besides
        """
        share = self._share(channel_id)
        await self._done(share)
        now = _now()
        want, decision = share.demand.asked(function, now), share.demand.decide(now)
        if keep_off:
            want = WANT_OFF
        if want is not None and (
            decision.want.on != want.on or (decision.source == OVERRIDE and decision.want.amount != want.amount)
        ):
            return Answer("waiting", _in_the_way(share, decision))
        found = self._find(channel_id)
        if found is not None and found[0].channels[found[1]].lost:
            return Answer("failed", found[0].channels[found[1]].problem)
        if share.failed:
            problem = found[0].channels[found[1]].problem if found is not None else ""
            return Answer("failed", problem or share.waiting)
        if want is not None and not want.on and not share.waiting and found is not None:
            # Its Output is at it, which isn't done yet: nothing else may count on it
            channel = found[0].channels[found[1]]
            if channel.off_waits and not channel.overdue:
                left = channel.timer.when() - now if channel.timer is not None else 0.0
                why = f"{share.label} stays on for {max(left, 0.0):.0f} s more: its shortest time on isn't over"
                return Answer("waiting", why, going_off=True)
            if channel.overdue or channel.may_be_on is not False:
                return Answer("failed", channel.problem or f"It isn't known whether {share.label} is off")
        return Answer("waiting" if share.waiting else "done", share.waiting)

    def is_on(self, channel_id: str) -> bool | None:
        """Whether a channel is on, as its Output says. None when it can't say, or isn't activated."""
        found = self._find(channel_id)
        channel = found[0].channels[found[1]] if found is not None else None
        return channel.on if channel is not None and channel.state != "unknown" else None

    def goes_off(self, channel_id: str) -> bool:
        """Whether a channel is to be off, with all that's asked of it, and its Output is at it for the first
        time. One that failed before can fail for hours."""
        share, found = self._share(channel_id), self._find(channel_id)
        if share.failed or found is None or found[0].channels[found[1]].overdue:
            return False
        decision = share.demand.decide(_now())
        return not (decision.want.on or decision.stays)

    def withdraw(self, channel_id: str, function: str) -> None:
        share = self._share(channel_id)
        share.demand.withdraw(function)
        self._look_at(share)

    def stand_down(self, channel_id: str, function: str) -> None:
        """A Function wants no say over a channel for now: its request ends, and it doesn't control it. What
        one of its Actions asked for stays, and what it keeps off."""
        share = self._share(channel_id)
        share.demand.withdraw(function, own=True)
        share.demand.uncontrol(function)
        self._look_at(share)

    def end_actions(self, function: str) -> None:
        """End what a Function's Actions asked for. What it asks for itself stays."""
        for share in self._shares.values():
            share.demand.end_actions(function)
            self._look_at(share)

    def lapse(self, function: str, after: float) -> None:
        """End all a Function asks for after some seconds, unless it asks again before."""
        for share in self._shares.values():
            share.demand.lapse(function, _now() + after)
            self._look_at(share)

    def keep_off(self, channel_id: str, function: str, name: str, why: str) -> None:
        share = self._share(channel_id)
        share.demand.keep_off(function, name, why)
        self._look_at(share)

    def keep_off_first(
        self, channel_ids: Iterable[str], function: str, name: str, why: str, anew: bool = False
    ) -> None:
        """Keep channels off before the Function that can do so has run. Not a channel that isn't there any more.

        :param anew: this is why, whatever it gave as its reason before. Otherwise that stays: it's started again
        """
        for channel_id in channel_ids:
            share = self._shares.get(channel_id)
            if share is not None and (anew or function not in share.demand.kept_off_by()):
                self.keep_off(channel_id, function, name, why)

    def free(self, channel_id: str, function: str) -> None:
        share = self._share(channel_id)
        share.demand.free(function)
        self._look_at(share)

    def leave(self, function: str, failed: bool = False) -> None:
        """A Function doesn't work any more: all its requests end. See ``Demand.leave()``."""
        for share in self._shares.values():
            share.demand.leave(function, failed)
            self._look_at(share)

    # Users

    def controlled_by(self, channel_id: str) -> str:
        """What a switch by hand wouldn't last against, by name. Empty when nothing controls the channel."""
        share = self._shares.get(channel_id)
        return " and ".join(share.demand.controllers(_now())) if share is not None else ""

    def taken(
        self, channel_id: str, on: bool, amount: float | None, by: str, lasts: float | None = None
    ) -> Callable[[ChannelState], None] | None:
        """What an Output calls in the channel's turn, once it has switched it by hand."""
        share = self._shares.get(channel_id)
        if share is None:
            return None
        want = Want(on, amount if share.type == "pwm" and on else None)
        return lambda channel: self._taken(share, channel, want, by, lasts)

    def _taken(self, share: _Share, channel: ChannelState, want: Want, by: str, lasts: float | None) -> None:
        now = _now()
        if share.demand.controlled(now):
            # A Function took it over in that moment: it's switched to what that wants
            return
        if want.on and share.type == "pwm" and channel.on:
            # What it went to: "on" is the last duty cycle it had when its turn came, not when it was asked
            want = Want(True, channel.amount)
        if lasts is not None and channel.timer is not None:
            # Its Output's own timer says when it ends. When that has run out, it's over here too.
            lasts = max(min(lasts, channel.timer.when() - now - JUST_BEFORE), 0.0)
        share.demand.switch(want, by, now, lasts)
        decision = share.demand.decide(now)
        share.told = (decision.until, channel.timer_number, want.amount) if want.on else None
        _has_carried(share, decision, channel)
        self._forget_ended(share)

    async def take_over(
        self,
        channel_id: str,
        on: bool,
        amount: float | None,
        by: str,
        lasts: float | None = None,
        despite: Iterable[str] = (),
    ) -> None:
        """Start a manual override, or change it, and wait until it's done or it's known why it isn't yet.

        Raises Refused when something keeps the channel off that the user wasn't told about.
        """
        share, despite = self._share(channel_id), frozenset(despite)
        why = [
            f"{name} ({why})"
            for function, (name, why) in share.demand.kept_off_by().items()
            if on and function not in despite
        ]
        if why:
            raise Refused(f"{share.label} is kept off by {' and '.join(why)}")
        want = Want(on, amount if share.type == "pwm" and on else None)
        share.demand.take_over(want, by, _now(), lasts, despite)
        saving = self._save(share)
        await self._done(share)
        await self._saved(
            saving,
            f"{share.label} is overridden, but that couldn't be saved, so it's forgotten when Mycodo is started again",
        )

    async def give_back(self, channel_id: str) -> None:
        """End a manual override."""
        share = self._share(channel_id)
        share.demand.give_back()
        saving = self._save(share)
        await self._done(share)
        await self._saved(
            saving,
            f"{share.label} is given back, but that couldn't be saved: it can be off again after Mycodo's next start",
        )

    async def allow(self, channel_id: str) -> None:
        """A user says that a channel that's off since its longest time on can go on again."""
        share = self._share(channel_id)
        share.demand.end_limit()
        await self._done(share)

    async def _done(self, share: _Share) -> None:
        self._look_at(share)
        if share.task is not None:
            await asyncio.wait({share.task})

    def _save(self, share: _Share) -> "Future[None] | None":
        """Keep an override to off over a restart. One to on isn't: how long that takes isn't known."""
        if share.state is None:
            return None
        key, override = OVERRIDE_KEY + share.channel_id, share.demand.override
        if override is not None and not override.want.on:
            lasts = None if override.ends is None else override.ends - _now()
            at, right = datetime.now(UTC).isoformat(), self._clock_is_right()
            return share.state.save(key, {"by": override.by, "at": at, "lasts": lasts, "clock": right})
        return share.state.save(key, None, gone=True) if key in share.state else None

    @staticmethod
    async def _saved(saving: "Future[None] | None", or_say: str) -> None:
        """Wait until something is saved, or raise what the user is told when it can't be."""
        if saving is None:
            return
        try:
            await asyncio.shield(asyncio.wrap_future(saving))
        except Exception as error:
            raise ModuleError(f"{or_say}: {reason(error)}") from error

    @staticmethod
    def _forget_ended(share: _Share) -> None:
        """An override that ended, however it did, isn't kept: it would be back at the next start."""
        share.demand.forget_ended(_now())
        key, override = OVERRIDE_KEY + share.channel_id, share.demand.override
        if (override is None or override.want.on) and share.state is not None and key in share.state:
            del share.state[key]

    # Carrying it out

    def look_again(self, channel_id: str) -> None:
        """What kept a channel from being what it should be can be over, however soon after that."""
        share = self._shares.get(channel_id)
        if share is not None:
            share.not_before = 0.0
            self._look_at(share)

    def _look_at(self, share: _Share, what: int = NEW) -> None:
        """See that a channel is at what it should be, soon and in the background."""
        if self._stopped or self._shares.get(share.channel_id) is not share:
            return
        if what == HAPPENED and _now() < share.not_before:
            return
        share.todo = max(share.todo, what)
        if share.task is None:
            share.task = asyncio.create_task(self._work(share), name=f"share-{share.channel_id}")

    async def _work(self, share: _Share) -> None:
        try:
            while share.todo:
                share.todo = 0
                await self._once(share)
        except Exception:
            logger.exception("%s couldn't be brought to what it should be at", share.label)
            self._later(share, _now() + outputs.OFF_AGAIN_MOST)
        finally:
            share.task = None

    async def _once(self, share: _Share) -> None:
        again: float | None = None
        until: float | None = None
        before, share.changes = share.waiting, None
        found = self._find(share.channel_id)
        try:
            if found is None:
                raise NotRunning("Its Output isn't running")
            await found[0].follow(found[1], lambda channel: self._step(share, channel))
        except NotRunning as error:
            # Looked at again when it runs
            share.waiting = str(error)
        except Refused as error:
            wait = error.wait if error.wait is not None else (outputs.START_AGAIN if error.passes else None)
            again = _now() + (outputs.OFF_AGAIN_MOST if wait is None else wait + JUST_AFTER)
            if before != error.about:
                logger.info("%s", error)
            share.waiting = error.about
            if error.wait is not None and error.about != str(error):
                until = _now() + error.wait
            if isinstance(error, NotSwitched):
                # As after a failure: that it's told about, by itself and by those it did switch, is no reason to
                # look again at once
                share.tried, share.not_before = share.trying, again
                if share.todo == HAPPENED:
                    share.todo = 0
                if error.rest_done and found is not None and self.wants(share.channel_id) is None:
                    # Nobody but a user asked for it, and the others were switched since: they stay as they are
                    channel = found[0].channels[found[1]]
                    if isinstance(found[0], LinkedRunner):
                        found[0].keep_on(channel)
                    self._taken(share, channel, Want(bool(channel.on), channel.amount), MEMBERS, None)
                    share.tried, share.not_before, share.waiting, again = None, 0.0, "", None
        except Exception as error:
            # Said by the Output, on the channel and in its log. An off is tried again there.
            share.failed += 1
            share.waiting = reason(error)
            wait = min(outputs.START_AGAIN * 2.0 ** min(share.failed - 1, 20), outputs.OFF_AGAIN_MOST)
            share.not_before = again = _now() + wait
            if share.todo == HAPPENED:
                # That it failed is what happened
                share.todo = 0
        else:
            share.failed, share.waiting, share.tried = 0, share.held, None
            if share.not_before > _now():
                # Set back by hand as its turn ended (changed()): that's looked at then, and not before
                again = share.not_before
        if until is None or share.waiting_until is None or abs(until - share.waiting_until) > 0.5:
            share.waiting_until = until
        now = _now()
        self._forget_ended(share)
        decision = share.demand.decide(now)
        # The time from its turn counts too: when that has passed since, it's looked at once more
        times = [time + JUST_AFTER for time in (decision.again, share.changes) if time is not None]
        self._later(share, min(times if again is None else [*times, again], default=None))
        told = (
            decision,
            (share.waiting, share.waiting_until),
            share.demand.override,
            share.demand.kept_off_by(),
            share.demand.held_back(now),
        )
        if told != share.published:
            share.published = told
            if found is not None:
                self._publish(found[0].channels[found[1]])

    def _later(self, share: _Share, at: float | None) -> None:
        if share.timer is not None:
            share.timer.cancel()
        share.timer = None
        if at is not None and not self._stopped:
            share.timer = asyncio.get_running_loop().call_at(at, self._look_at, share)

    def _step(self, share: _Share, channel: ChannelState) -> Step | None:
        """What to switch a channel to now, or None when it's at what it should be. In its turn."""
        now = _now()
        decision = share.demand.decide(now)
        want, share.held, share.changes = decision.want, "", decision.again
        # It's looked at now, however soon after a failure: what happens while it's switched counts again
        share.not_before = 0.0
        if channel.follows and channel.on is None and decision.source in (DEFAULT, WAITING):
            # Nothing is known yet of the outputs it switches: they have default states of their own
            return None
        if decision.stays:
            # It's left as it is
            return None
        # Some of the outputs it switches aren't what it is. That's put right by a new request, not by itself:
        # a user can have switched one of them
        anew = channel.partly and _is_new(decision, share.carried)
        # Also when one of them would go off at an end from before the restart, though it's asked for now
        anew = anew or (channel.ending and want.on and decision.source in (ASKED, OVERRIDE))
        # One that's sent it each time it's asked for
        anew = anew or (share.force and _request(decision, channel) > share.sent)
        rest = share.tried is not None and not _is_new(decision, share.tried)
        if channel.follows and share.carried is not None and share.carried.want.on and not want.on:
            # The end of the time it was on for, which its Output's timer has tried already
            rest = rest or decision.number == share.carried.number
        share.trying = decision
        if channel.hold is not None:
            if channel.hold == ON and decision.source in ENDS_HOLD_ON:
                # A hold on doesn't count against what keeps it off
                return Step(False, by=_by(decision), release=True)
            if (channel.hold == ON) != want.on:
                share.held = f"It's held {channel.hold} by {channel.hold_by or 'a user'}"
            return None
        if not want.on:
            share.told = None
            if channel.overdue or channel.off_waits:
                # Its Output is at it
                return None
            if channel.on is False and not channel.unsure and not anew:
                _has_carried(share, decision, channel)
                return None

            def is_off(channel: ChannelState) -> None:
                _has_carried(share, decision, channel)

            return Step(False, by=_by(decision), again=rest, done=is_off)
        if channel.overdue and (share.failed or channel.timer_by == LONGEST):
            raise Refused(f"{share.label} is switched off first: that failed, and is tried again", wait=1.0)
        if (
            channel.on
            and not channel.overdue
            and not channel.unsure_how
            and share.told is not None
            and share.told[:2] == (decision.until, channel.timer_number)
            # What was asked for just now isn't asked for again, whatever its Output made of it
            and want.amount in (None, channel.amount, share.told[2])
            and not anew
        ):
            # It's what's asked already. What's switched by hand from here on is later than this request
            _has_carried(share, decision, channel)
            return None

        def done(channel: ChannelState) -> None:
            share.told = (decision.until, channel.timer_number, want.amount) if channel.on else None
            _has_carried(share, decision, channel)

        lasts = None if decision.until is None else decision.until - now
        if lasts is not None and lasts < TOO_SHORT:
            return None
        return Step(True, want.amount, lasts, _by(decision), again=share.failed > 0 or rest, done=done)

    # For the pages

    def describe(self, channel_id: str) -> dict[str, Any] | None:
        """Who wants what of a channel, as plain values. None for one that isn't shared."""
        share = self._shares.get(channel_id)
        if share is None:
            return None
        now, demand = _now(), share.demand
        decision, override = demand.decide(now), demand.override
        if override is not None and override.ends is not None and override.ends <= now:
            override = None
        rest = demand.rests_until
        found = self._find(channel_id)
        channel = found[0].channels[found[1]] if found is not None else None
        waiting = share.waiting
        if channel is not None and not channel.problem and channel.state == (ON if decision.want.on else OFF):
            # It's there by now: nothing is in the way any more
            waiting = ""
        return {
            "state": ON if decision.want.on else OFF,
            "amount": decision.want.amount,
            "source": decision.source,
            "by": list(decision.by),
            "waiting": waiting,
            "waiting_until": _shown_time(share.waiting_until, now) if waiting else None,
            "controlled": demand.controlled(now),
            "controllers": demand.controllers(now),
            "asking": demand.asking(now),
            "kept_off_by": [
                {"function": function, "name": name, "why": why}
                for function, (name, why) in demand.kept_off_by().items()
            ],
            "override": None
            if override is None
            else {
                "state": ON if override.want.on else OFF,
                "amount": override.want.amount,
                "by": override.by,
                "until": _shown_time(override.ends, now),
            },
            # Off since its longest time on, though something wants it on: until then, or until a user says so
            "held_back": demand.held_back(now),
            "rests_until": _shown_time(rest, now) if rest is not None else None,
        }


def _is_new(decision: Decision, before: Decision | None) -> bool:
    """Whether what a channel should be at was asked for since something else was carried out."""
    if before is None or decision.number > before.number or decision.want.on != before.want.on:
        return True
    return decision.source in (KEEP_OFF, LIMIT) and decision.source != before.source


def _request(decision: Decision, channel: ChannelState) -> int:
    """Which request it's for, for a channel that's sent what's asked for each time. One that switches others isn't
    switched again by a Function that asks for the same in each run: a user can have switched one of them."""
    return decision.number if channel.follows else decision.last


def _has_carried(share: _Share, decision: Decision, channel: ChannelState) -> None:
    share.carried = decision
    # Its Output can have told of a later one while it was at this one
    share.sent = max(share.sent, _request(decision, channel))


def _in_the_way(share: _Share, decision: Decision) -> str:
    """Why a channel isn't at what a Function asks for, though nothing is wrong with it."""
    names = " and ".join(decision.by)
    if decision.source == KEEP_OFF:
        return f"{share.label} is kept off by {names}"
    if decision.source == LIMIT:
        return f"{share.label} is off since its longest time on was over"
    if decision.source == OVERRIDE:
        return f"{share.label} is overridden by {names or 'a user'}"
    return f"{share.label} is {ON if decision.want.on else OFF}: that's what {names or 'something else'} asks for"


def _now() -> float:
    return asyncio.get_running_loop().time()


def _shown_time(at: float | None, now: float) -> str | None:
    return None if at is None else (datetime.now(UTC) + timedelta(seconds=at - now)).isoformat()


def _default(settings: dict[str, Any]) -> Want | None:
    """What a channel's default state asks for: "on", "off" or a duty cycle. None for one that's left as it is."""
    setting = settings.get("default", OFF)
    if setting == KEEP:
        return None
    if isinstance(setting, int | float) and not isinstance(setting, bool):
        return Want(True, float(setting)) if setting > 0 else WANT_OFF
    return Want(True) if setting == ON else WANT_OFF


def _by(decision: Decision) -> str:
    """What a channel is switched by, where that's said."""
    names = " and ".join(decision.by)
    return {
        LIMIT: LONGEST,
        OVERRIDE: f"{names or 'a user'}, as a manual override",
        KEEP_OFF: f"{names}, which keeps it off",
        ASKED: names or "a Function that doesn't ask any more",
        WAITING: f"its default state, while {names} waits",
        HAND: names,
        DEFAULT: "its default state",
    }[decision.source]
