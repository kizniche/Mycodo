"""Whose turn it is on an Output: a channel's, or the whole device's."""

import asyncio
from contextlib import AsyncExitStack

import pytest

from mycodo.daemon.turns import Turns

pytestmark = pytest.mark.anyio


class Asking:
    """Asks for turns and notes who got one, in order."""

    def __init__(self, each_channel):
        self.turns, self.had, self.stacks, self.tasks = Turns(each_channel), [], {}, {}

    async def ask(self, name, channel=None, first=False):
        async def wait():
            stack = self.stacks[name] = AsyncExitStack()
            await stack.enter_async_context(self.turns.turn(channel, first))
            self.had.append(name)

        self.tasks[name] = asyncio.create_task(wait())
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    async def over(self, name):
        await self.stacks[name].aclose()
        await asyncio.sleep(0)
        await asyncio.sleep(0)


async def test_one_at_a_time_and_what_is_due_first():
    asking = Asking(each_channel=False)
    await asking.ask("a", 0)
    await asking.ask("b", 1)
    await asking.ask("device")
    await asking.ask("due", 2, first=True)
    await asking.ask("due later", 1, first=True)
    assert asking.had == ["a"]
    for name in ("a", "due", "due later", "b", "device"):
        await asking.over(name)
    assert asking.had == ["a", "due", "due later", "b", "device"]


async def test_a_turn_for_each_channel_and_one_for_the_device():
    asking = Asking(each_channel=True)
    await asking.ask("a", 0)
    await asking.ask("b", 1)
    await asking.ask("a again", 0)
    assert asking.had == ["a", "b"]
    await asking.ask("device")
    # The device waits for all of them, and nobody new goes in between
    await asking.ask("c", 2)
    await asking.over("b")
    assert asking.had == ["a", "b"]
    await asking.over("a")
    assert asking.had == ["a", "b", "a again"]
    await asking.over("a again")
    assert asking.had[-1] == "device"
    await asking.over("device")
    assert asking.had[-1] == "c"
    await asking.over("c")


async def test_who_stops_waiting_isnt_waited_for():
    asking = Asking(each_channel=True)
    await asking.ask("a", 0)
    await asking.ask("device")
    await asking.ask("b", 1)
    asking.tasks["device"].cancel()
    await asyncio.gather(asking.tasks["device"], return_exceptions=True)
    await asyncio.sleep(0)
    assert asking.had == ["a", "b"]
    # Given up in the moment its turn came: the turn goes on to the next
    await asking.ask("a again", 0)
    await asking.ask("a last", 0)
    asking.turns._over(0)
    asking.tasks["a again"].cancel()
    await asyncio.gather(asking.tasks["a again"], return_exceptions=True)
    await asyncio.sleep(0)
    assert asking.had == ["a", "b", "a last"]


async def test_a_turn_ends_when_what_was_done_in_it_fails():
    turns = Turns(each_channel=True)
    with pytest.raises(OSError):
        async with turns.turn(0):
            raise OSError
    async with asyncio.timeout(1), turns.turn():
        pass


async def test_one_that_stopped_waiting_as_its_turn_came_holds_up_nobody():
    for whole in (False, True):
        turns, had = Turns(each_channel=True), []

        async def switch(name, channel, turns=turns, had=had):
            async with turns.turn(channel):
                had.append(name)

        async with turns.turn(1):
            gives_up = asyncio.create_task(switch("gives up", None if whole else 1))
            next_one = asyncio.create_task(switch("next", 1))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            # Cancelled, and before it could say so the turn is over
            gives_up.cancel()
        await asyncio.wait_for(next_one, 1)
        with pytest.raises(asyncio.CancelledError):
            await gives_up
        await asyncio.wait_for(switch("later", 1), 1)
        assert had == ["next", "later"]
