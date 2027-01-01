"""Actions: the steps a Function or an Input has done, in order, beside its own work.

An Action is a device with a module, as the others: set up before its first run, in a thread of its own or,
a user's, in a process of its own. Nothing runs it by itself: its list does, one Action after the other,
so a wait of 90 seconds holds up neither the Function nor another list. One that fails, or takes longer than
its time, doesn't stop the next. Each run is a task of the Action's own, so stopping the Action ends its
run wherever that is, also while its module's process is still being started.

What an Action of a Function asks of an output is its Function's request (``ActionOutputs``): it ends when
the Function is deactivated or fails, like everything else the Function asks for.
"""

import asyncio
import functools
import logging
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mycodo.daemon.calling import Calls, TookTooLong, seen
from mycodo.daemon.context import SHOWN_MOST, DeviceContext
from mycodo.daemon.functions import ActionOutputs
from mycodo.daemon.runner import RUNNING, SETUP_TIMEOUT, STOP_TIMEOUT, Runner, Status, reason
from mycodo.methods import MOST_POINTS
from mycodo.module import ModuleError
from mycodo.registry import LoadedModule
from mycodo.registry.check import TIME_LIMIT_MAX
from mycodo.services import DeviceInfo
from mycodo.services.devices import START_OVER

# Seconds one run of an Action can take, when its module says nothing
ACTION_TIMEOUT = 60.0
# For one that takes as long as its option says: that long, and this much more
TAKES_MORE = 10.0
# Seconds an Action has to return in, once it's told that its run is over
END_WAIT = 5.0
# How many lists wait for the ones before them at most: every step of a program that passed while Mycodo was off
# can be asked for at once. Past that, the oldest are left out.
MOST_IN_LINE = 2 * MOST_POINTS + 100
# A list that's started over more often than this in some seconds is started over once in a while only,
# until it's fewer: two Functions whose Actions run each other would do nothing else
OVER_OFTEN, OVER_SECONDS, OVER_SLOWED_TO = 5, 10.0, 2.0
OVER_TEXT = "Its Actions are started over very often, so only once in a while for now. Maybe they start each other"
LATE_TEXT = "Its run was over before it returned: it can't switch anything until its next one"
STILL_BUSY = "it's still busy with its last run"

Log = logging.Logger | logging.LoggerAdapter[logging.Logger]


class StillBusy(ModuleError):
    """An Action is asked to run while it does: it never runs twice at once."""


class Stopped(ModuleError):
    """An Action was stopped while it ran, or before it could: it was changed, moved, deactivated or deleted."""


