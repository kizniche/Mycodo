"""Actions: the steps a Function or an Input has done, in order, beside its own work.

An Action is a device with a module, as the others: set up before its first run, in a thread of its own or,
a user's, in a process of its own. It has no task that runs it: its list does, one Action after the other,
so a wait of 90 seconds holds up neither the Function nor another list. One that fails, or takes longer than
its time, doesn't stop the next.

What an Action of a Function asks of an output is its Function's request (``ActionOutputs``): it ends when
the Function is deactivated or fails, like everything else the Function asks for.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mycodo.daemon.calling import Calls, TookTooLong
from mycodo.daemon.context import SHOWN_MOST, DeviceContext
from mycodo.daemon.functions import ActionOutputs
from mycodo.daemon.runner import RUNNING, SETUP_TIMEOUT, STOP_TIMEOUT, Runner, Status, reason
from mycodo.module import ModuleError
from mycodo.registry import LoadedModule
from mycodo.services import DeviceInfo
from mycodo.services.devices import START_OVER

# Seconds one run of an Action can take, when its module says nothing
ACTION_TIMEOUT = 60.0
# For one that takes as long as its option says: that long, and this much more
TAKES_MORE = 10.0
# Seconds an Action has to return in, once it's told that its run is over
END_WAIT = 5.0
# A list that's started over more often than this in some seconds is started over once in a while only,
# until it's fewer: two Functions whose Actions run each other would do nothing else
OVER_OFTEN, OVER_SECONDS, OVER_SLOWED_TO = 5, 10.0, 2.0
OVER_TEXT = "Its Actions are started over very often, so only once in a while for now. Maybe they start each other"
LATE_TEXT = "Its run was over before it returned: it can't switch anything until its next one"
STILL_BUSY = "it's still busy with its last run"

Log = logging.Logger | logging.LoggerAdapter[logging.Logger]


class StillBusy(ModuleError):
    """An Action is asked to run while it does: it never runs twice at once."""


def limit_of(module: LoadedModule, device: DeviceInfo) -> float:
    """Seconds one run of an Action can take."""
    takes = module.declaration.get("takes")
    if takes is not None:
        said = device.options.get(takes)
        return (float(said) if isinstance(said, int | float) else 0.0) + TAKES_MORE
    return float(module.declaration.get("time_limit", ACTION_TIMEOUT))


class ActionRunner(Runner):
    """One Action."""

    def __init__(
        self,
        module: LoadedModule,
        context: DeviceContext,
        on_change: Callable[[str, Status], None] | None = None,
        setup_timeout: float = SETUP_TIMEOUT,
        stop_timeout: float = STOP_TIMEOUT,
        calls: Calls | None = None,
    ) -> None:
        super().__init__(module, context, on_change, setup_timeout, stop_timeout, calls)
        assert self.device.parent_id is not None
        self.parent_id = self.device.parent_id
        self.limit = limit_of(module, self.device)
        # The runner of its Function or Input that it was started for: the daemon's
        self.owner: Runner | None = None
        outputs = context.outputs
        # What it asks of outputs, when it's a Function's: refused once its run is over and it goes on
        self._outputs: ActionOutputs | None = outputs if isinstance(outputs, ActionOutputs) else None

    def start(self) -> None:
        """It's ready: its module is set up when its list first comes to it."""
        if not self._stopped:
            self._set(RUNNING)

    @property
    def busy(self) -> bool:
        return self._lock.locked() or self.stuck

    async def run(self, values: Mapping[str, Any]) -> str:
        """One run, with the values of whatever has it run. Returns its line for the log. Raises StillBusy
        when it runs already, TookTooLong, and what its module raises."""
        if self._stopped:
            raise ModuleError(f"{self.device.name} was stopped")
        if self.busy:
            raise StillBusy(STILL_BUSY)
        async with self._lock:
            # Its last run may have been told to end: this is another one
            self._context.go_on()
            self._calls.go_on()
            if self._outputs is not None:
                self._outputs.late = ""
                self._outputs.did()
            try:
                # Not in its time: a module's process takes a while to start
                await self._set_up()
                said = await self._calls.call("run", self.limit, dict(values))
            except TookTooLong as error:
                self._is_late()
                self._ran(error)
                raise
            except Exception as error:
                self._ran(error)
                raise
            line = str(said).strip() if said is not None else ""
            line = line or (self._outputs.did() if self._outputs is not None else "") or "done"
            self._ran(None, line)
            return line

    def _is_late(self) -> None:
        """Its run is over, and its module is still at it: it's told, and what it asks for from now is refused."""
        self._context.stop()
        self._calls.stop()
        if self._outputs is not None:
            self._outputs.late = LATE_TEXT

    def _ran(self, error: Exception | None, line: str = "") -> None:
        self.status.last_run_at = datetime.now(UTC)
        if error is not None:
            self._failed(error)
        elif not self._stopped:
            self.status.doing = line[:SHOWN_MOST]
            self._running()
        if self._on_change is not None and not self._stopped:
            self._on_change(self.device.id, self.status)

    async def end_run(self, wait: float = END_WAIT) -> None:
        """Its list was ended while it ran. It's told to stop and has a moment to return: one that doesn't
        can switch nothing more, and a user's has its process ended."""
        if not self.stuck:
            return
        self._context.stop()
        self._calls.stop()
        running = self._calls.running
        if running is not None:
            await asyncio.wait({running}, timeout=wait)
        if running is None or running.done() or self._stopped:
            # It returned. Another call that runs by now isn't this one: its teardown(), or its next run.
            return
        self._is_late()
        why = f"Its run was ended, and it didn't return in {wait:g} seconds"
        if await self._calls.cut_off(why):
            self._context.log.warning("%s, so its process was ended", why)
        else:
            self._context.log.warning("%s: it's left out until it has", why)


