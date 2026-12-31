"""Running one device: calling its module on time, and keeping track of how it's doing.

One call at a time per device. A call that fails or takes too long marks the device as in error with the
reason, and the next period tries again: a sensor that drops off for a minute comes back on its own.

Where the module runs is ``calling``'s and ``apart``'s: Mycodo's own in the daemon, every other in a
process of its own. A thread can't be stopped from outside, so of a module in the daemon a call that
takes longer than its limit goes on, the device says it's still busy, and nothing else of the module is
called until it returns. A process can be ended, and is.
"""

import asyncio
import contextlib
import logging
import math
import zlib
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from mycodo.daemon.calling import Calls, Here, TookTooLong
from mycodo.daemon.context import DeviceContext
from mycodo.daemon.methods import Picked
from mycodo.isolation.wire import ModuleFault
from mycodo.module import ModuleError
from mycodo.module.loading import ModuleLoadError
from mycodo.registry import LoadedModule
from mycodo.registry import options as option_tools
from mycodo.registry.commands import commands as declared_commands

# Seconds a module's setup(), one measure() and teardown() may take
SETUP_TIMEOUT = 60.0
MEASURE_TIMEOUT = 30.0
TEARDOWN_TIMEOUT = 10.0
# Seconds one of a module's commands may take
COMMAND_TIMEOUT = 60.0
# Seconds a device being stopped is waited for, before the daemon goes on without it
STOP_TIMEOUT = 10.0
# Seconds before a listening Input that failed is started again
RETRY_INTERVAL = 15.0
# Failed reads in a row before an Input is set up again, and the most seconds it then waits before
# the next try, as the waits grow (a period longer than this is waited)
SET_UP_AGAIN_AFTER = 3
SET_UP_AGAIN_MOST = 600.0
# First reads are spread over this share of the period, and at most this many seconds
SPREAD_SHARE, SPREAD_MOST = 0.25, 5.0

STARTING, RUNNING, ERROR, STOPPED = "starting", "running", "error", "stopped"


@dataclass
class Status:
    """How a device is doing."""

    state: str = STARTING
    # Why, when the state is error
    message: str = ""
    # Failures since the device was started
    errors: int = 0
    last_measured_at: datetime | None = None
    # The newest values by channel, as the module reported them. Only what is a number: a value
    # that isn't one isn't stored either.
    last_values: dict[int, float] = field(default_factory=dict)
    # For a Function: the line it says of what it's doing, why it can't know yet what it wants, and what
    # Mycodo says of how it runs. Whether it's the clock it waits for.
    doing: str = ""
    waiting: str = ""
    note: str = ""
    waits_for_clock: bool = False
    # And what it says of that for a program: numbers, texts, yes or no
    details: dict[str, Any] = field(default_factory=dict)
    last_run_at: datetime | None = None
    # When an Output that couldn't be set up is tried again
    next_try_at: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "doing": self.doing,
            "waiting": self.waiting,
            "note": self.note,
            "waits_for_clock": self.waits_for_clock,
            "details": dict(self.details),
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "next_try_at": self.next_try_at.isoformat() if self.next_try_at else None,
            "state": self.state,
            "message": self.message,
            "errors": self.errors,
            "last_measured_at": self.last_measured_at.isoformat() if self.last_measured_at else None,
            "last_values": {str(channel): value for channel, value in self.last_values.items()},
        }


