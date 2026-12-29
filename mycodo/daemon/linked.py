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
)
from mycodo.daemon.runner import reason
from mycodo.services.linked import ALL, ANY, FIRST, Link, links

__all__ = ["ALL", "ANY", "FIRST", "LinkedRunner", "Others"]

# Seconds at the least before one that couldn't be switched is tried again
LEAST_WAIT = 1.0


@dataclass(frozen=True)
class Others:
    """The other Outputs' channels, for one that switches them: the daemon's."""

    # Switches a channel by its ID: on or off, and by what. Raises why it can't be
    switch: Callable[[str, str, str], Awaitable[Any]]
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
        soon as its shortest time on is over is on until then."""
        for link in self.links:
            channel = self._others.state(link.channel_id)
            if channel is not None and channel.state != "unknown" and bool(channel.on) != link.invert:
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
                await self._switch_late(channel)
                self._follow(channel)

    def _comes(self, link: Link) -> bool:
        return self._at(link) is None and self._others.starting(link.channel_id)

    async def _switch_late(self, channel: ChannelState) -> None:
        """One whose Output starts only now gets what's still asked of this one, by a Function or an override, and
        is off while this one is held off. Not what a user switched it to some time ago, and not one that carries on
        as it was."""
        before, self._unknown = self._unknown, {link.channel_id for link in self.links if self._at(link) is None}
        wanted = False if channel.hold == OFF else self._others.wanted(channel.id)
        if wanted is None or channel.hold == ON:
            return
        if channel.hold is None and channel.on != wanted:
            # It isn't yet what's asked, since it can't be: it's never on together with something that's on, or a
            # shortest time isn't over. All of them are switched once it can.
            return
        late = []
        for link in self.links:
            state = self._others.state(link.channel_id)
            if link.channel_id in before - self._unknown and state is not None and state.by.startswith(STARTUP):
                late.append(link)
        if late:
            self._last = wanted
            await self._switch_these(late, wanted)

    async def _switch_these(self, these: list[Link], on: bool) -> None:
        """At the same time: one that takes long, or doesn't answer, doesn't hold up the others."""
        for link in these:
            self._not_done.pop(link.channel_id, None)
        results = await asyncio.gather(*(self._switch_one(link, on) for link in these))
        failed = {link.channel_id: wrong for link, wrong in zip(these, results, strict=True) if wrong is not None}
        self._not_done |= {channel_id: why for channel_id, (why, _) in failed.items()}
        if self._rest_later is not None:
            self._rest_later.cancel()
            self._rest_later = None
        if failed:
            waits = [outputs.OFF_AGAIN_MOST if wait is None else wait for _, wait in failed.values()]
            self._rest_wait = max(min(waits), min(LEAST_WAIT, outputs.OFF_AGAIN_MOST))
            self._rest_later = asyncio.get_running_loop().call_later(self._rest_wait, self._rest_soon)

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
                if not self._started or self._stopped or self._closing or channel.hold is not None:
                    return
                rest = [link for link in self.links if link.channel_id in self._not_done]
                if rest and channel.on is not None and channel.on == self._last == self._others.wanted(channel.id):
                    await self._switch_these(rest, channel.on)
                    self._follow(channel)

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
        all_known = len(self._counted) == len(self.links)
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
                if held.get("hold") == OFF:
                    channel.hold, channel.hold_by = OFF, str(held.get("by", ""))
                    # What was held off to work on doesn't start with Mycodo, whatever each is set to start as
                    self._unknown = {link.channel_id for link in self.links}
                    await self._switch_late(channel)
                else:
                    self._context.state.pop(HOLD_KEY + channel.id, None)
            self._follow(channel)
            self._tell(channel)

        return False, channel, start

    async def _shut_down(self) -> None:
        if self._rest_later is not None:
            self._rest_later.cancel()
        if not self._others.stopping():
            await super()._shut_down()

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
        await self._switch_these(rest or self.links, on)
        done = self._is_on() == on
        self._take_note(channel, on if done else channel.on)
        if not done:
            what = f"{channel.label} isn't {ON if on else OFF}"
            raise NotSwitched(
                f"{what}. {channel.problem}" if channel.problem else what,
                wait=self._rest_wait if self._not_done else None,
                rest_done=bool(rest) and not self._not_done,
            )

    async def _switch_one(self, link: Link, on: bool) -> tuple[str, float | None] | None:
        """Returns what's wrong when it isn't what it should be afterwards, and the seconds until it can be, where
        that's known."""
        wanted, name = ON if on != link.invert else OFF, self._others.name(link.channel_id)
        channel, wait = self._others.state(link.channel_id), None
        # One that switches others itself has its answer when the last of those has
        most = OUTPUT_TIMEOUT * 2 if channel is not None and channel.follows else OUTPUT_TIMEOUT
        try:
            async with asyncio.timeout(most):
                await self._others.switch(link.channel_id, wanted, f"the output {self.device.name}")
        except TimeoutError:
            why = f"it wasn't switched in {most:g} seconds"
        except Exception as error:
            why, wait = reason(error), error.wait if isinstance(error, Refused) else None
        else:
            return None
        if self._at(link) == on:
            # Something else has it there already
            return None
        return why if name in why else f"{name} wasn't switched {wanted}: {why}", wait

    async def _look(self, channel: ChannelState, just_set: bool = False, again: bool = False) -> None:
        self._take_note(channel, channel.on)
