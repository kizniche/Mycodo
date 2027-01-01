"""Running one Function: calling its run() on time, or when something it uses changes.

What it wants of outputs is kept as its requests (sharing.py), not in the Function. So when it fails,
is deactivated or started again, it's the daemon that says what becomes of them:

- One failed run is tried again, and its requests stay. At the second in a row, or a run that doesn't
  return in its time, they end. What it keeps off stays off. From then on, what a run asks for counts
  once that run has worked: one that always asks and then fails doesn't switch over and over.
- Started again with other settings, or because its module's process ended, they stay for its first run, a
  minute at most.
- Deactivated, they end at once, and what still runs of it can't switch anything.
"""

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import math
from collections import deque
from collections.abc import Callable, Coroutine, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, TypeVar

from mycodo.daemon.calling import Calls, Ended, TookTooLong
from mycodo.daemon.clock import Clock
from mycodo.daemon.context import ASKER_ENDED, ENDED_TEXT, STANDS_DOWN_KEY, DeviceContext, number_in_words
from mycodo.daemon.methods import Picked
from mycodo.daemon.outputs import OFF, ON, check_duration
from mycodo.daemon.runner import SETUP_TIMEOUT, STOP_TIMEOUT, Runner, Status
from mycodo.daemon.sharing import Sharing
from mycodo.measurements import Point
from mycodo.module import About, Answer, Change, ModuleError
from mycodo.registry import InvalidOptions, LoadedModule
from mycodo.registry import options as option_tools
from mycodo.services import DeviceInfo, MeasurementInfo

if TYPE_CHECKING:
    from mycodo.daemon.actions import Lists

T = TypeVar("T")

# Seconds one run may take
RUN_TIMEOUT = 60.0
# Seconds a run waits for an output to be switched, before it's told that it isn't yet
ANSWER_TIMEOUT = 10.0
# Seconds the requests of a Function that's started again stay, for it to say what it wants now
CARRY_ON_FOR = 60.0
# The most seconds until a run that failed is tried again
TRY_AGAIN_MOST = 60.0
# How many changes can wait for a Function, and how many are given to one run
CHANGES_MOST, CHANGES_AT_ONCE = 1000, 100
# A switch isn't left out until this many wait: only behind a run that never returns
SWITCHES_MOST = 10 * CHANGES_MOST
# Runs that changes set off: over this many in some seconds, a switched channel counting as ten values, a
# Function is run once a second, until it's fewer than half. Two rules can set each other off for ever.
OFTEN, OFTEN_SECONDS, SLOWED_TO = 100, 10.0, 1.0
# How much of what one run did its line in the log names, and how many amounts are noted for one that failed
DONE_MOST, NOTED_MOST = 20, 100
WEIGHTS = {"channel": 10, "measurement": 1, "device": 1}
CLOCK_TEXT = "Waiting for the right time: the clock isn't set yet"
SLOWED_TEXT = (
    "What it uses changes very often, so it's run once a second for now. Maybe another Function reacts to this one"
)
LATE_TEXT = "The run took too long: it can't switch anything until the next one"
LATE_FOR_ACTIONS = "The run took too long: it can't start its Actions until the next one"
LEFT_OUT_TEXT = "It can't keep up with what it uses: the oldest changes that waited were left out"
FAILED_TEXT = "It failed before, so this counts once the run is over and has worked"


