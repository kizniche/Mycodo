"""An Output that switches others: "All lights".

It has no hardware. Each of its outputs is switched as a user would do it, by its own Output, with its
limits, and refused where a Function controls it. What this one is at follows from what they are at:
any of them can be switched by itself, and this one then says so at once.

One that couldn't be switched doesn't keep the others from it. This one is ``partly`` what it says it is then,
and what's asked of it anew is done though it's in that state already. While something still asks for the same,
only those that weren't switched are tried again: the others may have been switched by a user since.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mycodo.daemon import outputs
from mycodo.daemon.context import OUTPUT_TIMEOUT
from mycodo.daemon.outputs import (
    ENDS_KEY,
    HOLD_KEY,
    LONGEST,
    MEMBERS,
    OFF,
    ON,
    STARTUP,
    TIMER,
    ChannelState,
    NotSwitched,
    OutputRunner,
    Refused,
    is_held_off,
)
from mycodo.daemon.runner import reason
from mycodo.services.linked import ALL, ANY, FIRST, Link, links

__all__ = ["ALL", "ANY", "FIRST", "LinkedRunner", "Others"]

# Seconds at the least before one that couldn't be switched is tried again
LEAST_WAIT = 1.0


@dataclass(frozen=True)
class Others:
    """The other Outputs' channels, for one that switches them: the daemon's."""

    # Switches a channel by its ID: on or off, by what, and whether that's tried again. Raises why it can't be
    switch: Callable[[str, str, str, bool], Awaitable[Any]]
    # What a channel is at. None while its Output isn't running
    state: Callable[[str], ChannelState | None]
    # What a channel is called, also while its Output isn't running
    name: Callable[[str], str]
    # Whether Mycodo is stopping: each Output sets its own channels then
    stopping: Callable[[], bool]
    # What Functions, an override or a limit want of a channel now. None when it's nobody's but the user's
    wanted: Callable[[str], bool | None]
    # Whether a channel's Output is only being started, or started again: what it's at is known in a moment
    starting: Callable[[str], bool]
    # Has what's asked of a channel looked at once more, also soon after it couldn't be done
    look_again: Callable[[str], None]


@dataclass(frozen=True)
class _Wrong:
    """Why one of them wasn't switched, and the seconds until it can be, where that's known."""

    why: str
    wait: float | None
    # Kept as it is by a hold, a limit, or something it's never on together with: nothing failed
    refused: bool


class LinkedRunner(OutputRunner):
    def __init__(self, *args: Any, others: Others, **more: Any) -> None:
        super().__init__(*args, **more)
        self._others = others
        self.links: list[Link] = links(self.device.options)
        self._counts = str(self.device.options.get("counts") or ANY)
        # What this one was last switched to, also when that couldn't be done, and why one of them isn't that, by
        # its channel's ID, until it is
        self._last: bool | None = None
        self._not_done: dict[str, str] = {}
        # Those that were known when this one last followed them
        self._counted: set[str] = set()
        # The seconds until the first of those that weren't switched can be, and what tries them again then
        self._rest_wait = 0.0
        self._rest_later: asyncio.TimerHandle | None = None
        # Whether it's the same request once more, of which only the rest is done
        self._rest = False
        # Those that nothing was known of when it was last looked: their Outputs didn't run
        self._unknown: set[str] = set()
        self._to_look = False
        for channel in self.channels.values():
            channel.follows = True

    @property
    def held_off(self) -> bool:
        """Whether it's held off, also from before it was started."""
        holds = [self._context.state.get(HOLD_KEY + channel.id) for channel in self.channels.values()]
        return any(is_held_off(hold) for hold in holds)

    def switches(self, channel_id: str) -> bool:
        return any(link.channel_id == channel_id for link in self.links)

    # What it's at

    def _at(self, link: Link) -> bool | None:
        """Whether one of them is as it is when this one is on. None when that isn't known."""
        channel = self._others.state(link.channel_id)
        if channel is None or channel.state == "unknown":
            return None
        # One that's off as soon as its shortest time on is over was switched off already. Not one whose off
        # failed: that's on
        off_soon = channel.off_waits and not channel.overdue
        return (bool(channel.on) and not off_soon) != link.invert

    def _is_on(self) -> bool | None:
        """What this one is at, from what's known of them. None when nothing is."""
        each = [self._at(link) for link in self.links]
        if self._counts == FIRST:
            return each[0] if each else None
        known = [one for one in each if one is not None]
        if not known:
            return None
        return all(known) if self._counts == ALL else any(known)

    def _any_on(self) -> bool:
        """Whether any of them is still on, or off for an inverted one, as when this one is on. One that's off as
        soon as its shortest time on is over is on until then, and one that switches others until those are off."""
        for link in self.links:
            channel = self._others.state(link.channel_id)
            if channel is None or channel.state == "unknown":
                continue
            if bool(channel.on) != link.invert or (channel.lingers and not link.invert):
                return True
        return False

    def _take_note(self, channel: ChannelState, on: bool | None) -> None:
        """Whether they're all as this one is, and which one isn't what it was switched to."""
        at = {link.channel_id: self._at(link) for link in self.links}
        # One that switches others itself can be only partly what it says
        states = [self._others.state(link.channel_id) for link in self.links]
        inner = any(state is not None and state.partly for state in states)
        channel.partly = on is not None and (inner or any(one != on for one in at.values()))
        self._not_done = {one: why for one, why in self._not_done.items() if at.get(one) != self._last}
        channel.problem = ". ".join(self._not_done.values())
        before, channel.lingers = channel.lingers, self._any_on()
        if before and not channel.lingers:
            # What it's never on together with waits from when the last one went off
            channel.last_on_at = asyncio.get_running_loop().time()

    def outputs_changed(self) -> None:
        """Something of one of them changed, or its Output runs or doesn't any more."""
        if self._to_look or not self._started or self._stopped or self._closing:
            return
        self._to_look = True
        task = asyncio.create_task(self._look_soon(), name=f"linked-{self.device.id}")
        self._timed.add(task)
        task.add_done_callback(self._timed.discard)

    async def _look_soon(self) -> None:
        """In its turn: not while it's switching them itself."""
        for channel in self.channels.values():
            async with self._turns.turn(channel.number, first=True):
                self._to_look = False
                if not self._started or self._stopped or self._closing:
                    return
                if any(link.channel_id in self._counted and self._comes(link) for link in self.links):
                    # What it was at counts until it's there again: it isn't off meanwhile
                    self._unknown |= {link.channel_id for link in self.links if self._at(link) is None}
                    return
                if not self._is_ending(channel):
                    return
                await self._switch_late(channel)
                self._follow(channel)

    def _comes(self, link: Link) -> bool:
        return self._at(link) is None and self._others.starting(link.channel_id)

    async def _switch_late(self, channel: ChannelState) -> None:
        """One whose Output starts only now gets what's still asked of this one, by a Function or an override, and
        is off while this one is held off. Not what a user switched it to some time ago, and not one that carries on
        as it was."""
        before, self._unknown = self._unknown, {link.channel_id for link in self.links if self._at(link) is None}
        came = before - self._unknown
        wanted = False if channel.hold == OFF else self._others.wanted(channel.id)
        if wanted is None or channel.hold == ON:
            return
        if channel.hold is None and channel.on != wanted:
            # It isn't yet what's asked, since it can't be: it's never on together with something that's on, or a
            # shortest time isn't over. All of them are switched once it can.
            if came:
                self._others.look_again(channel.id)
            return
        late = []
        for link in self.links:
            state = self._others.state(link.channel_id)
            if link.channel_id not in came or state is None or not state.by.startswith(STARTUP):
                continue
            # A hold switches nothing on by itself: an inverted one is what it's set to start as
            if self._at(link) != wanted and not (channel.hold == OFF and link.invert):
                late.append(link)
        if late:
            self._last = wanted
            await self._switch_these(late, wanted)

    async def _switch_these(self, these: list[Link], on: bool, again: bool = False) -> None:
        """At the same time: one that takes long, or doesn't answer, doesn't hold up the others.

        :param again: they couldn't be switched before, which was said then
        """
        for link in these:
            self._not_done.pop(link.channel_id, None)

        async def switch(some: list[Link]) -> dict[Link, _Wrong]:
            results = await asyncio.gather(*(self._switch_one(link, on, again) for link in some))
            return {link: wrong for link, wrong in zip(some, results, strict=True) if wrong is not None}

        failed = await switch(these)
        # One that goes on as another goes off can be one that's never on together with it: now it can be on
        refused = [link for link, wrong in failed.items() if wrong.refused and link.invert != on]
        if refused and any(link.invert == on for link in these):
            for link in refused:
                del failed[link]
            failed |= await switch(refused)
        self._not_done |= {link.channel_id: wrong.why for link, wrong in failed.items()}
        self._no_rest_later()
        if self._not_done:
            waits = [wrong.wait for wrong in failed.values() if wrong.wait is not None]
            self._do_the_rest_in(min(waits, default=outputs.OFF_AGAIN_MOST))

    def _do_the_rest_in(self, seconds: float) -> None:
        self._no_rest_later()
        self._rest_wait = max(seconds, min(LEAST_WAIT, outputs.OFF_AGAIN_MOST))
        self._rest_later = asyncio.get_running_loop().call_later(self._rest_wait, self._rest_soon)

    def _no_rest_later(self) -> None:
        if self._rest_later is not None:
            self._rest_later.cancel()
            self._rest_later = None

    def _rest_soon(self) -> None:
        self._rest_later = None
        task = asyncio.create_task(self._do_the_rest(), name=f"linked-rest-{self.device.id}")
        self._timed.add(task)
        task.add_done_callback(self._timed.discard)

    async def _do_the_rest(self) -> None:
        """Try those again that couldn't be switched, while something still asks for it. When this one isn't what's
        asked at all, that's asked of it again (sharing.py), and nothing is to do here."""
        for channel in self.channels.values():
            async with self._turns.turn(channel.number):
                if not self._started or self._stopped or self._closing:
                    return
                rest = [link for link in self.links if link.channel_id in self._not_done]
                if not rest:
                    return
                asked = self._others.wanted(channel.id) if channel.hold is None else None
                if channel.on is not None and channel.on == self._last == asked:
                    await self._switch_these(rest, channel.on, again=True)
                    self._follow(channel)
                else:
                    # It can be asked again: by a Function that's only being started again, for one
                    self._do_the_rest_in(outputs.OFF_AGAIN_MOST)

    def keep_on(self, channel: ChannelState) -> None:
        """It stays on after the time it was on for, since others of them were switched on meanwhile."""
        self._keep_to_the_longest(channel)
        self._tell(channel)

    def _follow(self, channel: ChannelState) -> None:
        """Take over what follows from what they're at."""
        on, before = self._is_on(), self._shown(channel)
        self._counted = {link.channel_id for link in self.links if self._at(link) is not None}
        self._take_note(channel, on)
        if on is None:
            channel.lost = channel.on is not None
        elif on != channel.on:
            self._has_changed(channel, on)
        else:
            channel.lost = False
        # One whose Output isn't active has nothing to say
        all_known = all(
            link.channel_id in self._counted
            or (self._others.state(link.channel_id) is None and not self._others.starting(link.channel_id))
            for link in self.links
        )
        if channel.on is False and not channel.lingers and all_known and channel.timer is not None:
            # None of them is on any more: one that's switched on later isn't for the time that was left
            self._no_timer(channel)
        if channel.state != before[0]:
            self._record(channel)
            self._say(channel, None, MEMBERS)
        if self._shown(channel) != before:
            self._tell(channel)

    @staticmethod
    def _shown(channel: ChannelState) -> tuple[Any, ...]:
        return channel.state, channel.partly, channel.lingers, channel.problem, channel.until

    def _has_changed(self, channel: ChannelState, on: bool) -> None:
        now = asyncio.get_running_loop().time()
        channel.on, channel.lost, channel.by, channel.since = on, False, MEMBERS, datetime.now(UTC)
        if on:
            channel.on_at = now
            longest = channel.settings.get("max_on") or 0.0
            if longest and channel.timer is None:
                self._off_later(channel, longest, LONGEST)
        else:
            # A timer stays while some are still on: that's for how long they were to be
            channel.off_at = channel.last_on_at = now

    # Starting and stopping it switches nothing by itself

    def _how_it_starts(
        self, channel: ChannelState, was: ChannelState | None
    ) -> tuple[bool, ChannelState, Callable[[], Awaitable[None]]]:
        async def start() -> None:
            channel.hold, channel.hold_by = None, ""
            self._unknown = {link.channel_id for link in self.links if self._at(link) is None}
            if was is not None and (was.on is not None or was.asked_off):
                self._as_it_was(channel, was)
                channel.hold, channel.hold_by = was.hold, was.hold_by
                if was.until is not None or was.overdue:
                    left = (was.until - datetime.now(UTC)).total_seconds() if was.until is not None else 0.0
                    self._off_later(channel, max(left, 0.0), was.timer_by, was.timer_by not in (TIMER, LONGEST))
                self._keep_to_the_longest(channel)
            elif (held := self._context.state.get(HOLD_KEY + channel.id)) is not None:
                if is_held_off(held):
                    channel.hold, channel.hold_by = OFF, str(held.get("by", ""))
                    # What was held off to work on isn't on when Mycodo starts, whatever each is set to start as.
                    # Those that start with it start as off (Daemon._kept_off): these ran already.
                    self._unknown = {link.channel_id for link in self.links}
                    await self._switch_late(channel)
                else:
                    self._context.state.pop(HOLD_KEY + channel.id, None)
            if was is None and isinstance(kept := self._context.state.get(ENDS_KEY + channel.id), dict):
                # They were on for a time as Mycodo stopped. Where they're left as they are, that goes on.
                self._unclear[channel.number] = kept
            if self._is_ending(channel):
                self._follow(channel)
            self._tell(channel)

        return False, channel, start

    async def _shut_down(self) -> None:
        self._no_rest_later()
        if not self._others.stopping():
            await super()._shut_down()
            # Each of them is what somebody makes of it from here on: activating this one again switches nothing
            for channel in self.channels.values():
                self._context.state.pop(ENDS_KEY + channel.id, None)

    def _is_ending(self, channel: ChannelState) -> bool:
        """Has it go off when a time ends that was saved, once all of them have started: it can be over already, and
        they couldn't be switched before. False until then. What it's at isn't said either: on without an end would
        be as good as switched on by hand for good."""
        if channel.timer is None and (kept := self._unclear.get(channel.number)) is not None:
            self._goes_on_ending(channel, kept)
            return channel.timer is not None
        return True

    def _goes_on_ending(self, channel: ChannelState, kept: dict[str, Any]) -> None:
        if any(self._comes(link) for link in self.links):
            self._no_timer(channel)
            self._unclear[channel.number] = kept
        else:
            super()._goes_on_ending(channel, kept)

    def _not_as_it_stops(self, channel: ChannelState) -> None:
        """Each of them that couldn't be switched is looked after by its own Output."""

    # Switching it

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
        self._rest = again and on == self._last
        return await super()._switched(channel, on, amount, duration, by, force, again)

    async def _set_module(self, channel: ChannelState, on: bool, amount: float | None, duration: float | None) -> None:
        rest = [link for link in self.links if link.channel_id in self._not_done] if self._rest else []
        self._last = on
        await self._switch_these(rest or self.links, on, again=bool(rest))
        done = self._is_on() == on
        self._take_note(channel, on if done else channel.on)
        if not done:
            what = f"{channel.label} isn't {ON if on else OFF}"
            raise NotSwitched(
                f"{what}. {channel.problem}" if channel.problem else what,
                wait=self._rest_wait if self._not_done else None,
                rest_done=bool(rest) and not self._not_done,
            )

    async def _switch_one(self, link: Link, on: bool, again: bool) -> "_Wrong | None":
        """Returns what's wrong when it isn't what it should be afterwards."""
        wanted, name = ON if on != link.invert else OFF, self._others.name(link.channel_id)
        channel, wait, refused = self._others.state(link.channel_id), None, False
        # One that switches others itself has its answer when the last of those has
        most = OUTPUT_TIMEOUT * 2 if channel is not None and channel.follows else OUTPUT_TIMEOUT
        try:
            async with asyncio.timeout(most):
                await self._others.switch(link.channel_id, wanted, f"the output {self.device.name}", again)
        except TimeoutError:
            why = f"it wasn't switched in {most:g} seconds"
        except Exception as error:
            why = reason(error)
            if isinstance(error, Refused):
                wait, refused = error.wait, True
        else:
            return None
        if self._at(link) == on:
            # Something else has it there already
            return None
        return _Wrong(why if name in why else f"{name} wasn't switched {wanted}: {why}", wait, refused)

    async def _look(self, channel: ChannelState, just_set: bool = False, again: bool = False) -> None:
        self._take_note(channel, channel.on)