def limit_of(module: LoadedModule, device: DeviceInfo) -> float:
    """Seconds one run of an Action can take."""
    takes = module.declaration.get("takes")
    if takes is not None:
        said = device.options.get(takes)
        # No longer than a module can say itself, whatever its option allows
        return min(float(said) if isinstance(said, int | float) else 0.0, TIME_LIMIT_MAX) + TAKES_MORE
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
        # Its runs, each a task of its own: stop() ends them as it ends any device's task, also while the
        # module's process is still being started
        self._runs: set[asyncio.Task[str]] = set()
        # The run its module was last called for
        self._last: asyncio.Task[str] | None = None
        # A run that's being told that it's over, with the task that does it
        self._ending: tuple[asyncio.Task[str], asyncio.Task[None]] | None = None

    def start(self) -> None:
        """It's ready: its module is set up when its list first comes to it."""
        if not self._stopped:
            self._set(RUNNING)

    def _tasks(self) -> set[asyncio.Task[Any]]:
        ending: set[asyncio.Task[Any]] = {self._ending[1]} if self._ending is not None else set()
        return super()._tasks() | self._runs | ending

    @property
    def busy(self) -> bool:
        return self._lock.locked() or self.stuck or any(not run.done() for run in self._runs)

    def begin(self, values: Mapping[str, Any]) -> "asyncio.Task[str]":
        """Begin one run, with the values of whatever has it run. ``result()`` waits for it. Raises Stopped,
        and StillBusy when it runs already."""
        if self._stopped:
            raise Stopped(f"{self.device.name} was stopped")
        if self.busy:
            raise StillBusy(STILL_BUSY)
        run = asyncio.create_task(self._run(dict(values)), name=f"run-{self.device.id}")
        self._runs.add(run)
        run.add_done_callback(self._runs.discard)
        # One that nobody waits for any more may still fail
        run.add_done_callback(seen)
        return run

    async def result(self, run: "asyncio.Task[str]") -> str:
        """Wait for a run, and return its line for the log. Whoever waits and is ended, ends the run. Raises
        Stopped when the Action was stopped meanwhile, TookTooLong, and what its module raises."""
        try:
            return await run
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if self._stopped and not (me is not None and me.cancelling()):
                raise Stopped(f"{self.device.name} was stopped") from None
            raise

    async def run(self, values: Mapping[str, Any]) -> str:
        """One run, from its beginning to its line for the log."""
        return await self.result(self.begin(values))

    async def _run(self, values: dict[str, Any]) -> str:
        async with self._lock:
            if self._stopped:
                raise Stopped(f"{self.device.name} was stopped")
            self._last = asyncio.current_task()
            # Its last run may have been told to end: this is another one
            self._context.go_on()
            self._calls.go_on()
            if self._outputs is not None:
                self._outputs.late = ""
                self._outputs.did()
            try:
                # Not in its time: a module's process takes a while to start
                await self._set_up()
                if self._stopped:
                    raise Stopped(f"{self.device.name} was stopped")
                said = await self._calls.call("run", self.limit, values)
            except Stopped:
                raise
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

    def at(self, run: "asyncio.Task[str]") -> bool:
        """Whether a run is still at it: its task runs, or the call of its module it made hasn't returned.
        Not a later run, which is another one's."""
        return not self._stopped and (not run.done() or (self._last is run and self.stuck))

    async def end_run(self, run: "asyncio.Task[str]", wait: float = END_WAIT) -> None:
        """A run's list was ended while it ran. It's told to stop and has a moment to return: one that
        doesn't can switch nothing more, and a user's has its process ended. Whoever asks needn't stay:
        it's done all the same, once for a run."""
        if not self.at(run):
            return
        if self._ending is None or self._ending[0] is not run:
            self._ending = (run, asyncio.create_task(self._end_run(run, wait), name=f"end-run-{self.device.id}"))
        telling = self._ending[1]
        try:
            await asyncio.shield(telling)
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if telling.cancelled() and not (me is not None and me.cancelling()):
                # The Action was stopped meanwhile, which ends all of it
                return
            raise

    async def _end_run(self, run: "asyncio.Task[str]", wait: float) -> None:
        if not run.done():
            run.cancel()
            await asyncio.wait({run})
        if self._stopped or self._last is not run or not self.stuck:
            return
        self._context.stop()
        self._calls.stop()
        running = self._calls.running
        if running is not None:
            await asyncio.wait({running}, timeout=wait)
        if running is None or running.done() or self._stopped or self._last is not run:
            # It returned. Another call that runs by now isn't this run's: its teardown(), or its next run.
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