class FunctionOutputs:
    """``self.outputs`` in a Function: its requests, made from its thread and kept in the daemon."""

    def __init__(
        self,
        device: DeviceInfo,
        sharing: Sharing,
        switch: Callable[..., Coroutine[Any, Any, Any]],
        state: Callable[[str], str | float | None],
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        """
        :param switch: the daemon's coroutine that sets a channel once, for an amount
        :param state: what a channel is at, by its ID
        """
        self._id, self._name = device.id, device.name
        self._sharing, self._switch, self._state, self._loop = sharing, switch, state, loop
        # For an Action: its Function's, whose requests these are
        self._of: FunctionOutputs | None = None
        # Why nothing is switched for it any more: it was stopped, or its run took too long
        self.closed = self.late = ""
        # The channels it controls, whether or not they can be controlled now, and whether it has said
        # what it wants of each: missing while it doesn't control it
        self.controlled: tuple[str, ...] = ()
        # Those it asks for only as long as something is so
        self.held: tuple[str, ...] = ()
        self._controls: dict[str, bool] = {}
        # What it asked for and keeps off since it was started
        self.asked: set[str] = set()
        self.kept_off: set[str] = set()
        # The number of what it last asked of each channel itself: an Action sees by it when its Function's
        # request is another's by now, also one for the same
        self._last: dict[str, int] = {}
        # Its requests ended as it failed: until a run has worked, what's asked for is noted here
        self.failing = False
        # Its Actions were ended, and some haven't yet: they ask for nothing any more
        self.ending = False
        self._noted: list[tuple[str, str | None, float | None, float | None, float | None]] = []
        # What a run switched, for the line in the device's log, and how much more than fits in one
        # Each with its own reason, where it has one
        self._done: list[tuple[str, str]] = []
        self._more = 0

    @property
    def name(self) -> str:
        return self._name if self._of is None else self._of.name

    @name.setter
    def name(self, name: str) -> None:
        self._name = name

    # From the Function's thread

    def set(
        self,
        channel: Any,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        going_on: bool = False,
        lapses: float | None = None,
    ) -> Answer:
        return self._wait_for(self._set(_channel_id(channel), state, amount, duration, going_on, lapses))

    def off(self, channel: Any) -> Answer:
        return self.set(channel, OFF)

    def release(self, channel: Any) -> None:
        self._wait_for(self._release(_channel_id(channel)))

    def keep_off(self, channel: Any, why: str, wait: bool = True) -> Answer:
        return self._wait_for(self._keep_off(_channel_id(channel), str(why), wait))

    def free(self, channel: Any) -> None:
        self._wait_for(self._free(_channel_id(channel)))

    def state(self, channel: Any) -> str | float | None:
        return self._state(_channel_id(channel))

    def about(self, channel: Any) -> About:
        return self._wait_for(self._about(_channel_id(channel)))

    def _wait_for(self, asked: Coroutine[Any, Any, T]) -> T:
        if _on_a_loop():
            # A module's process can say that it asks from an async def method, which a Function has none of.
            # Waited for on the daemon's loop, the answer would never come.
            asked.close()
            raise ModuleError("A Function asks for channels from plain def methods only")
        try:
            waiting = asyncio.run_coroutine_threadsafe(asked, self._loop)
        except RuntimeError:
            asked.close()
            raise ModuleError("Mycodo is stopping") from None
        try:
            return waiting.result()
        except concurrent.futures.CancelledError:
            raise ModuleError("Mycodo is stopping") from None

    # On the loop

    def _may(self) -> None:
        """Raises ModuleError when nothing is switched for it any more, or the process that asks has ended:
        the next one may have begun already, and says itself what it wants."""
        if ASKER_ENDED.get()():
            raise ModuleError(ENDED_TEXT)
        of = self._of
        if self.closed or self.late or (of is not None and of.closed):
            raise ModuleError(self.closed or self.late or (of.closed if of is not None else ""))
        if of is not None and of.failing:
            # It would be a request of a Function that has none, with nothing to end it
            raise ModuleError(f"{of.name} is failing: its Actions switch nothing until it works again")
        if of is not None and of.ending:
            raise ModuleError(f"{of.name} ended its Actions")

    def _not_its_own(self, channel_id: str) -> None:
        """Raises ModuleError for an Action that asks for a channel its Function controls: there it would be
        the Function's own request, which the Function's next run takes away again."""
        if self._of is not None and channel_id in {*self._of.controlled, *self._of.held}:
            _, label = self._shared(channel_id)
            raise ModuleError(f"{self.name} controls {label} itself: its own Actions can't switch it")

    def _shared(self, channel_id: str) -> tuple[str, str]:
        try:
            return self._sharing.type_of(channel_id)
        except LookupError as error:
            raise ModuleError(str(error)) from None

    async def _set(
        self,
        channel_id: str,
        state: str | None,
        amount: float | None,
        duration: float | None,
        going_on: bool = False,
        lapses: float | None = None,
    ) -> Answer:
        self._may()
        self._not_its_own(channel_id)
        for seconds in (duration, lapses):
            if seconds is not None:
                check_duration(seconds)
        shared = self._sharing.is_shared(channel_id)
        if shared:
            _wanted(*self._shared(channel_id), state, amount)
        noted = any(one[0] == channel_id for one in self._noted)
        if going_on and shared and not noted and (other := self._taken_over(channel_id)):
            # Looked at here and not before it asks: between the two, someone else could ask, and be asked over
            return Answer("taken_over", other)
        if self.failing:
            if shared:
                self._forget_noted(channel_id)
            elif len(self._noted) >= NOTED_MOST:
                return Answer("failed", f"It failed before, and {NOTED_MOST} amounts wait for a run that works already")
            self._noted.append((channel_id, state, amount, duration, lapses))
            return Answer("waiting", FAILED_TEXT)
        if not shared:
            return await self._give(channel_id, state, amount, duration)
        self._ask(channel_id, state, amount, duration, lapses, going_on)
        number = self._last[channel_id]
        answer = await self._answer(channel_id)
        if not self.closed and (other := self._sharing.replaced(channel_id, self._id, self.name, number)):
            # The answer is about what's asked for now, which isn't this any more
            return Answer("taken_over", other)
        return answer

    async def _about(self, channel_id: str) -> About:
        return self._sharing.about(channel_id, self._id)

    def _taken_over(self, channel_id: str) -> str:
        last = self._last.get(channel_id)
        if last is None or not self._sharing.is_shared(channel_id):
            # It asked for nothing that lasts: an amount is given once
            return ""
        return self._sharing.taken_over(channel_id, self._id, self.name, last)

    def _ask(
        self,
        channel_id: str,
        state: str | None,
        amount: float | None,
        duration: float | None,
        lapses: float | None = None,
        going_on: bool = False,
    ) -> None:
        kind, label = self._shared(channel_id)
        on, wanted = _wanted(kind, label, state, amount)
        if not self.failing:
            self._take_control(channel_id)
        before = self._sharing.asked(channel_id, self._id)
        action = self._of is not None
        self._last[channel_id] = self._sharing.ask(
            channel_id,
            self._id,
            self.name,
            on,
            wanted,
            duration,
            holds=channel_id in self.held,
            action=action,
            lapses=lapses,
            going_on=going_on,
        )
        self.asked.add(channel_id)
        if on != before and (on or before is not None):
            self._did(f"{label} {ON if on else OFF}")

    def _did(self, what: str, why: str = "") -> None:
        if len(self._done) < DONE_MOST:
            self._done.append((what, why))
        else:
            self._more += 1

    def did(self, doing: str = "") -> str:
        """What it did since this was asked last, for the log.

        :param doing: what it's doing, which is said behind this: a reason that's in there isn't said twice
        """
        did, more = self._done, self._more
        self._done, self._more = [], 0
        said = [f"{what} ({why})" if why and why.lower() not in doing.lower() else what for what, why in did]
        return ", ".join(said) + (f", and {more} more" if more else "")

    def _forget_noted(self, channel_id: str) -> None:
        """Of what's noted for a channel, only the last counts."""
        self._noted = [one for one in self._noted if one[0] != channel_id]

    async def _give(self, channel_id: str, state: str | None, amount: float | None, duration: float | None) -> Answer:
        """An amount isn't a request: it's given once, or refused."""
        try:
            channel = await self._switch(
                channel_id, state=state, amount=amount, duration=duration, by=f"the function {self.name}"
            )
        except (LookupError, ModuleError) as error:
            return Answer("failed", str(error))
        self._did(f"{channel.label} {state if amount is None else f'{amount:g}'}")
        return Answer("done")

    async def _answer(self, channel_id: str, keep_off: bool = False) -> Answer:
        try:
            async with asyncio.timeout(ANSWER_TIMEOUT):
                return await self._sharing.answer(channel_id, self._id, keep_off)
        except TimeoutError:
            why = "The Output hasn't answered yet"
            return Answer("waiting", why, going_off=self._sharing.goes_off(channel_id))

    async def _release(self, channel_id: str) -> None:
        self._may()
        self._not_its_own(channel_id)
        _, label = self._shared(channel_id)
        self._forget_noted(channel_id)
        if self._sharing.asked(channel_id, self._id):
            self._did(f"{label} not asked for any more")
        self._sharing.withdraw(channel_id, self._id)

    async def _keep_off(self, channel_id: str, why: str, wait: bool = True) -> Answer:
        self._may()
        _, label = self._shared(channel_id)
        self._sharing.keep_off(channel_id, self._id, self.name, why)
        if channel_id not in self.kept_off:
            self._did(f"{label} kept off", why)
        self.kept_off.add(channel_id)
        if not wait:
            return Answer("waiting", "The Output was asked", going_off=self._sharing.goes_off(channel_id))
        return await self._answer(channel_id, keep_off=True)

    async def _free(self, channel_id: str) -> None:
        self._may()
        _, label = self._shared(channel_id)
        if channel_id in self.kept_off:
            self._did(f"{label} not kept off any more")
        self.kept_off.discard(channel_id)
        self._sharing.free(channel_id, self._id)

    # For its runner

    def forget(self) -> None:
        """What was noted in a run or a command that didn't work doesn't count."""
        self._noted.clear()

    async def count(self) -> None:
        """What was noted counts now: the run or the command has worked. Requests first, at once: a channel
        doesn't go off while an amount is given."""
        noted, self._noted = self._noted, []
        for one in noted:
            if self._sharing.is_shared(one[0]):
                self._ask(*one)
        for channel_id, state, amount, duration, _ in noted:
            if self.closed:
                return
            if self._sharing.is_shared(channel_id):
                continue
            answer = await self._give(channel_id, state, amount, duration)
            if not answer.done:
                self._did(f"{amount:g} not given: {answer.why}" if amount is not None else answer.why)

    def begin(self, controlled: list[str], stands_down: bool = False, held: Iterable[str] = ()) -> None:
        """It's about to run, maybe again with other settings: it controls these channels, and can't
        know yet what it wants. What it asked for before stays for its first run.

        :param stands_down: it wanted no say over them as it ran last: it takes none of them over
        :param held: the channels it asks for only as long as something is so
        """
        self.controlled, self.held = tuple(controlled), tuple(held)
        self._sharing.controls_only(self._id, self.controlled)
        if not stands_down:
            self.control(knows=False)

    def stand_down(self) -> None:
        """It wants no say over its channels, until it asks for one or a run doesn't say so any more."""
        self._controls.clear()
        for channel_id in {*self.controlled, *self.asked}:
            if self._sharing.is_shared(channel_id):
                if self._sharing.asked(channel_id, self._id):
                    self._did(f"{self._shared(channel_id)[1]} not asked for any more")
                self._sharing.stand_down(channel_id, self._id)
        self.asked.clear()

    def control(self, knows: bool) -> None:
        """Say that it controls its channels, and whether it knows what it wants of them."""
        for channel_id in self.controlled:
            if self._controls.get(channel_id) is knows or not self._sharing.is_shared(channel_id):
                continue
            self._controls[channel_id] = knows
            self._sharing.control(channel_id, self._id, self.name, knows)

    def _take_control(self, channel_id: str) -> None:
        """One that had failed asks for a channel again, before the run that does is over."""
        if channel_id in self.controlled and channel_id not in self._controls:
            self._controls[channel_id] = True
            self._sharing.control(channel_id, self._id, self.name, True)

    def settle(self) -> None:
        """Its first run that knows what it wants is over: what it asked for before, and not now, ends."""
        self._sharing.settle(self._id, self.asked, self.kept_off)

    def keep_off_failing(self, channel_ids: Iterable[str], why: str) -> None:
        """A run failed: whether it would keep these off isn't known, so they're off until it knows again. Those it
        keeps off already stay so, with its own reason."""
        others = [one for one in channel_ids if one not in self.kept_off]
        self._sharing.keep_off_first(others, self._id, self.name, why, anew=True)

    def begin_anew(self) -> None:
        """There's a new instance of the module, which doesn't know what the one before it asked for: what it
        doesn't ask for itself ends with its first run that knows what it wants."""
        self.asked.clear()
        self.kept_off.clear()

    def lapse(self) -> None:
        """What it asks for lasts a minute at most, unless it asks again."""
        self._sharing.lapse(self._id, CARRY_ON_FOR)

    def leave(self, failed: bool) -> None:
        """All it asks for ends."""
        self._controls.clear()
        self.asked.clear()
        self.failing = failed
        if not failed:
            self.kept_off.clear()
        self._sharing.leave(self._id, failed)

    def end_actions(self) -> None:
        """All that its Actions ask for ends."""
        self._sharing.end_actions(self._id)

    def rename(self, name: str) -> None:
        if name != self.name:
            self.name = name
            self._sharing.rename(self._id, name)


class ActionOutputs(FunctionOutputs):
    """``self.outputs`` in an Action of a Function. What it asks for is its Function's request, under the
    Function's name: the last one counts, "off" doesn't win over another Function's "on", and all of it ends
    when the Function is deactivated or fails. It's marked as an Action's, so it doesn't end because the
    Function is started again with other settings. While the Function is stopped or failing, nothing is
    asked for; nor once this Action's own run is over and its module goes on (``late``)."""

    def __init__(
        self,
        of: FunctionOutputs,
        function: DeviceInfo,
        sharing: Sharing,
        switch: Callable[..., Coroutine[Any, Any, Any]],
        state: Callable[[str], str | float | None],
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        super().__init__(function, sharing, switch, state, loop)
        self._of = of

    async def _keep_off(self, channel_id: str, why: str, wait: bool = True) -> Answer:
        raise ModuleError("An Action doesn't keep a channel off")

    async def _free(self, channel_id: str) -> None:
        raise ModuleError("An Action doesn't keep a channel off")


class FunctionRunner(Runner):
    """A Function: its run() is called every period, at a time it asked for, and at changes."""

    _context: DeviceContext

    def __init__(
        self,
        module: LoadedModule,
        context: DeviceContext,
        outputs: FunctionOutputs,
        clock: Clock,
        on_change: Callable[[str, Status], None] | None = None,
        run_timeout: float | None = None,
        setup_timeout: float = SETUP_TIMEOUT,
        stop_timeout: float = STOP_TIMEOUT,
        calls: Calls | None = None,
    ) -> None:
        super().__init__(module, context, on_change, setup_timeout, stop_timeout, calls)
        self._outputs, self._clock = outputs, clock
        self._run_timeout = run_timeout if run_timeout is not None else RUN_TIMEOUT
        self._by_changes = bool(module.declaration.get("on_change", False))
        self._takes_changes = "changed" in module.methods
        named = module.declaration.get("clock") or []
        self._clock_options = [named] if isinstance(named, str) else list(named)
        # What it's run for: a period, a time it asked for, or changes that wait
        self._due: float | None = None
        # When a run that failed between two periods is tried again
        self._retry: float | None = None
        self._at_once = False
        self._again: float | datetime | None = None
        self._changes: deque[Change] = deque()
        self._changed = False
        self._wake = asyncio.Event()
        # Not before then, whatever changes: after a failure, or when it's slowed down
        self._earliest = 0.0
        self._arrived: deque[tuple[float, int]] = deque()
        self._slowed = self._left_out = False
        self._failures = 0
        self._settled = False
        # Whether it's in a run, which fails by itself when the module's process ends
        self._in_a_run = False
        # How often settings were given to it. Whoever reads some to give them to it reads them again when
        # it was given others meanwhile. By their time it can't be told which are newer: the clock can be set
        self.taken_up = 0
        # Settings to take up before the next run
        self._new: DeviceInfo | None = None
        self._new_methods: Mapping[str, Picked] | None = None
        self._measurements: frozenset[str] = frozenset()
        self._channels: dict[str, str | float | None] = {}
        # The devices it looks at, and how each was doing when that was told last
        self._devices: dict[str, str] = {}
        # Its lists of Actions, when it has any: the daemon's. Those a run asked for while it's failing
        # start once the run has worked, as what it asks of outputs counts then.
        self.lists: Lists | None = None
        self._lists_noted: dict[str, dict[str, Any]] = {}
        self._line_noted: list[tuple[str, Mapping[str, Any]]] = []
        # And those that wait until the Actions it ended have ended, however often it's run until then: alone, or in
        # a line
        self._after_ending: list[tuple[bool, list[tuple[str, Mapping[str, Any]]]]] = []
        context.on_actions, context.on_actions_in_order = self.run_actions, self.run_actions_in_order
        context.on_end_actions = self.end_actions
        self._ending: asyncio.Task[None] | None = None
        self._watch()

    @property
    def outputs(self) -> FunctionOutputs:
        return self._outputs

    # Its Actions

    def run_actions(self, which: str, values: Mapping[str, Any]) -> bool:
        """Start one of its lists of Actions, for its module. False when it was left out because it still
        runs. Raises ModuleError when it has no such list, or can't start any now."""
        lists = self._its_lists()
        lists.check(which)
        if self._outputs.failing:
            self._lists_noted[which] = dict(values)
            return True
        if self._outputs.ending:
            self._after_ending.append((False, [(which, dict(values))]))
            return True
        return lists.run(which, values)

    def run_actions_in_order(self, runs: Sequence[tuple[str, Mapping[str, Any]]]) -> None:
        """Start lists of its Actions one after the other. Raises ModuleError as ``run_actions()``."""
        lists = self._its_lists()
        for which, _ in runs:
            lists.check(which)
        if self._outputs.failing:
            self._line_noted += runs
        elif self._outputs.ending:
            self._after_ending.append((True, list(runs)))
        else:
            lists.run_in_order(runs)

    def end_actions(self) -> None:
        """End the runs of its Actions, and what they asked of outputs. Lists that are started after that wait until
        each Action has ended."""
        lists = self._its_lists()
        self._forget_noted()
        self._after_ending.clear()
        self._outputs.ending = True
        lists.stop_runs()
        self._outputs.end_actions()
        if not lists.are_ending:
            self._outputs.ending = False
        elif self._ending is None or self._ending.done():
            self._ending = asyncio.create_task(self._until_ended(lists), name=f"end-actions-{self.device.id}")

    async def _until_ended(self, lists: "Lists") -> None:
        while lists.are_ending:
            await lists.ended()
        self._outputs.ending = False
        if not self._outputs.failing:
            self._start_noted()

    def _its_lists(self) -> "Lists":
        if self._stopped or self.lists is None:
            raise ModuleError(
                f"{self.device.name} was stopped" if self._stopped else f"{self.device.name} has no Actions to run"
            )
        if self._outputs.late:
            raise ModuleError(LATE_FOR_ACTIONS)
        return self.lists

    def _start_noted(self) -> None:
        noted: list[tuple[bool, list[tuple[str, Mapping[str, Any]]]]] = []
        noted += [(False, [one]) for one in self._lists_noted.items()]
        self._after_ending += noted
        self._after_ending.append((True, list(self._line_noted)))
        self._forget_noted()
        if self._outputs.ending:
            return
        waiting, self._after_ending = self._after_ending, []
        if self.lists is not None and not self.lists.closed:
            for in_order, runs in waiting:
                if in_order:
                    self.lists.run_in_order(runs)
                else:
                    self.lists.run(*runs[0])

    def _forget_noted(self) -> None:
        self._lists_noted.clear()
        self._line_noted.clear()

    def _gave_up(self) -> None:
        """It failed: its requests end, and what its Actions are in the middle of."""
        self._outputs.leave(failed=True)
        self._forget_noted()
        if self.lists is not None:
            self.lists.stop_runs()

    def _keep_off_failing(self, error: Exception) -> None:
        """What it can keep off stays off, or goes off, until a run that worked has said what it keeps off."""
        if self.device.keeps_off and not self._stands_down and not self.closed:
            self._settled = False
            self._outputs.keep_off_failing(self.device.keeps_off, f"It doesn't work: {error}")

    # What it uses

    def _watch(self) -> None:
        """What it's run at a change of: the measurements, channels and devices in its options. Not its own, nor
        the channels it controls or asks for."""
        if not self._by_changes:
            return
        declared = self._module.options
        used = [
            one
            for one in option_tools.references(declared, self.device.options)
            if not (option_tools.option_at(declared, one.option) or {}).get("holds")
        ]
        own = {measurement.id for measurement in self.device.measurements}
        controlled = set(option_tools.controlled(self._module.options, self.device.options))
        self._measurements = frozenset(one.id for one in used if one.target == "measurement") - own
        channels = {one.id for one in used if one.target == "channel"} - controlled
        self._channels = {one: self._channels.get(one, self._outputs.state(one)) for one in channels}
        devices = {one.id for one in used if one.target == "device"}
        self._devices = {one: self._devices.get(one, self._context.devices.state(one)) for one in devices}

    def measured(self, points: list[Point], known: Callable[[Point], bool] = lambda point: True) -> None:
        """Measurements have new values.

        :param known: False for a point that says that its measurement isn't known from then
        """
        for point in points:
            if point.measurement_id in self._measurements:
                value = point.value if known(point) else None
                self._came(Change("measurement", point.measurement_id, value, point.time))

    def switched(self, channel_id: str, value: str | float | None) -> None:
        """A channel was told about: it's only a change when it's at something else."""
        if channel_id in self._channels and self._channels[channel_id] != value:
            self._channels[channel_id] = value
            self._came(Change("channel", channel_id, value, datetime.now(UTC)))

    def device_is(self, device_id: str, state: str) -> None:
        """A device was told about: it's only a change when it's doing otherwise."""
        if device_id in self._devices and self._devices[device_id] != state:
            self._devices[device_id] = state
            self._came(Change("device", device_id, state, datetime.now(UTC)))

    def _came(self, change: Change) -> None:
        if self._stopped:
            return
        self._changed = True
        self._arrived.append((self._forget_arrived(), WEIGHTS[change.kind]))
        if self._takes_changes:
            if len(self._changes) >= CHANGES_MOST:
                self._leave_one_out()
            if self._needs_the_clock():
                # Not all that happened until then, which can be hours: what each is at last
                self._changes = deque(one for one in self._changes if (one.kind, one.id) != (change.kind, change.id))
            self._changes.append(change)
        self._wake.set()

    def _leave_one_out(self) -> None:
        """The oldest value, and not a switch while there's memory for it."""
        oldest = next((index for index, one in enumerate(self._changes) if one.kind == "measurement"), None)
        if oldest is None:
            if len(self._changes) < SWITCHES_MOST:
                return
            oldest = 0
        del self._changes[oldest]
        if not self._left_out:
            self._left_out = True
            self._context.log.warning("%s", LEFT_OUT_TEXT)

    def _forget_arrived(self) -> float:
        """Count only the changes of the last seconds. Returns the time now, by the loop's clock."""
        now = asyncio.get_running_loop().time()
        while self._arrived and self._arrived[0][0] <= now - OFTEN_SECONDS:
            self._arrived.popleft()
        return now

    def _often(self) -> bool:
        """Whether changes came too often lately to run it at each."""
        self._forget_arrived()
        weight = sum(weight for _, weight in self._arrived)
        slowed = weight > OFTEN or (self._slowed and weight >= OFTEN / 2)
        if slowed != self._slowed:
            self._slowed = slowed
            if slowed:
                self._context.log.warning("%s", SLOWED_TEXT)
            self._say()
        return slowed

    # Its settings and the clock

    def same_work(self, device: DeviceInfo) -> bool:
        """Whether a device has the settings this one runs with, but for names, the units its measurements are
        shown in, the times it's run at, and options that are taken up as it runs."""
        mine = self._new or self.device
        live = {option["id"] for option in self._module.options if option.get("live")}

        def fixed(one: DeviceInfo) -> dict[str, Any]:
            return {key: value for key, value in one.options.items() if key not in live}

        def measured(one: DeviceInfo) -> list[MeasurementInfo]:
            return [dataclasses.replace(each, name="", display_unit=None) for each in one.measurements]

        same = ("kind", "module", "channels", "options_valid")
        if any(getattr(mine, name) != getattr(device, name) for name in same):
            return False
        if measured(mine) != measured(device) or fixed(mine) != fixed(device):
            return False
        try:
            self._module.validate(device.options)
        except InvalidOptions:
            # Started again, that's said of it
            return False
        return True

    def refresh(self, device: DeviceInfo, picked: Mapping[str, Picked] | None = None) -> None:
        """Take up its name, when it runs, and its live options, before the next run. That's now.

        :param picked: the methods picked in those options. None: the ones it has
        """
        self.taken_up += 1
        self._new = device
        if picked is not None:
            self._new_methods = picked
        self._at_once = True
        # Not after the time that the next process waits for
        self._calls.hurry()
        self._wake.set()

    def take_up_now(self, device: DeviceInfo, picked: Mapping[str, Picked]) -> None:
        """Take up options its module saved itself, in the middle of a call of it, which waits for this. It's
        run after a command that does, and not after a run: one that did it each time would run without end."""
        self.refresh(device, picked)
        self._take_up()
        if self._in_a_run:
            self._at_once = False

    def _take_up(self) -> None:
        device, self._new = self._new, None
        if device is None:
            return
        self._context.options = self._module.validate(device.options)
        self._context.renamed(device)
        if self._new_methods is not None:
            # With the options they're picked in: a run doesn't have the ones of the other
            self._context.methods.use(self._new_methods)
            self._new_methods = None
        else:
            self._context.methods.renamed()
        if device.period != self.device.period:
            # From now on, not from when it would have been run next
            self._due = asyncio.get_running_loop().time()
        self.device = device
        self._outputs.rename(device.name)
        self._calls.refresh()
        self._watch()

    @property
    def picked(self) -> dict[str, Picked]:
        return dict(self._new_methods) if self._new_methods is not None else super().picked

    def take_up_methods(self, picked: Mapping[str, Picked]) -> None:
        if self._new_methods is not None:
            # Taken up with the options, before the run that's next
            self._new_methods = picked
        elif self._context.methods.use(picked):
            self.look_again()

    def start_over(self, which: str = "") -> bool:
        found = super().start_over(which)
        if found:
            self.look_again()
        return found

    def look_again(self) -> None:
        """Run it now: what it goes by is something else."""
        self._at_once = True
        self._wake.set()

    @property
    def by_the_clock(self) -> bool:
        """Whether it goes by the time of day, or follows a method."""
        return bool(self._clock_options or self.picked)

    def clock_was_set(self) -> None:
        """The clock is right now, or jumped: what goes by the time of day is worked out again."""
        if self.by_the_clock:
            self._at_once = True
        # One that asked for a time waits for as long as it is now
        self._wake.set()

    def _needs_the_clock(self) -> bool:
        if not self._clock_options or self._clock.right:
            return False
        options = (self._new or self.device).options
        # One that isn't shown is for something that isn't chosen: a timer that doesn't go by the time of day
        shown = option_tools.shown_options(self._module.options, options)
        if not any(one in shown and options.get(one, True) for one in self._clock_options):
            return False
        # One with methods waits only for those that need the clock: a program that begins now runs at once
        return self._context.methods.needs_the_clock(self._new_methods) is not False

    # Running it

    def start(self) -> None:
        """Run it, now and then on, in the background. Returns at once."""
        if self._task is None and not self._stopped:
            self._due = asyncio.get_running_loop().time() + (self.device.start_offset or 0.0)
            controlled = option_tools.controlled(self._module.options, self.device.options)
            held = option_tools.held(self._module.options, self.device.options)
            self._outputs.begin(controlled, self._stands_down, held)
            self._task = asyncio.create_task(self._run(), name=f"device-{self.device.id}")

    def close(self, ended: bool) -> None:
        """It's about to be stopped: what still runs of it can't switch anything from now.

        :param ended: it was deactivated or deleted, so its requests end, and what it was in the middle of
        """
        self._outputs.closed = f"{self.device.name} was stopped: it can't switch anything any more"
        self._forget_noted()
        self._after_ending.clear()
        if self.lists is not None:
            self.lists.close(f"{self.device.name} was stopped: its Actions aren't run any more")
        if ended:
            self._context.run_state.ended = True
            self._outputs.leave(failed=False)

    async def stop(self) -> bool:
        self.close(ended=False)
        return await super().stop()

    async def _in_its_turn(self, name: str, values: Mapping[str, Any]) -> Any:
        self._outputs.late = ""
        self._outputs.forget()
        self._forget_noted()
        self._context.said_it_waits = False
        try:
            said = await super()._in_its_turn(name, values)
            if self._stands_down and self._context.said_it_waits:
                # It was paused, and isn't any more: known from here on, and not only once a run has worked
                self._save_stands_down(False)
            await self._outputs.count()
            self._start_noted()
            return said
        except TookTooLong as error:
            self._outputs.late = LATE_TEXT
            self._gave_up()
            self._keep_off_failing(error)
            raise
        finally:
            # What it said, asked for and switched
            self._ask_again()
            self._say()
            self._log_what_it_did()
            self._wake.set()

    def _ask_again(self) -> None:
        """Take up the time it asked to be run again at."""
        again, self._context.again = self._context.again, None
        if again is not None:
            now = asyncio.get_running_loop().time()
            self._again = again if isinstance(again, datetime) else now + again

    async def _run(self) -> None:
        while not self._stopped:
            if self._needs_the_clock():
                await self._wait_for_the_clock()
                continue
            if self.stuck:
                # Its last run took too long and goes on: nothing else of it is called until it returns
                assert self._calls.running is not None
                await asyncio.wait({self._calls.running})
                continue
            await self._until_its_time()
            if self._needs_the_clock():
                continue
            async with self._lock:
                if self._stopped:
                    return
                if self.stuck:
                    continue
                await self._go()

    @property
    def closed(self) -> bool:
        """Whether it was stopped, or is about to be."""
        return self._stopped or bool(self._outputs.closed)

    def option_in_words(self, option: Mapping[str, Any], value: Any) -> str:
        """An option's value for a line in the log."""
        if value is None:
            return "nothing"
        if isinstance(value, bool):
            return "yes" if value else "no"
        if option["type"] == "method":
            picked = next((one for one in self.picked.values() if one.id == value.get("method")), None)
            return picked.method.name if picked is not None and picked.method is not None else "another"
        if not isinstance(value, int | float):
            return str(value)
        of = self.device.options.get(option.get("of", ""))
        if isinstance(of, Mapping):
            how = bool(option.get("difference")), bool(option.get("per"))
            return self._context.with_unit(of["measurement"], value, *how)
        return number_in_words(value)

    @property
    def _stands_down(self) -> bool:
        """Whether it wanted no say over its channels as it ran last, maybe before a restart."""
        return bool(self._context.state.get(STANDS_DOWN_KEY))

    def _save_stands_down(self, does: bool) -> None:
        if not self._context.run_state.ended:
            writing = self._context.state.save(STANDS_DOWN_KEY, True, gone=not does)
            writing.add_done_callback(self._context.state.written)

    def _see_to_its_channels(self) -> None:
        """What a run that worked says of its channels: it controls them, can't know yet, or stands down."""
        context = self._context
        if bool(context.stands_down) != self._stands_down:
            self._save_stands_down(bool(context.stands_down))
        if context.stands_down:
            self._outputs.stand_down()
        else:
            self._outputs.control(knows=not context.waits)

    async def _wait_for_the_clock(self) -> None:
        self._wake.clear()
        self._take_up()
        self._context.waits = CLOCK_TEXT
        if not self._stands_down:
            self._outputs.control(knows=False)
        self._running()
        self._say()
        await self._wake.wait()
        self._at_once = True

    async def _until_its_time(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            self._wake.clear()
            often = self._often()
            if self._needs_the_clock():
                return
            at = self._next()
            if at is not None and at <= loop.time():
                return
            if often:
                # Looked at again whether it's still so, also when nothing changes any more
                at = min(at, loop.time() + SLOWED_TO) if at is not None else loop.time() + SLOWED_TO
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout_at(at):
                    await self._wake.wait()

    def _next(self) -> float | None:
        """When it's run next, by the loop's clock. None: when something changes."""
        now = asyncio.get_running_loop().time()
        # When its module's process ended several times in a row, the next is started later each time
        soonest = now + self._calls.rest()
        if self._at_once:
            return soonest
        times = [at for at in (self._due, self._retry) if at is not None]
        if isinstance(self._again, datetime):
            times.append(now + (self._again - datetime.now(UTC)).total_seconds())
        elif self._again is not None:
            times.append(self._again)
        method = self._context.methods.due_in()
        if method is not None:
            times.append(now + method)
        if self._changed:
            times.append(max(self._earliest, now))
        return max(min(times), soonest) if times else None

    async def _go(self) -> None:
        """One run, with the changes that wait."""
        self._at_once, self._retry = False, None
        self._context.on_time = self._due is not None and self._due <= asyncio.get_running_loop().time()
        self._take_up()
        loop, context = asyncio.get_running_loop(), self._context
        began = loop.time()
        given: deque[Change] = deque()
        while self._changes and len(given) < CHANGES_AT_ONCE:
            given.append(self._changes.popleft())
        self._changed = bool(self._changes)
        if self._slowed:
            self._earliest = began + SLOWED_TO
        self._again = context.again = None
        context.methods.begin_run()
        context.waits = context.stands_down = self._outputs.late = ""
        self._outputs.forget()
        self._forget_noted()

        self._in_a_run = True
        try:
            try:
                await self._set_up()
                if self._stopped:
                    return
                await self._calls.run(given, self._run_timeout)
            finally:
                self._in_a_run = False
        except TookTooLong as error:
            self._outputs.late = LATE_TEXT
            self._try_again(error, at_once=True, between=not context.on_time)
        except Exception as error:
            # What it hadn't come to yet. The one that failed isn't given to it again.
            self._changes.extendleft(reversed(given))
            self._changed = self._changed or bool(given)
            self._try_again(error, between=not context.on_time)
        else:
            await self._worked(began)
        self._log_what_it_did()

    def _is_new(self) -> None:
        self._settled = False
        self._outputs.begin_anew()

    def ended(self, why: str, called: bool) -> None:
        """The module's process ended. Another is started at once, or after a time when that happens over and
        over: what the last one asked for goes on with nobody looking after it, a minute at most."""
        if self._stopped:
            return
        self._outputs.lapse()
        if self._in_a_run:
            return
        self._try_again(Ended(why), between=True)
        self._at_once = True
        self._wake.set()

    async def _worked(self, began: float) -> None:
        self._failures = 0
        self._outputs.failing = False
        self.status.last_run_at = datetime.now(UTC)
        self._ask_again()
        self._next_period(began)
        self._see_to_its_channels()
        await self._outputs.count()
        self._start_noted()
        if not self._context.waits and not self._settled:
            self._settled = True
            self._outputs.settle()
        if not self._changes:
            self._left_out = False
        self._running()
        self._say()

    def _next_period(self, began: float) -> None:
        period = self.device.period
        if period is None:
            self._due = None
            return
        if self._due is None:
            self._due = began + period
        if self._due > began:
            # Run for something else, before its time
            return
        now = asyncio.get_running_loop().time()
        # On the clock, not after the run. Periods missed while a run took long are skipped.
        self._due += period
        if self._due < now:
            self._due += period * ((now - self._due) // period + 1)

    def _try_again(self, error: Exception, at_once: bool = False, between: bool = False) -> None:
        """A run failed. Its requests stay for one, and end at the second in a row.

        :param at_once: they end now: it isn't known what the run that's still going on would do
        :param between: it wasn't the period's own run, which still comes when it's due
        """
        self._failures += 1
        self._failed(ModuleError(f"{error}{self._later()}") if isinstance(error, Ended) else error)
        self._keep_off_failing(error)
        if at_once or self._failures == 2:
            self._gave_up()
            self._context.log.warning("What it asked for has ended, until it works again. What it keeps off stays off")
        elif self._failures > 2:
            # One that asks before it fails: that doesn't last either
            self._gave_up()
        now = asyncio.get_running_loop().time()
        again = now + min(self.device.period or TRY_AGAIN_MOST, TRY_AGAIN_MOST)
        if between:
            self._retry = again
        else:
            self._due = again
        # Something that changes runs it sooner, and not over and over
        self._earliest = now + SLOWED_TO
        self._say()

    # What's said of it

    def _remarked(self) -> None:
        self._say()

    def _say(self) -> None:
        """Tell the pages what it's doing, when that's something else now."""
        status, context = self.status, self._context
        note = SLOWED_TEXT if self._slowed else LEFT_OUT_TEXT if self._left_out else self._remark
        clock = context.waits == CLOCK_TEXT
        said = (context.shown, context.waits, note, clock, context.details)
        if said != (status.doing, status.waiting, status.note, status.waits_for_clock, status.details):
            status.doing, status.waiting, status.note, status.waits_for_clock, status.details = said
            if self._on_change is not None and not self._stopped:
                self._on_change(self.device.id, status)

    def _log_what_it_did(self) -> None:
        if did := self._outputs.did(self._context.shown):
            why = f" ({self._context.shown})" if self._context.shown else ""
            self._context.log.info("%s%s", did, why)


def _on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _channel_id(channel: Any) -> str:
    """The ID in an option of type channel, or the ID itself."""
    if channel is None:
        raise ModuleError("No channel is chosen")
    return str(getattr(channel, "channel", channel))


def _wanted(kind: str, label: str, state: str | None, amount: float | None) -> tuple[bool, float | None]:
    """Whether what's asked for is on, and its duty cycle. "On" alone is the last one it had."""
    if state not in (None, ON, OFF):
        raise ModuleError('A channel is set "on" or "off"')
    if amount is None:
        if state is None:
            raise ModuleError('A channel is set "on" or "off"' + (", or to a duty cycle" if kind == "pwm" else ""))
        return state == ON, None
    if kind != "pwm":
        raise ModuleError(f"{label} is on or off, and takes no amount")
    if isinstance(amount, bool) or not isinstance(amount, int | float) or not math.isfinite(amount):
        raise ModuleError("A duty cycle is a number")
    if not 0 <= amount <= 100 or (state == OFF and amount > 0):
        raise ModuleError("A duty cycle is from 0 to 100, and 0 when it's off")
    return amount > 0, float(amount) if amount > 0 else None