@dataclass(frozen=True)
class Step:
    """An activated Action in its list."""

    id: str
    no_wait: bool


class Lists:
    """The lists of Actions of one running Function or Input, and the runs of them."""

    def __init__(
        self,
        parent: DeviceInfo,
        ids: tuple[str, ...],
        log: Log,
        runner_of: Callable[[str], ActionRunner | None],
        why_not: Callable[[str], str],
        remark: Callable[[str], None],
    ) -> None:
        """
        :param ids: the lists it has, "" where there's one
        :param log: the parent's: what each Action did is a line of it
        :param runner_of: an Action's runner by its ID, or None when it can't run
        :param why_not: why it can't
        :param remark: says something of how the lists are run on the parent's page, until it's taken back
        """
        self.name, self.ids, self.again = parent.name, ids, parent.actions_again
        self._log, self._runner_of, self._why_not, self._remark = log, runner_of, why_not, remark
        self._steps: dict[str, list[Step]] = {}
        # The run of each list, the Actions it has started, and those that it didn't wait for
        self._runs: dict[str, asyncio.Task[None]] = {}
        self._ran: dict[str, list[ActionRunner]] = {}
        self._beside: set[asyncio.Task[None]] = set()
        # Actions that are being told that their run is over
        self._ending: set[asyncio.Task[Any]] = set()
        # Lists it was said of that they still run, until they don't
        self._said: set[str] = set()
        # When each list was asked to start over lately, when it last did, and which are slowed
        self._overs: dict[str, deque[float]] = {}
        self._last_over: dict[str, float] = {}
        self._slowed: set[str] = set()
        # Why nothing is run any more
        self.closed = ""
        # Set once its Actions are started: a run that's asked for before waits for them
        self._ready = asyncio.Event()

    def take_up(self, parent: DeviceInfo, actions: Sequence[DeviceInfo]) -> None:
        """Its Actions as they are now, in their order. A run that's under way goes on with them."""
        self.name, self.again = parent.name, parent.actions_again
        self._steps = {
            which: [Step(one.id, one.no_wait) for one in actions if one.enabled and one.action_list == which]
            for which in self.ids
        }
        self._ready.set()

    @property
    def any(self) -> bool:
        """Whether it has an Action to run, as far as it's known yet."""
        return not self._ready.is_set() or any(self._steps.values())

    def running(self, which: str = "") -> bool:
        run = self._runs.get(which)
        return run is not None and not run.done()

    def check(self, which: str) -> None:
        """Raises ModuleError for a list there isn't."""
        if which not in self.ids:
            raise ModuleError(
                f"{self.name} has no list of Actions called {which[:40]}"
                if which
                else f"{self.name} has several lists of Actions: run_actions() says which"
            )

    def run(self, which: str, values: Mapping[str, Any]) -> bool:
        """Start a list, on the loop. False when it was left out because it still runs. Raises ModuleError
        for a list there isn't, and once nothing is run any more."""
        self.check(which)
        if self.closed:
            raise ModuleError(self.closed)
        given = {"name": self.name} | dict(values) | {"time": datetime.now(UTC)}
        running = self._runs.get(which)
        if running is None or running.done():
            self._runs[which] = asyncio.create_task(self._go(which, given), name=f"actions-{which}")
            return True
        if self.again != START_OVER or self._too_often(which):
            if which not in self._said:
                self._said.add(which)
                self._log.info("Its Actions still run: they're not started again until they're done")
            return False
        self._runs[which] = asyncio.create_task(self._start_over(which, running, given), name=f"actions-{which}")
        return True

    async def run_one(self, action_id: str, by: str = "") -> str:
        """Run one Action now, whatever list it's in. Returns its line. Raises LookupError for one that
        isn't running, and what its run raises."""
        if self.closed:
            raise ModuleError(self.closed)
        await self._ready.wait()
        runner = self._runner_of(action_id)
        if self.closed:
            raise ModuleError(self.closed)
        if runner is None:
            raise LookupError(self._why_not(action_id) or "The Action isn't active")
        name, by = runner.device.name, f", by {by}" if by else ""
        try:
            line = await runner.run({"name": self.name, "message": "Run now", "time": datetime.now(UTC)})
        except Exception as error:
            self._log.warning("%s: failed%s: %s", name, by, reason(error))
            raise
        self._log.info("%s: %s%s", name, line, by)
        return line

    async def _go(self, which: str, values: Mapping[str, Any]) -> None:
        """One run of a list."""
        ran = self._ran[which] = []
        try:
            await self._ready.wait()
            for step in list(self._steps.get(which, ())):
                if self.closed:
                    return
                if step not in self._steps.get(which, ()):
                    # Deleted, deactivated or set up another way since the run began
                    continue
                runner = self._runner_of(step.id)
                if runner is None:
                    self._log.warning("An Action wasn't run: %s", self._why_not(step.id) or "it isn't running")
                    continue
                ran.append(runner)
                if step.no_wait:
                    beside = asyncio.create_task(self._one(runner, values), name=f"action-{step.id}")
                    self._beside.add(beside)
                    beside.add_done_callback(self._beside.discard)
                else:
                    await self._one(runner, values)
        finally:
            self._said.discard(which)

    async def _one(self, runner: ActionRunner, values: Mapping[str, Any]) -> None:
        name = runner.device.name
        try:
            line = await runner.run(values)
        except StillBusy as error:
            self._log.warning("%s: left out: %s", name, error)
        except Exception as error:
            self._log.warning("%s: failed: %s", name, reason(error))
        else:
            self._log.info("%s: %s", name, line)

    async def _start_over(self, which: str, running: asyncio.Task[None], values: Mapping[str, Any]) -> None:
        ran = self._ran.get(which, [])
        beside = {task for task in self._beside if not task.done()}
        for task in (running, *beside):
            task.cancel()
        await asyncio.wait({running, *beside})
        # Every Action of the run that's still at it, also one that wasn't waited for
        await asyncio.gather(*(runner.end_run() for runner in ran))
        self._log.info("Its Actions are started over")
        await self._go(which, values)

    def _too_often(self, which: str) -> bool:
        """Whether a list isn't started over this time: it was, very often, a moment ago."""
        loop = asyncio.get_running_loop()
        now = loop.time()
        times = self._overs.setdefault(which, deque(maxlen=OVER_OFTEN + 1))
        times.append(now)
        self._look(which)
        if which not in self._slowed:
            return False
        if now - self._last_over.get(which, -OVER_SLOWED_TO) < OVER_SLOWED_TO:
            return True
        self._last_over[which] = now
        return False

    def _look(self, which: str) -> None:
        """See whether a list is asked to start over very often, and say so when that's something else now."""
        if self.closed:
            return
        loop = asyncio.get_running_loop()
        times = self._overs.get(which, deque())
        while times and times[0] <= loop.time() - OVER_SECONDS:
            times.popleft()
        slowed = len(times) > OVER_OFTEN
        if slowed and which not in self._slowed:
            self._slowed.add(which)
            self._log.warning("%s", OVER_TEXT)
        elif not slowed:
            self._slowed.discard(which)
        if slowed:
            # Looked at again when nothing asks any more
            loop.call_later(OVER_SECONDS, self._look, which)
        self._remark(OVER_TEXT if self._slowed else "")

    def stop_runs(self) -> None:
        """End the runs there are: the parent failed, or is stopped. What an Action was in the middle of
        is told to stop."""
        tasks = [run for run in self._runs.values() if not run.done()] + list(self._beside)
        for task in tasks:
            task.cancel()
        ran = [runner for runners in self._ran.values() for runner in runners]
        self._ran = {}
        if tasks or ran:
            ending = asyncio.create_task(self._end(tasks, ran), name="actions-end")
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)

    @staticmethod
    async def _end(tasks: list[asyncio.Task[None]], ran: list[ActionRunner]) -> None:
        if tasks:
            await asyncio.wait(tasks)
        await asyncio.gather(*(runner.end_run() for runner in ran), return_exceptions=True)

    def no_more(self, why: str) -> None:
        """No further Action is begun: the one that runs deactivated its own parent."""
        self.closed = why

    def close(self, why: str) -> None:
        """The parent is stopped: its runs end, and none is started."""
        self.closed = why
        self.stop_runs()

    async def ended(self) -> None:
        """Wait until what was ended has ended."""
        if self._ending:
            await asyncio.wait(set(self._ending))