@dataclass
class _List:
    """One list of a parent, and how it's run."""

    # Its run
    task: "asyncio.Task[None] | None" = None
    # The runs of Actions it began that may still be at it, also of a run of it before this one
    began: list[tuple[ActionRunner, "asyncio.Task[str]"]] = field(default_factory=list)
    # Those it didn't wait for
    beside: set["asyncio.Task[bool]"] = field(default_factory=set)
    # Whether it was said that it still runs, until it doesn't
    said: bool = False
    # When it was asked to start over lately, when it last did, and whether that's slowed
    overs: deque[float] = field(default_factory=lambda: deque(maxlen=OVER_OFTEN + 1))
    last_over: float = -OVER_SLOWED_TO
    slowed: bool = False
    # Looks again whether it's still asked that often, when nothing asks any more
    look: asyncio.TimerHandle | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    @property
    def still_beside(self) -> bool:
        """Whether an Action it didn't wait for still runs, of this run or one before."""
        return any(not task.done() for task in self.beside)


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
        undoes: Mapping[str, str] | None = None,
    ) -> None:
        """
        :param ids: the lists it has, "" where there's one
        :param log: the parent's: what each Action did is a line of it
        :param runner_of: an Action's runner by its ID, or None when it can't run
        :param why_not: why it can't
        :param remark: says something of how the lists are run on the parent's page, until it's taken back
        :param undoes: the lists that undo another, each with that one
        """
        self._undoes = dict(undoes or {})
        self.name, self.ids, self.again = parent.name, ids, parent.actions_again
        self._log, self._runner_of, self._why_not, self._remark = log, runner_of, why_not, remark
        self._steps: dict[str, list[Step]] = {}
        self._of = {which: _List() for which in ids}
        # Actions that are being told that their run is over
        self._ending: set[asyncio.Task[Any]] = set()
        # Why nothing is run any more
        self.closed = ""
        # Set once its Actions are started: a run that's asked for before waits for them
        self._ready = asyncio.Event()
        # Runs that are to come one after the other, and what sees to them
        self._line: deque[tuple[str, dict[str, Any]]] = deque()
        self._in_line: asyncio.Task[None] | None = None
        # The list of those that's at it, or was last. None: it hasn't begun with the first
        self._at: str | None = None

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
        one = self._of.get(which)
        return one is not None and one.running

    def check(self, which: str) -> None:
        """Raises ModuleError for a list there isn't."""
        if which not in self.ids:
            raise ModuleError(
                f"{self.name} has no list of Actions called {which[:40]}"
                if which
                else f"{self.name} has several lists of Actions: run_actions() says which"
            )

    def run(self, which: str, values: Mapping[str, Any], time: datetime | None = None) -> bool:
        """Start a list, on the loop. False when it was left out because it still runs. Raises ModuleError
        for a list there isn't, and once nothing is run any more.

        :param time: what the Actions are told as the time of what they're run for. None: now
        """
        self.check(which)
        if self.closed:
            raise ModuleError(self.closed)
        given = {"name": self.name} | dict(values) | {"time": time or datetime.now(UTC)}
        one = self._of[which]
        over = self.again == START_OVER
        if one.running or (over and one.still_beside):
            # Started over: what still runs of its last run ends, also when that's only an Action it
            # didn't wait for
            if over and not self._too_often(which):
                one.task = asyncio.create_task(self._start_over(which, one.task, given), name=f"actions-{which}")
                one.task.add_done_callback(self._looked_at)
                return True
            if one.running:
                if not one.said:
                    one.said = True
                    self._log.info("Its Actions still run: they're not started again until they're done")
                return False
        one.task = asyncio.create_task(self._go(which, given), name=f"actions-{which}")
        one.task.add_done_callback(self._looked_at)
        return True

    def run_in_order(self, runs: Iterable[tuple[str, Mapping[str, Any]]]) -> None:
        """Start lists one after the other, on the loop: the next begins when the one before it is done.

        When some from before still go on, these come after them, or with "start over" in their place. One
        that waits and whose time is over by now isn't run, and neither is what undoes it: with Actions that
        take longer than what they're for, it would fall further and further behind. What undoes one that had
        its turn is run in any case, and to its end: a step that switched a pump on has it switched off.

        Raises ModuleError for a list there isn't, and once nothing is run any more.
        """
        wanted = [(which, dict(values) | {"time": datetime.now(UTC)}) for which, values in runs]
        for which, _ in wanted:
            self.check(which)
        if self.closed:
            raise ModuleError(self.closed)
        if not wanted:
            return
        if self._in_line is None or self._in_line.done():
            self._line += wanted
            self._go_in_order()
            return
        # None: it's about to begin with the first
        at = self._at
        over = self.again == START_OVER and not self._too_often(at if at is not None else wanted[0][0])
        wanted = self._without_what_is_over(wanted, over)
        self._line += wanted
        if over and at is not None and at not in self._undoes:
            self._in_line.cancel()
            self._go_in_order(ending=at)

    def _go_in_order(self, ending: str | None = None) -> None:
        self._at = ending
        self._in_line = asyncio.create_task(self._go_through(ending), name="actions-in-order")
        self._in_line.add_done_callback(self._looked_at)

    def _without_what_is_over(
        self, wanted: list[tuple[str, dict[str, Any]]], over: bool
    ) -> list[tuple[str, dict[str, Any]]]:
        """Those that are to wait too, once what's over with them is left out: a step's Actions that never had
        their turn, when the next step begins.

        :param over: they come in the place of all that waits, but for what undoes a list that had its turn
        """
        out, last = [], ""
        if over:
            waited, self._line = self._line, deque()
            for one in waited:
                if one[0] in self._undoes and self._undoes[one[0]] != last:
                    self._line.append(one)
                else:
                    out.append(one)
                last = one[0]
        elif self._line and self._line[-1][0] in self._undoes.values():
            last = self._line[-1][0]
            out.append(self._line.pop())
        if last and self._undoes.get(wanted[0][0]) == last:
            out, wanted = [*out, wanted[0]], wanted[1:]
        while len(self._line) > MOST_IN_LINE:
            out.append(self._line.popleft())
        if out:
            said = ", ".join(str(values.get("message") or which or "its Actions") for which, values in out)
            self._log.warning("Left out, as its time was over while the Actions before it still ran: %s", said)
        return wanted

    async def _go_through(self, ending: str | None = None) -> None:
        """
        :param ending: a list whose run is ended first
        """
        if ending is not None:
            await self._end_run_of(ending, self._of[ending].task)
            self._log.info("Its Actions that still ran are ended, for those that are due now")
        while self._line and not self.closed:
            which, values = self._line[0]
            one, self._at = self._of[which], which
            if one.running and self.again != START_OVER:
                # From before. Not said as left out: it comes after it
                assert one.task is not None
                await asyncio.wait({one.task})
                continue
            undone = self._of.get(self._undoes.get(which, ""))
            if undone is not None and undone.running:
                # Run once more meanwhile, beside the line: what it does isn't to come after what undoes it
                assert undone.task is not None
                if self.again == START_OVER:
                    await self._end_run_of(self._undoes[which], undone.task)
                else:
                    await asyncio.wait({undone.task})
                continue
            self._line.popleft()
            if self._steps.get(which) or not self._ready.is_set():
                self.run(which, values)
                if one.task is not None:
                    await asyncio.wait({one.task})

    def _looked_at(self, task: "asyncio.Task[None]") -> None:
        """A run of a list is over: what nobody foresaw is a line of the parent's log, not lost."""
        if not task.cancelled() and (error := task.exception()) is not None:
            self._log.error("Its Actions ended with something unforeseen: %s", reason(error), exc_info=error)

    async def run_one(self, action_id: str, by: str = "", wait: bool = True) -> str | None:
        """Run one Action now, whatever list it's in. Returns its line, or None when it isn't waited for.
        Raises LookupError for one that isn't running, and what its run raises.

        The run isn't tied to whoever asks: it goes on when the wait is given up, and its line is written
        when it's done. It ends with its Action, as every run.
        """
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
            run = runner.begin({"name": self.name, "message": "Run now", "time": datetime.now(UTC)})
        except ModuleError as error:
            self._log.warning("%s: left out%s: %s", name, by, error)
            raise
        run.add_done_callback(functools.partial(self._ran_one, name, by))
        if not wait:
            return None
        try:
            return await asyncio.shield(run)
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if run.cancelled() and not (me is not None and me.cancelling()):
                raise Stopped(f"{name} was stopped") from None
            raise

    def _ran_one(self, name: str, by: str, run: "asyncio.Task[str]") -> None:
        if run.cancelled():
            self._log.warning("%s: its run%s was ended: it was changed, moved or stopped while it ran", name, by)
        elif (error := run.exception()) is not None:
            self._log.warning("%s: failed%s: %s", name, by, reason(error))
        else:
            self._log.info("%s: %s%s", name, run.result(), by)

    async def _go(self, which: str, values: Mapping[str, Any]) -> None:
        """One run of a list."""
        one = self._of[which]
        one.began = [(runner, run) for runner, run in one.began if runner.at(run)]
        try:
            await self._ready.wait()
            steps = list(self._steps.get(which, ()))
            for at, step in enumerate(steps):
                if self.closed:
                    return
                if step not in self._steps.get(which, ()):
                    # Deleted, deactivated or set up another way since the run began
                    continue
                runner = self._runner_of(step.id)
                if runner is None:
                    self._log.warning("An Action wasn't run: %s", self._why_not(step.id) or "it isn't running")
                    continue
                if step.no_wait:
                    beside = asyncio.create_task(self._one(one, runner, values), name=f"action-{step.id}")
                    one.beside.add(beside)
                    beside.add_done_callback(one.beside.discard)
                elif not await self._one(one, runner, values):
                    if at + 1 < len(steps):
                        # What comes after a wait would come early
                        self._log.warning("The Actions after %s aren't run this time", runner.device.name)
                    return
        finally:
            one.said = False

    async def _one(self, one: _List, runner: ActionRunner, values: Mapping[str, Any]) -> bool:
        """Run an Action and say what came of it. False when it was stopped in the middle of its run."""
        name = runner.device.name
        try:
            run = runner.begin(values)
        except ModuleError as error:
            self._log.warning("%s: left out: %s", name, error)
            return True
        one.began.append((runner, run))
        try:
            line = await runner.result(run)
        except Stopped:
            self._log.warning("%s: its run was ended: it was changed, moved or stopped while it ran", name)
            return False
        except Exception as error:
            self._log.warning("%s: failed: %s", name, reason(error))
        else:
            self._log.info("%s: %s", name, line)
        return True

    async def _start_over(self, which: str, running: "asyncio.Task[None] | None", values: Mapping[str, Any]) -> None:
        await self._end_run_of(which, running)
        self._log.info("Its Actions are started over")
        await self._go(which, values)

    async def _end_run_of(self, which: str, running: "asyncio.Task[None] | None") -> None:
        """End a list's run, and wait until each of its Actions has returned."""
        one = self._of[which]
        # This list's, and no other's: the run, and the Actions it didn't wait for
        tasks = {task for task in (running, *one.beside) if task is not None and not task.done()}
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        # Every Action it began that's still at it. They stay noted until they've returned: if this is
        # ended first, by the next start over, that one waits for them too.
        ends = await asyncio.gather(*(runner.end_run(run) for runner, run in list(one.began)), return_exceptions=True)
        for error in ends:
            if isinstance(error, Exception):
                # The list is started over all the same
                self._log.error("An Action's run couldn't be ended: %s", reason(error), exc_info=error)

    def _too_often(self, which: str) -> bool:
        """Whether a list isn't started over this time: it was, very often, a moment ago."""
        one, now = self._of[which], asyncio.get_running_loop().time()
        one.overs.append(now)
        self._look(which)
        if not one.slowed:
            return False
        if now - one.last_over < OVER_SLOWED_TO:
            return True
        one.last_over = now
        return False

    def _look(self, which: str) -> None:
        """See whether a list is asked to start over very often, and say so when that's something else now."""
        if self.closed:
            return
        one, loop = self._of[which], asyncio.get_running_loop()
        while one.overs and one.overs[0] <= loop.time() - OVER_SECONDS:
            one.overs.popleft()
        slowed = len(one.overs) > OVER_OFTEN
        if slowed and not one.slowed:
            self._log.warning("%s", OVER_TEXT)
        one.slowed = slowed
        if slowed and one.look is None:
            # Looked at again when nothing asks any more: one timer for a list, however often it's asked
            one.look = loop.call_later(OVER_SECONDS, self._look_again, which)
        self._remark(OVER_TEXT if any(each.slowed for each in self._of.values()) else "")

    def _look_again(self, which: str) -> None:
        self._of[which].look = None
        self._look(which)

    def stop_runs(self) -> None:
        """End the runs there are: the parent failed, or is stopped. What an Action was in the middle of
        is told to stop."""
        self._line.clear()
        if self._in_line is not None:
            self._in_line.cancel()
            self._in_line = None
        tasks: list[asyncio.Task[Any]] = []
        began: list[tuple[ActionRunner, asyncio.Task[str]]] = []
        for one in self._of.values():
            tasks += [task for task in (one.task, *one.beside) if task is not None and not task.done()]
            began += one.began
            one.began = []
        for task in tasks:
            task.cancel()
        if tasks or began:
            ending = asyncio.create_task(self._end(tasks, began), name="actions-end")
            self._ending.add(ending)
            ending.add_done_callback(self._ending.discard)

    @staticmethod
    async def _end(tasks: list["asyncio.Task[Any]"], began: list[tuple[ActionRunner, "asyncio.Task[str]"]]) -> None:
        if tasks:
            await asyncio.wait(tasks)
        await asyncio.gather(*(runner.end_run(run) for runner, run in began), return_exceptions=True)

    def no_more(self, why: str) -> None:
        """No further Action is begun: the one that runs deactivated its own parent."""
        self.closed = why

    def close(self, why: str) -> None:
        """The parent is stopped: its runs end, and none is started."""
        self.closed = why
        for one in self._of.values():
            if one.look is not None:
                one.look.cancel()
                one.look = None
        self.stop_runs()

    @property
    def are_ending(self) -> bool:
        """Whether runs that were ended still go on."""
        return bool(self._ending)

    async def ended(self) -> None:
        """Wait until what was ended has ended."""
        if self._ending:
            await asyncio.wait(set(self._ending))