class Runner:
    """One running device of any kind: its module's setup and teardown, one call at a time, and how it's doing."""

    def __init__(
        self,
        module: LoadedModule,
        context: DeviceContext,
        on_change: Callable[[str, Status], None] | None = None,
        setup_timeout: float = SETUP_TIMEOUT,
        stop_timeout: float = STOP_TIMEOUT,
        calls: Calls | None = None,
    ) -> None:
        """
        :param calls: where its module runs. None: in the daemon
        """
        self.device = context.device
        self.status = Status()
        self._module = module
        self._context = context
        context.on_problem, context.on_refused = self._problem, self._refused
        # What the module said is wrong, until it says it's right: "" when nothing is
        self._said = ""
        # Channels whose last value isn't one it can have, with what's wrong
        self._impossible: dict[int, str] = {}
        self._calls = calls if calls is not None else Here(module, context)
        self._on_change = on_change
        self._setup_timeout = setup_timeout
        self._stop_timeout = stop_timeout
        self._ready = False
        self._stopped = False
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        # A setup() that ran past its limit: when it has finished, the device is ready after all
        self._late_setup: asyncio.Future[Any] | None = None
        # Commands that were asked for and wait for their turn or run now
        self._commands: set[asyncio.Task[Any]] = set()
        # What Mycodo says of how the device is used, on its page: each text by what it's about
        self._remarks: dict[str, str] = {}

    def _tasks(self) -> set[asyncio.Task[Any]]:
        """What of the device is running on the loop now: ended when the device is stopped."""
        return self._commands | ({self._task} if self._task is not None else set())

    async def command(self, name: str, fields: Mapping[str, Any], by: str = "") -> str:
        """Run one of the commands the module declares, once what it's doing is done. Returns what it
        says. Raises LookupError for one it doesn't have, InvalidOptions for fields that don't fit, and
        what the module raises: that's told to who asked, and the device isn't in error for it."""
        command = next((one for one in declared_commands(self._module) if one["id"] == name), None)
        if command is None:
            raise LookupError(f"{self.device.name} has no command {name}")
        declared = command.get("fields", [])
        model = option_tools.build_model(f"{self._module.id}_{name}", declared)
        given = option_tools.validate(model, fields)
        missing = option_tools.missing_required(declared, option_tools.to_stored(given))
        if missing:
            raise option_tools.InvalidOptions({path: "This is needed" for path in missing})
        if self._stopped:
            raise ModuleError(f"{self.device.name} was stopped")
        values = {option["id"]: getattr(given, option["id"]) for option in declared}
        if all(one["id"] != name for one in self._module.declaration.get("commands", ())):
            # Mycodo's own, which the module knows nothing of
            self._context.log.info("%s%s", command["label"], f", by {by}" if by else "")
            if not self.start_over(str(values.get("method") or "")):
                raise ModuleError("It has no method to start over with")
            return "It begins again from its start"
        # A task of its own, so stop() can end it like the device's own task
        doing = asyncio.create_task(self._command(name, values), name=f"command-{self.device.id}")
        self._commands.add(doing)
        doing.add_done_callback(self._commands.discard)
        self._context.log.info("%s%s", command["label"], f", by {by}" if by else "")
        try:
            said = await doing
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if self._stopped and not (me is not None and me.cancelling()):
                raise ModuleError(f"{self.device.name} was stopped") from None
            raise
        except Exception as error:
            self._context.log.warning("%s: %s", command["label"], reason(error))
            raise
        return "" if said is None else str(said)

    async def _command(self, name: str, values: Mapping[str, Any]) -> Any:
        async with self._turn_for_a_command():
            if self._stopped:
                raise ModuleError(f"{self.device.name} was stopped")
            if self.stuck and not self._calls.is_async(name):
                raise ModuleError(f"{self.device.name} is busy: a call of its module hasn't returned yet")
            return await self._in_its_turn(name, values)

    async def _in_its_turn(self, name: str, values: Mapping[str, Any]) -> Any:
        await self._set_up()
        return await self._calls.call(name, COMMAND_TIMEOUT, fields=values)

    @property
    def picked(self) -> dict[str, Picked]:
        """The methods that are picked in its options, by the option."""
        return self._context.methods.picked

    def take_up_methods(self, picked: Mapping[str, Picked]) -> None:
        """Its methods as they are now: one of them, or one that they hold, may have been changed."""
        self._context.methods.use(picked)

    def close_methods(self) -> None:
        """It's taken out of service: what still runs of it saves no place in a method any more."""
        self._context.methods.close()

    def start_over(self, which: str = "") -> bool:
        """Begin again with the method of an option, or with all it has. Returns whether there was one."""
        return self._context.methods.start_over(which)

    def clock_was_moved(self, seconds: float, was_right: bool) -> None:
        """The system's clock was set by so many seconds, or is known to be right now."""
        self._context.methods.clock_was_set(seconds, was_right)

    def _turn_for_a_command(self) -> contextlib.AbstractAsyncContextManager[Any]:
        return self._lock

    @property
    def stuck(self) -> bool:
        """True while a call of the module that holds up all others hasn't returned."""
        return self._calls.stuck

    @property
    def log(self) -> logging.Logger | logging.LoggerAdapter[logging.Logger]:
        """The device's log."""
        return self._context.log

    def remark(self, about: str, text: str) -> None:
        """Say something of how the device is used, on its page, until it's taken back with nothing: that
        its Actions are started over very often, or that modules run its commands very often.

        :param about: what it's about: taking one back leaves the others
        """
        if text == self._remarks.get(about, ""):
            return
        if text:
            self._remarks[about] = text
        else:
            del self._remarks[about]
        self._remarked()

    @property
    def _remark(self) -> str:
        return ". ".join(self._remarks.values())

    def _remarked(self) -> None:
        if self.status.note != self._remark:
            self.status.note = self._remark
            if self._on_change is not None and not self._stopped:
                self._on_change(self.device.id, self.status)

    def reading(self) -> list[tuple[int, int]]:
        """The I2C buses and addresses the device is using, while it's running as it should."""
        return self._context.bus.addresses() if self.status.state == RUNNING else []

    async def stop(self) -> bool:
        """Stop the device: let a call that's running finish, then let the module release its hardware.

        Returns False when a call of the module still hasn't returned after the time it's given.
        The module's teardown() isn't run then, since the module is still in the middle of
        something: finish() runs it once the call has returned.
        """
        self._stopped = True
        self._context.stop()
        self._calls.stop()
        tasks = self._tasks()
        self._task = None
        if tasks:
            for task in tasks:
                task.cancel()
            # With a limit: a module that swallows the cancellation doesn't hold up the daemon
            _, running = await asyncio.wait(tasks, timeout=self._stop_timeout)
            if running:
                self._context.log.warning("The device's task didn't end when it was stopped")
        if self._calls.running is not None and self.stuck:
            await asyncio.wait({self._calls.running}, timeout=self._stop_timeout)
        cut_off = f"A call of the module didn't return in {self._stop_timeout:g} seconds after the device was stopped"
        if self.stuck and await self._calls.cut_off(cut_off):
            self._context.log.warning("%s, so its process was ended. Its teardown() isn't run", cut_off)
        self._set(STOPPED)
        if self.stuck:
            self._context.log.warning(
                "A call of the module still hasn't returned %g seconds after the device was stopped. "
                "Its teardown() isn't run until it does",
                self._stop_timeout,
            )
            return False
        await self._tear_down()
        return await self._done()

    async def finish(self) -> bool:
        """For a device that was stuck when it was stopped: run its teardown() if its call has returned by now."""
        if self.stuck:
            return False
        await self._tear_down()
        return await self._done()

    async def _done(self) -> bool:
        """Whether nothing of the module is running any more. Its thread or its process ends then."""
        if self.stuck:
            # It's teardown() that hasn't returned: the device isn't started again under it
            return False
        await self._calls.close()
        self._context.close()
        return True

    async def _set_up(self) -> None:
        """See to it that the module is set up."""
        if await self._calls.begin():
            self._ready = False
            self._is_new()
        self._take_late_setup()
        if not self._ready:
            before = self._calls.running
            try:
                await self._calls.call("setup", self._setup_timeout)
            except TookTooLong as error:
                self._late_setup = error.call
                self._let_go()
                raise
            except asyncio.CancelledError:
                # Stopped in the middle of it. In a thread it goes on, and what it opens is
                # released once it has finished. It can have finished in this very moment, too.
                if self._calls.running is not before:
                    self._late_setup = self._calls.running
                else:
                    self._let_go()
                raise
            except Exception:
                # What it took before it failed is free for the next try
                self._let_go()
                raise
            self._ready = True

    def _is_new(self) -> None:
        """There's a new instance of the module, which knows nothing of what the one before it did."""

    def _take_late_setup(self) -> None:
        """Take note of a setup() that ran past its limit, once it has finished.

        If it worked, the device is ready: calling it again would open the hardware a second
        time, and its teardown() is owed. While it's still running it's kept, so that isn't lost.
        """
        late = self._late_setup
        if late is None or not late.done():
            return
        self._late_setup = None
        if late.cancelled():
            return
        error = late.exception()
        if error is None:
            self._ready = True
        else:
            self._context.log.error("setup() failed after its time was over: %s", reason(error))
            self._let_go()

    def _let_go(self) -> None:
        """Free the pins and buses the module took and didn't let go of itself: it asks for them again
        when it's set up again. A pin stays at the level it has. Not under a call that's still running."""
        if not self.stuck:
            self._context.bus.let_go()

    async def _tear_down(self) -> None:
        """Let the module release what its setup() opened, if it got that far."""
        self._take_late_setup()
        # What it said was wrong was the module's as it was set up
        self._said = ""
        self._impossible = {}
        if self._ready and self._calls.is_there:
            try:
                await self._calls.call("teardown", TEARDOWN_TIMEOUT)
            except Exception as error:
                self._context.log.warning("teardown() failed: %s", reason(error))
        self._ready = False
        self._let_go()

    def ended(self, why: str, called: bool) -> None:
        """The module's process ended. The next call starts another.

        :param called: whether something of it was being called: that failed, then
        """
        if not self._stopped and not called:
            self._failed(ModuleError(why + self._later()))

    def _later(self) -> str:
        """When the module's next process is started, for one that ended several times in a row."""
        rest = self._calls.rest()
        return f": the next is started after {in_words(rest)}" if rest > 0 else ""

    def _failed(self, error: Exception) -> None:
        self.status.errors += 1
        if isinstance(error, ModuleError):
            self._context.log.error("%s", error)
        elif isinstance(error, ModuleFault | ModuleLoadError):
            # What happened in its process, not here
            trace = error.trace if isinstance(error, ModuleFault) else ""
            self._context.log.error("%s%s", reason(error), f"\n{trace}" if trace else "")
        else:
            self._context.log.error("%s", reason(error), exc_info=error)
        if not self._stopped:
            self._set(ERROR, reason(error))

    def _problem(self, message: str) -> None:
        """What the module says is wrong while it runs: shown as an error until it says it's right."""
        if self._stopped:
            return
        if message and message != self._said:
            self.status.errors += 1
            if self._context.may_log():
                self._context.log.warning("%s", message)
        self._said = message
        if self.status.state in (RUNNING, ERROR):
            self._running()

    def _refused(self, said: dict[int, str]) -> None:
        """A module stored values itself: a channel's that can't be is shown until one comes that can."""
        if self._stopped:
            return
        for channel, wrong in said.items():
            if wrong:
                self.status.errors += 1
                if self._context.may_log():
                    self._context.log.warning("%s", wrong)
                self._impossible[channel] = wrong
            else:
                self._impossible.pop(channel, None)
        if self.status.state in (RUNNING, ERROR):
            self._running()

    def _running(self) -> None:
        """Running as it should: unless the module said something's wrong, and not yet that it's right."""
        wrong = [one for one in (self._said, *self._impossible.values()) if one]
        if wrong:
            self._set(ERROR, "; ".join(wrong))
        else:
            self._set(RUNNING)

    def _next_try(self, seconds: float | None) -> None:
        """Say when it's tried again: None once that has begun."""
        self.status.next_try_at = datetime.now(UTC) + timedelta(seconds=seconds) if seconds is not None else None
        if self._on_change is not None:
            self._on_change(self.device.id, self.status)

    def _set(self, state: str, message: str = "") -> None:
        changed = (self.status.state, self.status.message) != (state, message)
        self.status.state, self.status.message = state, message
        if state != ERROR:
            self.status.next_try_at = None
        if changed and self._on_change is not None:
            self._on_change(self.device.id, self.status)


