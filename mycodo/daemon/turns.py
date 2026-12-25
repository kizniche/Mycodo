"""Whose turn it is to have a device's module do something.

An Output's channels are switched by users, Functions and their own timers, at any moment. Where the
module can switch several channels at once, a slow one (a plug that doesn't answer) doesn't hold up
the others: each channel has its own turn. Where it can't (it runs in one thread), an off whose time
has come goes before what else is waiting.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass


@dataclass(eq=False)
class _Waiting:
    channel: int | None
    first: bool
    turn: "asyncio.Future[None]"


class Turns:
    """One at a time for each channel, or for the whole device."""

    def __init__(self, each_channel: bool) -> None:
        """
        :param each_channel: whether channels have a turn each. When not, there's one for all of them.
        """
        self._each_channel = each_channel
        # Who has a turn now. None is the whole device, and nobody else has one then.
        self._busy: set[int | None] = set()
        self._waiting: list[_Waiting] = []

    @asynccontextmanager
    async def turn(self, channel: int | None = None, first: bool = False) -> AsyncIterator[None]:
        """Wait for a channel's turn and have it for the block. None: for the whole device.

        :param first: before what's waiting already, other than what asked for the same earlier
        """
        if channel is not None and not self._each_channel:
            channel = 0
        waiting = _Waiting(channel, first, asyncio.get_running_loop().create_future())
        place = len(self._waiting)
        if first:
            place = next((index for index, one in enumerate(self._waiting) if not one.first), place)
        self._waiting.insert(place, waiting)
        self._next()
        try:
            await waiting.turn
        except asyncio.CancelledError:
            if waiting in self._waiting:
                self._waiting.remove(waiting)
                # What waited behind it may have a turn now
                self._next()
            else:
                # Its turn came in the same moment
                self._over(channel)
            raise
        try:
            yield
        finally:
            self._over(channel)

    def _over(self, channel: int | None) -> None:
        self._busy.discard(channel)
        self._next()

    def _next(self) -> None:
        """Give a turn to everyone who can have one, in their order."""
        passed_over: set[int | None] = set()
        for waiting in list(self._waiting):
            if waiting.turn.done():
                # Cancelled, and it hasn't got round to leaving
                continue
            if waiting.channel is None:
                if self._busy or passed_over:
                    # The device as a whole is next: nobody goes in between, or it would never be
                    return
            elif None in self._busy or waiting.channel in self._busy or waiting.channel in passed_over:
                passed_over.add(waiting.channel)
                continue
            self._waiting.remove(waiting)
            self._busy.add(waiting.channel)
            waiting.turn.set_result(None)
