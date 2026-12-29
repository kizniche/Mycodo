"""An Output that switches others: "All lights".

It has no hardware. Each of its outputs is switched as a user would do it, by its own Output, with its
limits, and refused where a Function controls it. What this one is at follows from what they are at:
any of them can be switched by itself, and this one then says so at once.

One that couldn't be switched doesn't keep the others from it, and isn't tried again from here: an off that
failed is tried again by its own Output. This one is ``partly`` what it says it is then, and what's asked
of it anew is done though it's in that state already.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mycodo.daemon.context import OUTPUT_TIMEOUT
from mycodo.daemon.outputs import (
    HOLD_KEY,
    LONGEST,
    MEMBERS,
    OFF,
    ON,
    TIMER,
    ChannelState,
    NotSwitched,
    OutputRunner,
)
from mycodo.daemon.runner import reason
from mycodo.services.linked import ALL, ANY, FIRST, Link, links

__all__ = ["ALL", "ANY", "FIRST", "LinkedRunner", "Others"]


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


class LinkedRunner(OutputRunner):
    def __init__(self, *args: Any, others: Others, **more: Any) -> None:
        super().__init__(*args, **more)
        self._others = others
        self.links: list[Link] = links(self.device.options)
        self._counts = str(self.device.options.get("counts") or ANY)
        # Why one of them isn't what this one was switched to, by its channel's ID, until it is
        self._not_done: dict[str, str] = {}
        # Those that nothing was known of when this one was last switched: their Outputs didn't run
        self._missed: set[str] = set()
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

    def _take_note(self, channel: ChannelState, on: bool | None) -> None:
        """Whether they're all as this one is, and which one isn't since it couldn't be switched."""
        at = {link.channel_id: self._at(link) for link in self.links}
        channel.partly = on is not None and any(one != on for one in at.values())
        self._not_done = {one: why for one, why in self._not_done.items() if at.get(one) != on}
        channel.problem = ". ".join(self._not_done.values())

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
                if self._started and not (self._stopped or self._closing):
                    await self._switch_late(channel)
                    self._follow(channel)

    async def _switch_late(self, channel: ChannelState) -> None:
        """One whose Output runs only now, as when Mycodo starts, gets what was asked of this one before."""
        late = [link for link in self.links if link.channel_id in self._missed and self._at(link) is not None]
        self._missed -= {link.channel_id for link in late}
        if channel.on is not None and late:
            await self._switch_these(late, channel.on)

    async def _switch_these(self, these: list[Link], on: bool) -> None:
        """At the same time: one that takes long, or doesn't answer, doesn't hold up the others."""
        for link in these:
            self._not_done.pop(link.channel_id, None)
        results = await asyncio.gather(*(self._switch_one(link, on) for link in these))
        self._not_done |= {link.channel_id: wrong for link, wrong in zip(these, results, strict=True) if wrong}

    def _follow(self, channel: ChannelState) -> None:
        """Take over what follows from what they're at."""
        on, before = self._is_on(), (channel.state, channel.partly, channel.problem)
        self._take_note(channel, on)
        if on is None:
            channel.lost = channel.on is not None
        elif on != channel.on:
            self._missed.clear()
            self._has_changed(channel, on)
        else:
            channel.lost = False
        if channel.state != before[0]:
            self._record(channel)
            self._say(channel, None, MEMBERS)
        if (channel.state, channel.partly, channel.problem) != before:
            self._tell(channel)

    def _has_changed(self, channel: ChannelState, on: bool) -> None:
        now = asyncio.get_running_loop().time()
        channel.on, channel.lost, channel.by, channel.since = on, False, MEMBERS, datetime.now(UTC)
        if on:
            channel.on_at = now
            longest = channel.settings.get("max_on") or 0.0
            if longest and channel.timer is None:
                self._off_later(channel, longest, LONGEST)
        else:
            channel.off_at = channel.last_on_at = now
            if not channel.partly:
                self._no_timer(channel)
            # Otherwise some are still on, for as long as they were to be

    # Starting and stopping it switches nothing by itself

    def _how_it_starts(
        self, channel: ChannelState, was: ChannelState | None
    ) -> tuple[bool, ChannelState, Callable[[], Awaitable[None]]]:
        async def start() -> None:
            channel.hold, channel.hold_by = None, ""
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
                else:
                    self._context.state.pop(HOLD_KEY + channel.id, None)
            self._follow(channel)
            self._tell(channel)

        return False, channel, start

    async def _shut_down(self) -> None:
        if not self._others.stopping():
            await super()._shut_down()

    def _not_as_it_stops(self, channel: ChannelState) -> None:
        """Each of them that couldn't be switched is looked after by its own Output."""

    # Switching it

    async def _set_module(self, channel: ChannelState, on: bool, amount: float | None, duration: float | None) -> None:
        await self._switch_these(self.links, on)
        is_on = self._is_on()
        self._missed = {link.channel_id for link in self.links if self._at(link) is None}
        self._take_note(channel, on)
        if is_on != on:
            what = f"{channel.label} isn't {ON if on else OFF}"
            raise NotSwitched(f"{what}. {channel.problem}" if channel.problem else what)

    async def _switch_one(self, link: Link, on: bool) -> str:
        """Returns what's wrong when it isn't what it should be afterwards, or nothing."""
        wanted, name = ON if on != link.invert else OFF, self._others.name(link.channel_id)
        try:
            async with asyncio.timeout(OUTPUT_TIMEOUT):
                await self._others.switch(link.channel_id, wanted, f"the output {self.device.name}")
        except TimeoutError:
            why = f"it wasn't switched in {OUTPUT_TIMEOUT:g} seconds"
        except Exception as error:
            why = reason(error)
        else:
            return ""
        if self._at(link) == on:
            # Something else has it there already
            return ""
        return why if name in why else f"{name} wasn't switched {wanted}: {why}"

    async def _look(self, channel: ChannelState, just_set: bool = False, again: bool = False) -> None:
        self._take_note(channel, channel.on)