class InputRunner(Runner):
    """An Input: its module is asked to measure every period, or left to listen."""

    def __init__(
        self,
        module: LoadedModule,
        context: DeviceContext,
        on_change: Callable[[str, Status], None] | None = None,
        measure_timeout: float | None = None,
        setup_timeout: float = SETUP_TIMEOUT,
        stop_timeout: float = STOP_TIMEOUT,
        retry_interval: float = RETRY_INTERVAL,
        calls: Calls | None = None,
        before: Callable[[], AbstractAsyncContextManager[None]] = contextlib.nullcontext,
    ) -> None:
        """
        :param before: what's done around each measurement: its Pre Output
        """
        super().__init__(module, context, on_change, setup_timeout, stop_timeout, calls)
        self._before = before
        self._listens = bool(module.declaration.get("listens", False))
        self._period = self.device.period or 15.0
        # A measurement can take as long as the usual limit, or the period when that's longer
        self._measure_timeout = measure_timeout or max(MEASURE_TIMEOUT, self._period)
        self._retry_interval = retry_interval
        # Failed reads in a row, how many times in a row it was set up again for them, whether it's
        # waiting longer than a period for the next try, and what's set when a measurement works
        self._failed_reads = self._starts_over = 0
        self._paused, self._worked = False, asyncio.Event()
        # A measurement that was asked for and is running now
        self._asked: asyncio.Task[dict[int, float]] | None = None

    def _tasks(self) -> set[asyncio.Task[Any]]:
        # And a measurement that was asked for and is in the middle of a call
        return super()._tasks() | ({self._asked} if self._asked is not None else set())

    async def _command(self, name: str, values: Mapping[str, Any]) -> Any:
        if self._listens and not self._calls.is_async(name):
            # Its thread is in listen() for as long as it's active
            raise ModuleError(
                f"{self.device.name} listens all the time, so this command can't be run while it's active"
            )
        return await super()._command(name, values)

    def start(self) -> None:
        """Start measuring (or listening) in the background. Returns at once."""
        if self._task is None and not self._stopped:
            run = self._listen() if self._listens else self._measure_every_period()
            self._task = asyncio.create_task(run, name=f"device-{self.device.id}")

    async def measure_now(self) -> dict[int, float]:
        """Measure once, now, and store the values. Raises what the module raises."""
        if self._listens:
            raise ModuleError(f"{self.device.name} records values as they arrive and can't be asked to measure")
        async with self._lock:
            # Checked with the lock held: the device may have been stopped while this waited for it
            if self._stopped:
                raise ModuleError(f"{self.device.name} was stopped")
            # A task of its own, so stop() can end it like the device's own task
            asked = self._asked = asyncio.create_task(self._measure())
            try:
                return await asked
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if self._stopped and not (me is not None and me.cancelling()):
                    raise ModuleError(f"{self.device.name} was stopped") from None
                raise
            except Exception as error:
                self._failed(error)
                raise
            finally:
                self._asked = None

    async def _measure_every_period(self) -> None:
        loop = asyncio.get_running_loop()
        offset = self.device.start_offset
        due = loop.time() + (offset if offset is not None else spread(self.device.id, self._period))
        while not self._stopped:
            if self._paused:
                # Waiting longer after failures: a measurement that's asked for meanwhile and works
                # ends the pause, and the next one is a period after it
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(max(0.0, due - loop.time())):
                        await self._worked.wait()
                self._paused = False
                if self._worked.is_set():
                    due = loop.time() + self._period
            await asyncio.sleep(max(0.0, due - loop.time()))
            if (rest := self._calls.rest()) > 0:
                due += self._period * math.ceil(rest / self._period)
                continue
            async with self._lock:
                if self._stopped:
                    return
                try:
                    await self._measure()
                except Exception as error:
                    self._failed(error)
                    self._failed_reads += 1
                    # Not while a call of the module still hasn't returned: it's in the middle of something
                    if self._failed_reads >= SET_UP_AGAIN_AFTER and not self.stuck:
                        due += await self._start_over(error) - self._period
            # On the clock, not after the measurement: a slow sensor doesn't shift the times.
            # Periods missed while a call ran long are skipped, not caught up.
            due += self._period
            if due < loop.time():
                due += self._period * ((loop.time() - due) // self._period + 1)

    async def _start_over(self, error: Exception) -> float:
        """After several failed reads in a row: let go of the sensor, to be set up from the beginning at
        the next one. A sensor that lost its power came back with its power-on settings, and a period
        later is no help with that. Returns the seconds until then: longer each time in a row."""
        self._failed_reads = 0
        wait = min(self._period * 2.0 ** min(self._starts_over, 20), max(self._period, SET_UP_AGAIN_MOST))
        self._starts_over += 1
        await self._tear_down()
        await self._calls.start_over()
        self._worked.clear()
        self._paused = wait > self._period
        said = f"failed {SET_UP_AGAIN_AFTER} times in a row: it's set up again, next try in {in_words(wait)}"
        self._context.log.warning("%s", said[0].upper() + said[1:])
        self._set(ERROR, f"{reason(error)} ({said})")
        return wait

    async def _measure(self) -> dict[int, float]:
        async with self._before():
            values = await self._measured()
        return self._take(values)

    async def _measured(self) -> Mapping[int, Any]:
        """What the module measures now."""
        await self._set_up()
        if self._stopped:
            # Stopped while setup() ran: nothing more of the module is called
            raise ModuleError(f"{self.device.name} was stopped")
        values = await self._calls.call("measure", self._measure_timeout)
        if not isinstance(values, Mapping):
            raise ModuleError(f"measure() returns values by channel, such as {{0: 21.5}}, not {type(values).__name__}")
        return values

    def _take(self, values: Mapping[int, Any]) -> dict[int, float]:
        """Record it. Returns the numbers among it."""
        refused = self._context.take(values)
        self.status.last_measured_at = datetime.now(UTC)
        numbers = {channel: _number(value) for channel, value in values.items() if channel not in refused}
        self.status.last_values = {channel: number for channel, number in numbers.items() if number is not None}
        if refused:
            # A failed read, though what else came with it is stored
            raise ModuleError("; ".join(refused.values()))
        self._failed_reads = self._starts_over = 0
        self._worked.set()
        self._running()
        return self.status.last_values

    async def _listen(self) -> None:
        while not self._stopped:
            try:
                await self._set_up()
                if self._stopped:
                    return
                self._set(RUNNING)
                await self._calls.call("listen", None)
                if self._stopped or self._context.stopping:
                    return
                raise ModuleError("listen() returned, though the device wasn't asked to stop")
            except Exception as error:
                self._failed(error)
                # From the beginning next time: what setup() opened may be what failed
                await self._tear_down()
            await asyncio.sleep(max(self._retry_interval, self._calls.rest()))


def _number(value: Any) -> float | None:
    """A value as it's shown and sent, or None for one that isn't a number: what isn't stored isn't shown."""
    try:
        number = float(value)
    except (TypeError, ValueError, ArithmeticError):
        return None
    return number if math.isfinite(number) else None


def spread(device_id: str, period: float) -> float:
    """Seconds a device waits before its first read, when it isn't told how long: devices with one
    period started together would otherwise all read in the same instant, every time. Always the
    same for a device, so its reads keep their place after a restart."""
    return min(period * SPREAD_SHARE, SPREAD_MOST) * (zlib.crc32(device_id.encode()) / 2**32)


def in_words(seconds: float) -> str:
    """A time as a line says it: 45 s, 3 min 20 s, 2 h 5 min."""
    whole = max(1, math.ceil(seconds))
    if whole < 60:
        return f"{whole} s"
    if whole < 3600:
        minutes, rest = divmod(whole, 60)
        return f"{minutes} min {rest} s" if rest else f"{minutes} min"
    hours, rest = divmod(whole, 3600)
    return f"{hours} h {rest // 60} min" if rest >= 60 else f"{hours} h"


def reason(error: BaseException) -> str:
    """An error as the device page shows it: the module's own words, or the error's name with them."""
    if isinstance(error, ModuleLoadError):
        return "; ".join(str(problem) for problem in error.problems)
    # A ModuleFault has the name of the error in the module's process with it
    return str(error) if isinstance(error, ModuleError | ModuleFault) else f"{type(error).__name__}: {error}"
