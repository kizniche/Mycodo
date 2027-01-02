"""The daemon: runs the devices that are active and stores what they measure.

It starts each active Input, restarts one when its settings change (the web server says so
through the control API, and the daemon also looks for itself now and then), and tells whoever
listens what's happening: new values, and devices starting, failing and stopping.
"""

import asyncio
import contextlib
import dataclasses
import functools
import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar
from weakref import WeakValueDictionary

from pydantic import BaseModel

from mycodo import __version__
from mycodo.boards import BoardError, choose
from mycodo.config import Config
from mycodo.daemon.actions import ActionRunner, Lists
from mycodo.daemon.apart import Apart
from mycodo.daemon.calling import in_a_thread
from mycodo.daemon.clock import Clock
from mycodo.daemon.context import (
    STANDS_DOWN_KEY,
    DeviceContext,
    DeviceOutputs,
    NoOutputs,
    OtherDevices,
    SavedState,
    log_of,
)
from mycodo.daemon.devicelog import DEVICE_LOGGER, DeviceLog, Line
from mycodo.daemon.files import NotDone, UserFiles
from mycodo.daemon.functions import CARRY_ON_FOR, ActionOutputs, FunctionOutputs, FunctionRunner
from mycodo.daemon.libraries import TYPED, Libraries, NoLibraries
from mycodo.daemon.linked import LinkedRunner, Others
from mycodo.daemon.methods import CLOCK_JUMP, Methods, Picked, RunAsKept, Seen
from mycodo.daemon.notifying import Notifier
from mycodo.daemon.outputs import (
    ENDS_KEY,
    HOLD_KEY,
    OFF,
    ON,
    STARTUP,
    UNKNOWN,
    ChannelState,
    NotKnown,
    OutputRunner,
    Refused,
    Resume,
    check_duration,
    is_held_off,
)
from mycodo.daemon.pre_output import PreOutput
from mycodo.daemon.runner import (
    ERROR,
    RUNNING,
    STARTING,
    STOP_TIMEOUT,
    STOPPED,
    InputRunner,
    Runner,
    Status,
    in_words,
    reason,
)
from mycodo.daemon.sharing import Sharing
from mycodo.daemon.trying import TURN_TIMEOUT, Forgetful, Heard, Trial, Tried, found_of, same_hardware, taken, try_out
from mycodo.db import Database, DeviceKind, current_revision, head_revision, upgrade
from mycodo.hardware.gpio import Pins
from mycodo.hardware.i2c import Answers, Buses, ask
from mycodo.hardware.levels import levels
from mycodo.isolation.service import SOCKET, Modules, ServiceError
from mycodo.measurements import InfluxDBStore, MeasurementStore, MeasurementWriter, Point
from mycodo.module import ModuleError
from mycodo.module.program import PROGRAM, RUN_MODULE, WAIT_FOR_CLOCK
from mycodo.registry import InvalidOptions, LoadedModule, Registry, UnknownModule
from mycodo.registry import options as option_tools
from mycodo.services import DeviceInfo, DeviceService, MeasurementInfo, MethodService, NotFound
from mycodo.services.devices import (
    METHOD_KEY,
    RUN_KEY,
    STATE_MEASUREMENTS,
    CantCheck,
    action_lists,
    channel_label,
    check_failed,
    lists_undone,
)
from mycodo.services.devices import ServiceError as NotChanged
from mycodo.services.linked import Link, links, switches_others
from mycodo.services.notifications import NotificationService
from mycodo.units import UnitError
from mycodo.units.database import load_units

logger = logging.getLogger(__name__)

# Events a listener that doesn't keep up can fall behind before the oldest are dropped
EVENT_BACKLOG = 1000
# Seconds between the daemon's own looks at the database for changes it wasn't told about
CHECK_INTERVAL = 60.0
_LAG_INTERVAL = 1.0
# Seconds between looks at whether the clock is right, until it is, and between the notes of a right time
CLOCK_INTERVAL, CLOCK_SAVED_EVERY = 5.0, 600.0
# Devices are started in this order: what a Function uses is there when it runs
_ORDER = (DeviceKind.OUTPUT, DeviceKind.INPUT, DeviceKind.FUNCTION)
# How a device that isn't active is doing, for a Function that looks at it
INACTIVE = "inactive"
# Why a Function keeps a channel off before its first run
NOT_LOOKED_YET = "It hasn't looked yet whether it can be on"
# How often modules can activate a device or run its commands in some seconds: more is refused, until
# it's fewer. Two devices that run each other's commands would do nothing else.
ASKS_MOST, ASKS_SECONDS = 30, 60.0
ASKS_TEXT = (
    f"Modules activated it or ran its commands {ASKS_MOST} times in a minute: more of that is refused until it's fewer"
)
# Seconds between the daemon's notes that it's running: how exactly it's known, after it ended
# without stopping, when its outputs were last under its control
RUNNING_FILE_INTERVAL = 30.0
# Beside that file: the messages still to be sent, and the problems that were told of
NOTIFICATIONS_FILE = "notifications.json"
# Beside it too: the deactivated Outputs that couldn't be set to what they stop as, each with its pins
UNSET_FILE = "unset-outputs"
# Seconds one Output gets to be set to what it stops as, after a daemon that ended without stopping
STOP_OUTPUT_TIMEOUT = 30.0
# Seconds an Output waits then for its module's file to be read, when that's new or has changed
READING_TIMEOUT = 30.0
# Seconds a module gets to look for what's there to choose from
FIND_TIMEOUT = 15.0

Event = dict[str, Any]
# Seconds a run that picks another program waits at most until what goes by it has that too
READERS_WAIT = 2.0
T = TypeVar("T")


class DaemonError(Exception):
    """The daemon can't start, with the reason."""


@dataclass(frozen=True)
class _Partner:
    """A channel that another is never on together with."""

    channel_id: str
    label: str
    device_id: str
    device_name: str
    wait: float


class Daemon:
    def __init__(
        self,
        database: Database,
        registry: Registry,
        store: MeasurementStore,
        pending_file: Path | None = None,
        write_interval: float = 5.0,
        check_interval: float = CHECK_INTERVAL,
        stop_timeout: float = STOP_TIMEOUT,
        pins: Pins | None = None,
        running_file: Path | None = None,
        clock: Clock | None = None,
        modules_socket: Path | None = None,
        user_files: Path | None = None,
        kept_modules: Path | None = None,
    ) -> None:
        """
        :param user_files: the folder of the users' own module files. They're read when the daemon starts
        :param kept_modules: the file that what was read of them is kept in, for the next start and for the web server
        :param modules_socket: the socket of the service that has a process for each module that isn't
            Mycodo's own. None: there's none, and those modules aren't run
        :param clock: whether the system's clock is right. None: the system is asked
        :param write_interval: seconds between writes to the store
        :param check_interval: seconds between looks at the database for changes the daemon wasn't told about
        :param stop_timeout: seconds a device being stopped is waited for
        :param pins: the system's pins, when not the ones of the board it's recognized as
        :param running_file: a file that's there while the daemon runs: one found at the start says
            the daemon ended without stopping, so what its outputs were set to isn't known from then.
            The Outputs that are still to be set are noted beside it
        """
        self.database = database
        self.registry = registry
        self.store = store
        self._modules = (
            Modules(modules_socket, self._device_ids, self._environments) if modules_socket is not None else None
        )
        # Which libraries each of the users' modules runs with
        self.libraries = (
            Libraries(database, self._modules) if self._modules is not None else None
        )  # The users' module files: read in processes of their own, which their check of options is done in too
        self.files = UserFiles(registry, self._modules, user_files, kept_modules, self.libraries)
        self._reading: asyncio.Task[None] | None = None
        self.devices = DeviceService(database, registry, checks=_Checks(self))
        self.writer = MeasurementWriter(store, pending_file, interval=write_interval)
        # The system's buses: one lock each, shared by the devices on it
        self.buses = Buses()
        # And its pins: one device has a pin at a time
        self.pins = pins if pins is not None else Pins(choose(None))
        self.started_at: datetime | None = None
        # How late the loop last ran a timer, in seconds: near zero when the daemon keeps up
        self.loop_delay = 0.0
        self._check_interval = check_interval
        self._stop_timeout = stop_timeout
        self._runners: dict[str, Runner] = {}
        # Devices that are active but couldn't be started, with the reason
        self._not_running: dict[str, Status] = {}
        # Devices that are being stopped, and those that were while a call of their module hadn't returned
        self._leaving: dict[str, Runner] = {}
        self._stuck: dict[str, Runner] = {}
        # The Input that's tried now, before it's added
        self._trial: Trial | None = None
        self._one_try = asyncio.Lock()
        # Those that were tried, and are among the stuck now
        self._tried_stuck: set[str] = set()
        # What a module's find() is looking for now, by the module
        self._finding: dict[tuple[str, str], asyncio.Future[Any]] = {}
        self._running_file = running_file
        # The Outputs that were deactivated, and couldn't be set to what they stop as then, each with the
        # pins it had. Kept in a file until they are: what one switches may be on, whether or not the
        # daemon stops as it should.
        self._unset_outputs: dict[str, frozenset[str]] = {}
        self._unset_file = running_file.with_name(UNSET_FILE) if running_file is not None else None
        # For both files: they're written in threads, which go on when what waits for them is ended
        self._files_lock = threading.Lock()
        self._measurements: dict[str, tuple[str, ...]] = {}
        # Whether each measurement the daemon has seen is stored only when it changes, and those of
        # the running devices, whose last value is what they are now. Read from modules' threads:
        # the set is replaced, never changed in place.
        self._on_change: dict[str, bool] = {}
        # How each active device was doing when it was told of last, and what devices, channels and measurements
        # are called. Read from modules' threads.
        self._doing: dict[str, str] = {}
        self._called: dict[str, str] = {}
        # The Functions that were paused when they were started last: they keep nothing off
        self._paused: set[str] = set()
        # Set to look at the database for changes now, and not only when it's time again
        self._look_now = asyncio.Event()
        # The unit each measurement's values are stored in, read from modules' threads too
        self._stored_in: dict[str, str] = {}
        # What each measurement's values are of: one from before that was changed says nothing any more
        self._reads_as: dict[str, tuple[Any, ...]] = {}
        # And the one it's shown in
        self._shown_in: dict[str, str] = {}
        self._held: dict[str, tuple[str, ...]] = {}
        self._holding: frozenset[str] = frozenset()
        # When each device the daemon knows was last changed, to notice a change it wasn't told about
        self._changed_at: dict[str, datetime] = {}
        # None on a listener's queue ends its stream
        self._listeners: set[asyncio.Queue[Event | None]] = set()
        self._tasks: list[asyncio.Task[None]] = []
        # One change of a device at a time. A lock for each: one that takes long to stop doesn't keep
        # another from being started. Gone when nobody has it or waits for it.
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        # Actions: the Function or Input each belongs to, the lists of each of those that runs, and what
        # each one's Actions were when they were last taken up. One taking up at a time for a parent.
        self._parent_of: dict[str, str] = {}
        self._lists: dict[str, Lists] = {}
        self._actions_as: dict[str, tuple[Any, ...]] = {}
        self._action_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        # When modules activated or commanded each device lately, and devices they asked to be taken up
        # without waiting for it: their own, or their parent
        self._asked_by_modules: dict[str, deque[float]] = {}
        self._asked_often: set[str] = set()
        self._asks_looked_at: dict[str, asyncio.TimerHandle] = {}
        self._taking_up: set[asyncio.Task[Any]] = set()
        # The one thread that reads and writes the settings database while devices run: it can wait
        # for another process's write, and the loop has timers to keep
        self._database_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="database")
        # What each channel is never on together with, whether or not its Output is active
        self._partners: dict[str, list[_Partner]] = {}
        # Outputs that were stopped while the daemon runs: their channels are at what they were left at
        self._left: dict[str, OutputRunner] = {}
        # What each Output's channels should be at, from all that want something of them
        self.clock = clock if clock is not None else Clock()
        # The methods that devices follow, and what time it is for them
        self.methods = Methods(database, MethodService(database, registry))
        self.methods.on_run = self._run_changed
        # The methods as they were at the last check for changes that the daemon wasn't told of
        self._methods_stamp = ""
        self.sharing = Sharing(self._running_channel, self._publish_channel, lambda: self.clock.right)
        # Of each channel that's an Input's Pre Output: whose turn it is
        self._pre_output_turns: dict[str, asyncio.Lock] = {}
        # Tells users what's wrong, and sends what Actions want sent
        self.notifier = Notifier(
            NotificationService(database),
            self._in_database,
            self.status_of,
            lambda: self.clock.right,
            running_file.with_name(NOTIFICATIONS_FILE) if running_file is not None else None,
        )
        self.notifier.reloading = lambda device_id: device_id in self._reloading
        self._others = Others(
            self._switch_linked,
            self._state_of_channel,
            self._name_of_channel,
            lambda: self._stopped,
            self._wanted_of,
            self._is_starting,
            self.sharing.look_again,
            self._note_end,
        )
        # The Outputs that switch others and aren't started yet: their channel, what it switches, and whether
        # it's held off
        self._linked_yet: dict[str, tuple[str, list[Link], bool]] = {}
        # The devices whose settings are being taken up: one that runs is stopped and started again
        self._reloading: set[str] = set()
        # Why options that an older version of a module saved couldn't be converted
        self._not_converted: dict[str, str] = {}
        self._stopped = False
        self._streams_ended = False
        # Each device's newest log lines, for its page
        self.device_log = DeviceLog(self._publish_line)
        self._loop: asyncio.AbstractEventLoop | None = None

    @classmethod
    def from_config(cls, config: Config) -> "Daemon":
        """The daemon of an installation: its database, its modules and its InfluxDB."""
        if not config.data_dir.is_dir():
            raise DaemonError(f"The data folder {config.data_dir} doesn't exist")
        database = Database(config.database)
        if current_revision(database) is None:
            upgrade(database)
        with database.read() as session:
            units = load_units(session)
        registry = Registry.with_builtin(units)
        for where, problems in registry.problems.items():
            logger.warning("A module can't be used: %s: %s", where, "; ".join(str(problem) for problem in problems))
        store = InfluxDBStore(config.influxdb_url, config.influxdb_token, config.influxdb_org, config.influxdb_bucket)
        try:
            board = choose(config.board)
        except BoardError as error:
            raise DaemonError(f"[hardware] board in the settings: {error}") from None
        return cls(
            database,
            registry,
            store,
            pending_file=config.pending_measurements,
            pins=Pins(board),
            running_file=config.data_dir / "running",
            clock=Clock(config.data_dir / "clock"),
            modules_socket=Path(SOCKET),
            user_files=config.custom_modules,
            kept_modules=config.kept_modules,
        )

    def pin_states(self) -> dict[str, Any]:
        """The board and its pins, each with who has it now and whether PWM is set up for it: for the
        pages to offer. Reads the kernel's list of lines, so it's for a thread."""
        board = self.pins.board
        return {
            "board": {"id": board.id, "name": board.name, "tested": board.tested, "power": dict(board.power)},
            "pins": [asdict(state) for state in self.pins.states()],
        }

    def pin_levels(self) -> dict[str, dict[str, Any]]:
        """What each pin is set to do now and whether it's high, by its name. Empty where nothing says so.
        Runs a program of the system's, so it's for a thread."""
        return {name: asdict(level) for name, level in levels(self.pins.board).items()}

    async def stop_outputs(self) -> bool:
        """Set every active Output to what it stops as, when a daemon ended without doing it.

        A pin stays as it was last set when the process that drove it ends: a relay that was on
        is still on. systemd runs this after the daemon has ended, however it ended, so nothing
        stays on that the daemon would have switched off. When the daemon stopped as it should,
        only the deactivated Outputs it couldn't set then are tried again. Nothing is started.
        Returns whether every Output was set.
        """
        ended_badly = self._running_file is not None and self._running_file.exists()
        self._unset_outputs = self._noted_unset()
        if not ended_badly and not self._unset_outputs:
            return True
        self._loop = asyncio.get_running_loop()
        await asyncio.to_thread(self.files.take_known)
        if self.files.unread:
            # Only the Outputs whose module that is wait for it
            self._reading = asyncio.create_task(self.files.read_the_rest(in_order=False), name="users-files")
        if ended_badly:
            logger.warning("The daemon ended without stopping its outputs: setting each to what it stops as")
        devices = self.devices.all(secrets=True)
        outputs = [device for device in devices if device.kind == DeviceKind.OUTPUT]
        # A pin can be another device's by now
        taken = {pin: device.name for device in devices if device.enabled for pin in self._pins_of(device)}
        self._give_up_what_changed(outputs, taken)
        left = [device for device in outputs if not device.enabled and device.id in self._unset_outputs]
        for device in outputs:
            # What a user keeps off isn't switched on by this either
            self.sharing.know(device)
            if device.enabled:
                self.sharing.restore(device.id, SavedState(self.database, device.id))
        self._linked_yet, _ = self._linked_of(device for device in outputs if device.enabled)
        if ended_badly:
            # Nobody knows whether these would keep them off now. They look after nothing any more, so it's off
            functions = [one for one in devices if one.kind == DeviceKind.FUNCTION and one.enabled and one.keeps_off]
            self._paused = self._standing_down(functions)
            for device in functions:
                self._keep_off_first(device)
        earlier = {device.id: asyncio.create_task(self._only_stop_left(device, taken)) for device in left}

        def may_be(device: DeviceInfo) -> list[DeviceInfo]:
            """The ones left that could switch the same as an active Output: a topic or an address isn't one's own."""
            return [one for one in left if one.module == device.module and not self._pins_of(one)]

        async def set_active(device: DeviceInfo) -> bool:
            # Active Outputs have the last word
            await asyncio.gather(*(earlier[one.id] for one in may_be(device)))
            return await self._only_stop(device)

        active = [device for device in outputs if device.enabled and (ended_badly or may_be(device))]
        results = await asyncio.gather(*(set_active(device) for device in active))
        done = {device_id for device_id, task in earlier.items() if await task}
        done |= {device.id for device, worked in zip(active, results, strict=True) if worked}
        self._forget_unset(done)
        every = all(results) and done >= set(earlier)
        if self._reading is not None:
            self._reading.cancel()
            await asyncio.gather(self._reading, return_exceptions=True)
        if self._modules is not None:
            self._modules.close()
        for step in (self.writer.stop, self.store.close):
            try:
                await step()
            except Exception:
                logger.exception("Couldn't finish %s", step.__qualname__)
        self.database.close()
        if all(results) and self._running_file is not None:
            # What every active output is at is known again
            with contextlib.suppress(OSError):
                self._running_file.unlink(missing_ok=True)
        return every

    async def _only_stop_left(self, device: DeviceInfo, taken: Mapping[str, str]) -> bool:
        """The same for an Output that was deactivated. Not for one whose pins others have by now.

        :param taken: the pins of the active Outputs, each with whose it is
        """
        pins = self._pins_of(device)
        others = [f"{pin} is used by {taken[pin]}" for pin in sorted(pins & set(taken))]
        if not others:
            return await self._only_stop(device)
        if pins <= set(taken):
            logger.info("%s isn't set to what it stops as: %s", device.name, ", ".join(others))
            return True
        logger.error("%s couldn't be set to what it stops as: %s", device.name, ", ".join(others))
        return False

    def _pins_of(self, device: DeviceInfo) -> set[str]:
        """The pins a device's options name, by the board's names for them."""
        module = self.registry.find(device.kind, device.module)
        if module is None:
            return set()

        def chosen(options: Iterable[Mapping[str, Any]], values: Mapping[str, Any]) -> Iterator[str]:
            for option in options:
                value = values.get(option["id"])
                if option["type"] == "gpio_pin" and value:
                    pin = self.pins.board.pin(str(value))
                    yield pin.name if pin is not None else str(value).strip().upper()
                elif option["type"] == "group_list":
                    for item in value or []:
                        yield from chosen(option["options"], item)

        found = set(chosen(module.options, device.options))
        for channel in device.channels:
            found.update(chosen(module.declaration.get("channel_options", []), channel.options))
        return found

    async def _only_stop(self, device: DeviceInfo) -> bool:
        """One Output to what it stops as, for stop_outputs()."""
        module = self.registry.find(device.kind, device.module)
        if switches_others(module):
            # Each of the Outputs it switches has its own
            return True
        if module is None and self._reading is not None:
            # For its own file, not for all of them: another's can hang
            loop = asyncio.get_running_loop()
            until = loop.time() + READING_TIMEOUT
            while module is None and not self._reading.done() and (left := until - loop.time()) > 0:
                await self.files.taken(left)
                module = self.registry.find(device.kind, device.module)
            if module is not None:
                device = self.devices.get(device.id, secrets=True)
        try:
            if module is None or not device.options_valid or self._is_older(device):
                raise DaemonError("its module isn't installed, or its options don't fit it")
            if module.isolated and self._modules is None:
                raise DaemonError("modules that aren't Mycodo's own can't be run on this system")
            context = DeviceContext(
                device,
                module,
                self.database,
                self.writer,
                self.store,
                self.registry.units,
                asyncio.get_running_loop(),
                buses=self.buses,
                pins=self.pins,
            )
            runner = OutputRunner(
                module,
                context,
                stays_off=self._stays_off,
                stop_timeout=self._stop_timeout,
                calls=self._apart(module, context),
            )
            async with asyncio.timeout(STOP_OUTPUT_TIMEOUT):
                if not await runner.only_stop():
                    raise DaemonError("its module didn't return, or a channel couldn't be set")
        except Exception as error:
            logger.error("%s couldn't be set to what it stops as: %s", device.name, reason(error))
            return False
        return True

    async def start(self) -> None:
        """Start every active device. Raises DaemonError when the database isn't this version's."""
        current, needed = await self._in_database(current_revision, self.database), head_revision()
        if current != needed:
            raise DaemonError(
                f"The settings database is at revision {current} and this version of Mycodo needs {needed}. "
                "Upgrade it, as the mycodo user: mycodo-daemon --upgrade-database"
            )
        self._loop = asyncio.get_running_loop()
        # Before the file says that this one runs
        last_alive = await asyncio.to_thread(self._last_seen_running)
        await asyncio.to_thread(self.files.take_known)
        if self.libraries is not None:
            self.libraries.begin()
        self._look_after_libraries(self.registry.all())
        self._say_converted(await self._in_database(self.devices.upgrade_options))
        await self._add_what_is_new()
        self.started_at = datetime.now(UTC)
        logging.getLogger(DEVICE_LOGGER).addHandler(self.device_log)
        self.writer.start()
        self._tasks = [asyncio.create_task(self._watch_the_loop(), name="loop-delay")]
        listed = await self._in_database(lambda: self.devices.all(secrets=True))
        await self._mark_outputs_not_known(listed)
        self._unset_outputs = await asyncio.to_thread(self._noted_unset)
        taken = {pin: device.name for device in listed if device.enabled for pin in self._pins_of(device)}
        await asyncio.to_thread(self._give_up_what_changed, listed, taken)
        await self._read_partners()
        self._tasks.append(asyncio.create_task(self._say_its_running(), name="running-file"))
        await asyncio.to_thread(self.clock.look)
        # As it is when the first device starts: nothing has gone by it before
        self.methods.seen = Seen(time.time() - time.monotonic(), right=self.clock.right)
        self._tasks.append(asyncio.create_task(self._watch_the_clock(), name="clock"))
        await self.notifier.start(last_alive)
        for device in listed:
            self._know(device)
            if device.parent_id is not None:
                self._parent_of[device.id] = device.parent_id
        # An Action is run by its Function or Input, not on its own
        active = [device for device in listed if device.enabled and device.kind != DeviceKind.ACTION]
        self._linked_yet, saved = await self._in_database(self._linked_of, active)
        for device_id, state in saved.items():
            # Before the first Output starts, which can be one of theirs
            self.sharing.restore(device_id, state)
        # Nor is one on for a moment that a Function keeps off, or a device not active that's only about to start
        self._doing = {device.id: STARTING for device in active}
        self._paused = await self._in_database(self._standing_down, active)
        for device in active:
            self._keep_off_first(device)
        for device in sorted(active, key=lambda one: _ORDER.index(DeviceKind(one.kind))):
            await self._start(device)
        self._linked_yet = {}
        for parent_id in list(self._lists):
            await self._take_up_actions(parent_id)
        self.notifier.devices_started()
        self._tasks.append(asyncio.create_task(self._read_users_files(listed), name="users-files"))
        # Once everything is started: it would take a device that isn't yet for one it wasn't told about
        self._tasks.append(asyncio.create_task(self._check_every_interval(), name="check-for-changes"))
        logger.info("Mycodo %s is running %s devices", __version__, len(self._runners))

    async def stop(self) -> None:
        """Stop every device, write what's waiting, and close the store.

        Waits for a change that's being taken up, and nothing is started after this. Every
        step is tried whatever the ones before it did, so one device that fails to stop doesn't
        cost the values that are waiting to be written.
        """
        self.end_streams()
        # Before a device stops: that's no news. What's still to be sent is kept once the Outputs are stopped.
        self.notifier.close()
        # No change is taken up from here on. One that is under way is finished first: an Output that's
        # between being stopped and started again is one of those that are stopped below.
        self._stopped = True
        # That can be a device whose options its module is converting: the Outputs aren't kept waiting for it
        self.files.close()
        if self.libraries is not None:
            # Whatever waits for libraries waits no longer: what was being installed is installed at the next
            # start. Nothing here waits for it to end: that's below, once the Outputs are stopped.
            self.libraries.stopping()
        for lock in (*self._locks.values(), *self._action_locks.values()):
            async with lock:
                pass
        for task in (*self._tasks, *self._taking_up):
            task.cancel()
        await asyncio.gather(*self._tasks, *self._taking_up, return_exceptions=True)
        self._tasks = []
        # No Action begins from here on, and what one is in the middle of is told to stop
        for lists in self._lists.values():
            lists.close("Mycodo is stopping")
        self._lists = {}
        for looked_at in self._asks_looked_at.values():
            looked_at.cancel()
        self._asks_looked_at = {}
        for runner in self._runners.values():
            if isinstance(runner, FunctionRunner):
                # Before any Output is set to what it stops as: what still runs of a Function switches nothing
                runner.close(ended=False)
        await self.sharing.stop()
        # Those that are held off count for as long as others stop
        self._linked_yet = self._all_linked()
        for runner in self._runners.values():
            if isinstance(runner, OutputRunner):
                runner.stops = True
        runners, self._runners = self._runners, {}
        held, self._held, self._holding = self._held, {}, frozenset()
        results = await asyncio.gather(*(runner.stop() for runner in runners.values()), return_exceptions=True)
        for runner in runners.values():
            try:
                # Where each program is, and until when it ran
                runner.close_methods()
            except Exception:
                logger.exception("Where the programs of %s are wasn't saved", runner.device.name)
        for device_id, runner in runners.items():
            self._not_known_from_now(runner, held.get(device_id, ()))
        await self._trial_over()
        owed = list(self._stuck.values())
        self._stuck = {}
        for runner, result in zip(runners.values(), results, strict=True):
            if isinstance(result, BaseException):
                logger.error("%s didn't stop cleanly: %s", runner.device.name, result)
            if result is not True:
                owed.append(runner)
        # Devices whose module was in the middle of a call when they were stopped, or whose
        # stop failed: once more, so the module releases its hardware and its thread ends
        results = await asyncio.gather(*(runner.finish() for runner in owed), return_exceptions=True)
        for runner, result in zip(owed, results, strict=True):
            if isinstance(result, BaseException):
                logger.error("%s didn't stop cleanly: %s", runner.device.name, result)
        if self.libraries is not None:
            try:
                await self.libraries.close()
            except Exception:
                logger.exception("What was being installed didn't end cleanly")
        if self._modules is not None:
            self._modules.close()
        logging.getLogger(DEVICE_LOGGER).removeHandler(self.device_log)
        outputs = {device_id: runner for device_id, runner in runners.items() if isinstance(runner, OutputRunner)}
        # Also those that were to be started again, and couldn't be
        unset = any(runner.unset for runner in outputs.values()) or any(one.owes for one in self._left.values())
        late = {runner.device.id for runner in owed}
        self._forget_unset({one for one, runner in outputs.items() if not runner.unset and one not in late})
        if self._running_file is not None:
            with contextlib.suppress(OSError), self._files_lock:
                if owed or unset:
                    # It can be that the daemon didn't run long enough to say so
                    self._running_file.touch()
                else:
                    # Every output was set to what it stops as: what they're at is known
                    self._running_file.unlink(missing_ok=True)
        for step in (self.notifier.stop, self.writer.stop, self.store.close):
            try:
                await step()
            except Exception:
                logger.exception("The daemon couldn't finish %s", step.__qualname__)
        await asyncio.to_thread(self.clock.save)
        # What's still to be saved of the devices' states is, before the database is closed
        await asyncio.to_thread(self._database_thread.shutdown)
        self.database.close()

    async def _in_database(self, call: Callable[..., T], *given: Any) -> T:
        """Run something that reads or writes the settings database in the thread that's for it."""
        return await asyncio.get_running_loop().run_in_executor(self._database_thread, call, *given)

    def end_streams(self) -> None:
        """End every event stream, now and for anyone who asks later: the first step of stopping.

        A stream that stays open would keep the server waiting for it, and the daemon from stopping.
        """
        self._streams_ended = True
        for queue in self._listeners:
            _put(queue, None)

    async def reload(self, device_id: str) -> Status | None:
        """Take up a device's settings as they are now: called after it's added, changed or deleted.

        Stops it if it's running and starts it again if it's active. Returns its status, or None
        when it isn't active or doesn't exist any more. With a Function or an Input, its Actions are
        taken up: those that changed, were added, deleted or put in another order. An Action is taken up
        with the others of its parent, and started again itself.
        """
        if self._stopped:
            # Nothing is looked up either: the database's thread ends with the daemon
            return None
        parent_id = await self._action_of(device_id)
        if parent_id is not None:
            await self._take_up_actions(parent_id, again=(device_id,))
            return self.status_of(device_id)
        self._reloading.add(device_id)
        switched = self._switched_by(device_id)
        try:
            return await self._reload(device_id)
        finally:
            self._reloading.discard(device_id)
            self._tell_how_it_is(device_id)
            for channel_id in switched - self._switched_by(device_id):
                # It doesn't go off with that one any more
                self._note_end(channel_id)
            if device_id in self.methods.runs:
                await self._look_at_runs((device_id,))
                await self._take_up_readers(device_id)
            self._tell_linked(device_id)
            # Also when that failed: for a parent that's deactivated nothing else stops its Actions
            if self._may_have_actions(device_id):
                await self._take_up_actions(device_id)

    async def _take_up_readers(self, run_id: str, wait: float = 0.0) -> None:
        """What goes by a run got another program with it: those that are saved another way than they run are taken up.

        :param wait: how long to wait until they have it, in seconds at most
        """
        reading = [one for one in self._functions() if any(each.chosen.by == run_id for each in one.picked.values())]
        begun = []
        for runner in reading:
            with contextlib.suppress(NotFound):
                saved = await self._in_database(self.devices.get, runner.device.id)
                if saved.updated_at != self._changed_at.get(saved.id):
                    begun.append(self._reload_soon(saved.id))
        if begun and wait:
            await asyncio.wait(begun, timeout=wait)

    async def method_changed(self, method_id: str) -> None:
        """A method was added, changed or deleted: what follows it, or one that holds it, all the way up, has it
        as it is now. A Function is run at once."""
        if not self._stopped:
            self.methods.changes += 1
            await self._take_up_methods()

    async def _take_up_methods(self) -> None:
        """Give each running device its methods as they are in the database. Nothing happens to one that has
        them so already."""
        await self._look_at_runs(self.methods.runs)
        wanted = {
            device_id: {option: one.chosen for option, one in picked.items()}
            for device_id, runner in self._runners.items()
            if (picked := runner.picked)
        }
        if not wanted:
            return
        found = await self._in_database(self.methods.pick, wanted)
        for device_id, picked in found.items():
            runner = self._runners.get(device_id)
            # Not one whose options were changed meanwhile: it was given its methods with them
            if runner is not None and wanted[device_id] == {
                option: one.chosen for option, one in runner.picked.items()
            }:
                runner.take_up_methods(picked)

    async def _with_methods(
        self, device: DeviceInfo, module: LoadedModule, read: Callable[[dict[str, Picked]], T]
    ) -> tuple[dict[str, Picked], T]:
        """The methods picked in a device's options, and something else that's read after them. Read again when
        a method was changed or the clock was set in the meantime: whoever was told of that didn't have this
        device yet."""
        wanted = {device.id: option_tools.methods_chosen(module.options, device.options)}
        while True:
            before = self.methods.changes
            picked = await self._in_database(self.methods.pick, wanted) if wanted[device.id] else {device.id: {}}
            by = {chosen.by for chosen in wanted[device.id].values() if chosen.by}
            await self._look_at_runs(by - set(self.methods.runs))
            found = await self._in_database(read, picked[device.id])
            if before == self.methods.changes:
                return picked[device.id], found

    def _state_of(self, device_id: str, picked: Mapping[str, Picked]) -> tuple[SavedState, dict[str, Picked]]:
        """What's saved of a device that's started, and the programs it had where another was picked meanwhile
        that goes on at the place of the one before."""
        state, before = SavedState(self.database, device_id, self._database_thread), {}
        for option, one in picked.items():
            kept = state.get(METHOD_KEY + option)
            if one.chosen.keeps_place and isinstance(kept, dict) and kept.get("method") != one.id:
                before[option] = dataclasses.replace(one.chosen, method=str(kept.get("method")))
        return state, self.methods.pick({"": before})[""] if before else {}

    # The runs of programs that Functions read by

    def _run_changed(self, run_id: str) -> None:
        """A run was changed: what reads by it is run at once. Called from any thread."""
        if self._loop is not None:
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._run_readers, run_id)

    def _run_readers(self, run_id: str) -> None:
        for runner in self._functions():
            if any(one.chosen.by == run_id for one in runner.picked.values()):
                runner.look_again()

    async def _look_at_runs(self, run_ids: Iterable[str]) -> None:
        """Take up runs that aren't running as they're saved: one is read by also then. A running one says
        itself how it is."""
        for run_id in [run_id for run_id in run_ids if run_id not in self._runners]:
            before = self.methods.runs.get(run_id)
            found = await self._in_database(self._saved_run, run_id)
            if run_id in self._runners or found == before:
                continue
            if found is None:
                self.methods.runs.pop(run_id, None)
            else:
                self.methods.runs[run_id] = found
            self._run_readers(run_id)

    def _saved_run(self, run_id: str) -> RunAsKept | None:
        try:
            device = self.devices.get(run_id)
        except NotFound:
            return None
        module = self.registry.find(device.kind, device.module)
        if module is None or module.id != RUN_MODULE:
            return None
        chosen = option_tools.methods_chosen(module.options, device.options).get(PROGRAM)
        waits = device.options.get(WAIT_FOR_CLOCK) is not False
        return self.methods.saved_run(run_id, device.name, chosen, waits)

    async def reload_actions(self, device_id: str) -> None:
        """Take up the Actions of a Function or an Input as they are now: called after one was added, deleted
        or put in another order. The device itself goes on as it is: a sensor isn't set up again because
        an Action of its Input is one place up."""
        if not self._stopped and self._may_have_actions(device_id):
            await self._take_up_actions(device_id)

    def _may_have_actions(self, device_id: str) -> bool:
        """Whether a device is one whose Actions there may be something to do about: it runs and can have
        some, or it had some. An Output never has."""
        return (
            isinstance(self._runners.get(device_id), FunctionRunner | InputRunner)
            or device_id in self._lists
            or device_id in self._actions_as
            or device_id in self._parent_of.values()
        )

    async def _action_of(self, device_id: str) -> str | None:
        """The parent of a device that's an Action, also one that was deleted. None for another device."""
        if device_id in self._parent_of:
            return self._parent_of[device_id]
        if device_id in self._runners or device_id in self._not_running or device_id in self._changed_at:
            return None
        try:
            device = await self._in_database(lambda: self.devices.get(device_id))
        except NotFound:
            return None
        if device.parent_id is not None:
            self._parent_of[device_id] = device.parent_id
        return device.parent_id

    async def _take_up_actions(self, parent_id: str, again: Iterable[str] = ()) -> None:
        """Bring the Actions of a Function or an Input to what they are now. Only here are they started and
        stopped: one that's gone, deactivated or changed is stopped, and so is one that asks for outputs
        through a runner of its Function that was replaced. The others go on. Then its lists have them in
        their order.

        :param again: Actions to start again whatever they are: their module's libraries changed
        """
        lock = self._action_locks.get(parent_id)
        if lock is None:
            lock = self._action_locks[parent_id] = asyncio.Lock()
        async with lock:
            if self._stopped:
                return

            def read() -> tuple[list[DeviceInfo], DeviceInfo | None]:
                listed = self.devices.all(parent_id=parent_id, secrets=True)
                try:
                    return listed, self.devices.get(parent_id)
                except NotFound:
                    return listed, None

            listed, parent_now = await self._in_database(read)
            # Looked at after the database was read: its parent may have been started again meanwhile
            parent = self._runners.get(parent_id)
            lists = self._lists.get(parent_id) if isinstance(parent, FunctionRunner | InputRunner) else None
            if lists is None and parent_id in self._lists:
                self._lists.pop(parent_id).close("Its Function or Input isn't running any more")
            wanted = {one.id: one for one in listed if one.enabled} if lists is not None else {}
            listed_off = {one.id for one in listed if not one.enabled}
            parent_off = parent_now is None or not parent_now.enabled
            known = {action_id for action_id, of in self._parent_of.items() if of == parent_id}
            for action_id in known:
                runner, now = self._runners.get(action_id), wanted.get(action_id)
                if (
                    now is not None
                    and isinstance(runner, ActionRunner)
                    and runner.owner is parent
                    and self._changed_at.get(action_id) == now.updated_at
                    and action_id not in again
                ):
                    continue
                await self._stop_action(action_id)
                if action_id in listed_off or parent_off:
                    # What it was in the middle of ends with it, or with its Function or Input
                    await self._in_database(self._forget_run, action_id)
            for action_id in known:
                # One that was stuck in a call when it was stopped: once the call has returned, its module
                # releases what it holds, whether or not it's started again
                stuck = self._stuck.get(action_id)
                if stuck is not None and action_id not in self._runners and await stuck.finish():
                    del self._stuck[action_id]
            for action_id in known - {one.id for one in listed}:
                del self._parent_of[action_id]
                self._measurements.pop(action_id, None)
                await self._forget_its_files(action_id)
            for one in listed:
                self._parent_of[one.id] = parent_id
            if listed:
                self._actions_as[parent_id] = _as_they_are(listed)
            else:
                self._actions_as.pop(parent_id, None)
            if lists is None or parent is None:
                return
            if wanted.keys() - self._runners.keys():
                await self._know_new_outputs()
            for one in wanted.values():
                if one.id not in self._runners and self._runners.get(parent_id) is parent:
                    await self._start_action(one, parent)
            if self._runners.get(parent_id) is not parent:
                # Its parent was stopped or started again while its Actions were: taking them up for the
                # runner that's there now, which waits for this one, sees to them
                return
            lists.take_up(parent_now or parent.device, listed)

    async def _stop_action(self, action_id: str) -> None:
        self._not_running.pop(action_id, None)
        self._changed_at.pop(action_id, None)
        runner = self._runners.pop(action_id, None)
        if runner is None:
            return
        runner.close_methods()
        self._let_go(action_id)
        try:
            stopped = await runner.stop()
        except BaseException:
            self._stuck[action_id] = runner
            raise
        if not stopped:
            self._stuck[action_id] = runner

    async def _start_action(self, device: DeviceInfo, parent: Runner) -> None:
        if device.id in self._stuck:
            # Starting it again would have two of them at it
            self._changed_at[device.id] = device.updated_at
            self._cant_run(device, "A call of its module from before it was restarted still hasn't returned")
            return
        if self._is_older(device):
            # Its module's file was changed while Mycodo runs
            await self._convert([device.id])
            try:
                device = await self._in_database(lambda: self.devices.get(device.id, secrets=True))
            except NotFound:
                return
        await self._start(device)
        runner = self._runners.get(device.id)
        if isinstance(runner, ActionRunner):
            runner.owner = parent

    def _action_runner(self, action_id: str) -> ActionRunner | None:
        runner = self._runners.get(action_id)
        return runner if isinstance(runner, ActionRunner) else None

    def _why_no_action(self, action_id: str) -> str:
        status = self._not_running.get(action_id)
        return status.message if status is not None else ""

    def _give_lists(self, runner: Runner, module: LoadedModule) -> None:
        """A Function or an Input is started: the lists of its Actions are its runner's, and the ones of the
        runner before it are over. Its Actions are started right after, and a run waits for that."""
        before = self._lists.pop(runner.device.id, None)
        if before is not None:
            before.close(f"{runner.device.name} was started again")
        ids = action_lists(runner.device.kind, module)
        if not ids:
            return
        remark = functools.partial(runner.remark, "actions")
        undoes = lists_undone(module)
        lists = Lists(runner.device, ids, runner.log, self._action_runner, self._why_no_action, remark, undoes)
        self._lists[runner.device.id] = lists
        if isinstance(runner, FunctionRunner):
            runner.lists = lists

    async def run_actions(self, device_id: str, which: str = "", by: str = "") -> bool:
        """Start a list of a Function's or an Input's Actions now, for a user. False when it was left out
        because it still runs. Raises LookupError when the device isn't running or has no Actions, and
        ModuleError for a list it doesn't have."""
        lists, runner = self._lists.get(device_id), self._runners.get(device_id)
        if lists is None or runner is None:
            raise LookupError("The device isn't running, or has no Actions")
        runner.log.info("Its Actions are run%s", f", by {by}" if by else "")
        return lists.run(which, {"message": "Run now"})

    async def run_action(self, action_id: str, by: str = "", wait: bool = True) -> str | None:
        """Run one Action now, for a user, and return what it says. Raises LookupError when its Function or
        Input isn't running or it isn't active itself, and what its run raises.

        :param wait: False: it's begun, and nothing is returned. What it did is a line of its parent's log
        """
        lists = self._lists.get(self._parent_of.get(action_id, ""))
        if lists is None:
            raise LookupError(
                "Its Function or Input isn't running" if action_id in self._parent_of else "No such Action"
            )
        return await lists.run_one(action_id, by, wait)

    def _run_for_input(self, device_id: str, points: list[Point]) -> None:
        """An Input stored values: its Actions are run with them."""
        lists, runner = self._lists.get(device_id), self._runners.get(device_id)
        if lists is None or not lists.any or lists.closed or not isinstance(runner, InputRunner):
            return
        units, by_id = self.registry.units, {one.id: one for one in runner.device.measurements}
        values: dict[int, float] = {}
        words: list[str] = []
        first: tuple[float, str] | None = None
        for point in points:
            measurement = by_id.get(point.measurement_id)
            if measurement is None or measurement.channel is None or (point.value < 0 and measurement.on_change):
                continue
            try:
                symbol = units.unit(measurement.storage_unit).symbol
                name = measurement.name or units.kind(measurement.kind).name
            except UnitError:
                symbol, name = "", measurement.name or measurement.kind
            values[measurement.channel] = point.value
            words.append(f"{name} {point.value:.6g}{' ' + symbol if symbol else ''}")
            first = first or (point.value, symbol)
        if first is not None:
            given = {"value": first[0], "unit": first[1], "message": ", ".join(words), "values": values}
            # The time it was measured, which can be a while ago
            lists.run("", given, points[0].time)

    # What modules ask of other devices

    def _asker(self, asker: DeviceInfo) -> str:
        parent = self._runners.get(asker.parent_id or "")
        of = f" of {parent.device.name}" if parent is not None else ""
        return f"the {asker.kind} {asker.name}{of}"

    def _count_ask(self, device_id: str) -> None:
        """Raises ModuleError when modules activated or commanded a device very often lately."""
        loop = asyncio.get_running_loop()
        times = self._asked_by_modules.setdefault(device_id, deque())
        while times and times[0] <= loop.time() - ASKS_SECONDS:
            times.popleft()
        if device_id not in self._asks_looked_at:
            # Its times are looked at again, and forgotten when they're over: one timer for a device
            self._asks_looked_at[device_id] = loop.call_later(ASKS_SECONDS, self._asked_less, device_id)
        if len(times) < ASKS_MOST:
            times.append(loop.time())
            return
        runner = self._runners.get(device_id)
        if runner is not None:
            if device_id not in self._asked_often:
                # Said once in its log, and on its page until it's a good deal fewer
                runner.log.warning("%s", ASKS_TEXT)
            runner.remark("asks", ASKS_TEXT)
        self._asked_often.add(device_id)
        raise ModuleError(ASKS_TEXT)

    def _asked_less(self, device_id: str) -> None:
        self._asks_looked_at.pop(device_id, None)
        if self._stopped:
            return
        loop = asyncio.get_running_loop()
        times = self._asked_by_modules.get(device_id, deque())
        while times and times[0] <= loop.time() - ASKS_SECONDS:
            times.popleft()
        runner = self._runners.get(device_id)
        if len(times) <= ASKS_MOST // 2 or runner is None:
            # Not when one more is let through: that would be said again with each
            self._asked_often.discard(device_id)
            if runner is not None:
                runner.remark("asks", "")
        if not times:
            # Also a device that was deleted since: nothing of it is kept
            del self._asked_by_modules[device_id]
            return
        rest = max(times[0] + ASKS_SECONDS - loop.time(), 0.05)
        self._asks_looked_at[device_id] = loop.call_later(rest, self._asked_less, device_id)

    async def _asked_to_activate(self, asker: DeviceInfo, device_id: str, active: bool) -> bool:
        """A module activates a device chosen in its options, or deactivates it. False when it was that
        already: nothing is done then, since taking it up would start a running device again."""
        if active and (device_id in self._runners or device_id in self._not_running):
            # Known without asking the database, however often a module asks
            return False
        try:
            if (await self._in_database(lambda: self.devices.get(device_id))).enabled == active:
                return False
            self._count_ask(device_id)
            changed = await self._in_database(lambda: self.devices.update(device_id, enabled=active))
        except InvalidOptions as error:
            raise ModuleError(f"It can't be activated: {error}") from None
        except NotChanged as error:
            raise ModuleError(str(error)) from None
        log_of(changed).info("%s by %s", "Activated" if active else "Deactivated", self._asker(asker))
        if device_id not in (asker.id, asker.parent_id):
            await self.reload(device_id)
            return True
        if device_id == asker.parent_id and not active and device_id in self._lists:
            self._lists[device_id].no_more(f"{changed.name} was deactivated by its own Action")
        # Not waited for: taking it up waits for the one that asks
        self._reload_soon(device_id)
        return True

    def _reload_soon(self, device_id: str) -> "asyncio.Task[Any]":
        taking_up = asyncio.create_task(self.reload(device_id), name=f"asked-{device_id}")
        self._taking_up.add(taking_up)
        taking_up.add_done_callback(self._taken_up)
        return taking_up

    def _taken_up(self, task: "asyncio.Task[Any]") -> None:
        self._taking_up.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("A device that a module changed wasn't taken up", exc_info=task.exception())

    async def _asked_to_command(
        self, asker: DeviceInfo, device_id: str, command: str, fields: Mapping[str, Any]
    ) -> str:
        """A module runs a command of a device chosen in its options."""
        if device_id == asker.id:
            # It would wait for itself until its time is over
            raise ModuleError("A device's own commands are its methods: self.devices is for other devices")
        self._count_ask(device_id)
        try:
            return await self.command(device_id, command, fields, by=self._asker(asker))
        except LookupError as error:
            raise ModuleError(str(error)) from None
        except InvalidOptions as error:
            raise ModuleError(f"The command's fields aren't right: {error}") from None
        except ModuleError:
            raise
        except Exception as error:
            # Whatever the other device's module raised: for the one that asks it's what the command said
            raise ModuleError(reason(error)) from None

    async def _save_its_options(self, device_id: str, values: dict[str, Any]) -> None:
        """A Function changes options of its own, which its module has when this returns. The lock a reload
        holds isn't waited for: that can be waiting for the command this is asked from."""
        runner = self._runners.get(device_id)
        if not isinstance(runner, FunctionRunner) or runner.closed:
            raise ModuleError("The Function was stopped: its options aren't changed any more")
        before = runner.device.options
        if all(before.get(name) == value for name, value in values.items()):
            return
        self._count_ask(device_id)
        given = runner.taken_up
        try:
            changed = await self._in_database(lambda: self.devices.change_options(device_id, values))
        except InvalidOptions as error:
            raise ModuleError(f"It can't be set: {error}") from None
        except NotChanged as error:
            raise ModuleError(str(error)) from None
        module = self.registry.get(changed.kind, changed.module)
        picked, _ = await self._with_methods(changed, module, lambda picked: None)
        latest = changed
        while given != runner.taken_up:
            # It was given a user's meanwhile, which can be from after this was saved
            given = runner.taken_up
            try:
                latest = await self._in_database(lambda: self.devices.get(device_id, secrets=True))
            except NotFound:
                return
            picked, _ = await self._with_methods(latest, module, lambda picked: None)
        if self._runners.get(device_id) is not runner or runner.closed:
            return
        if not runner.same_work(latest):
            # A user saved something else too, for which it's started again, with this. Not left to whoever
            # says so, who may not get through; nor waited for, since that waits for the one that asks
            self._reload_soon(device_id)
            return
        for option in module.options:
            name = option["id"]
            if name in values and changed.options.get(name) != before.get(name):
                now, was = (runner.option_in_words(option, one.get(name)) for one in (changed.options, before))
                runner.log.info("%s: %s, was %s", option["label"], now, was)
        runner.take_up_now(latest, picked)
        self._changed_at[device_id] = latest.updated_at
        if device_id in self.methods.runs:
            await self._take_up_readers(device_id, READERS_WAIT)

    async def _reload(self, device_id: str) -> Status | None:
        lock = self._locks.get(device_id)
        if lock is None:
            lock = self._locks[device_id] = asyncio.Lock()
        async with lock:
            if self._stopped:
                return None
            # Set on either of two channels, so it can be another device's that changed with this one
            await self._read_partners()
            runner = self._runners.get(device_id)
            changed: DeviceInfo | None = None
            if isinstance(runner, FunctionRunner):
                while True:
                    given = runner.taken_up
                    try:
                        changed = await self._in_database(lambda: self.devices.get(device_id, secrets=True))
                    except NotFound:
                        changed = None
                    if changed is None or not changed.enabled or not runner.same_work(changed):
                        break
                    # Its name, when it runs, and options such as a setpoint are taken up as it runs
                    module = self.registry.get(changed.kind, changed.module)
                    picked, _ = await self._with_methods(changed, module, lambda picked: None)
                    if given != runner.taken_up:
                        # It changed its own options meanwhile, which these may be from before
                        continue
                    runner.refresh(changed, picked)
                    self._know(changed)
                    self._changed_at[device_id] = changed.updated_at
                    return runner.status
                # Deactivated: its requests end now, not once it has stopped
                runner.close(ended=changed is None or not changed.enabled)
            if isinstance(runner, OutputRunner):
                # An Output whose module was set up with what it still has isn't started again,
                # which would switch it: its names and limits are taken up as it runs
                try:
                    changed = await self._in_database(lambda: self.devices.get(device_id, secrets=True))
                except NotFound:
                    changed = None
                if changed is not None and changed.enabled and not runner.stuck and runner.same_hardware(changed):
                    runner.refresh(changed)
                    self._know(changed)
                    self._changed_at[device_id] = changed.updated_at
                    self._measurements[device_id] = tuple(one.id for one in changed.measurements)
                    self._hold(changed)
                    return runner.status
            runner = self._runners.pop(device_id, None)
            if runner is not None:
                runner.close_methods()
            held = self._held.get(device_id, ())
            self._let_go(device_id)
            # An Output started again while the daemon runs, still driving what it did, carries on as
            # it was: it isn't switched to what it stops as and starts as in between. One that drives
            # other hardware now (a pin, a bus address) stops and starts as its channels are set to.
            keep = (
                isinstance(runner, OutputRunner)
                and changed is not None
                and changed.enabled
                # Not "not stuck": a switch under way is waited for by stop(keep=True), and a call that
                # doesn't return ends at its time limit, or leaves the runner not stopped and not resumed
                and runner.drives_same(changed)
            )
            if runner is not None:
                self._leaving[device_id] = runner
                try:
                    stopped = await (
                        runner.stop(keep=True) if keep and isinstance(runner, OutputRunner) else runner.stop()
                    )
                except BaseException:
                    # Cut off, as when the daemon is stopping: its teardown() is still owed
                    self._stuck[device_id] = runner
                    raise
                finally:
                    del self._leaving[device_id]
                if not stopped:
                    self._stuck[device_id] = runner
                if isinstance(runner, FunctionRunner):
                    if changed is not None and changed.enabled:
                        # Started again: it has a moment to say what it wants now
                        self.sharing.lapse(device_id, CARRY_ON_FOR)
                    else:
                        await self._in_database(self._forget_run, device_id)
                elif not isinstance(runner, OutputRunner) or runner.kept is None:
                    self.sharing.left(device_id)
                self._not_known_from_now(runner, held)
                if isinstance(runner, OutputRunner):
                    self._left[device_id] = runner
                    if runner.unset:
                        # A channel that couldn't be set to what it stops as: what it's at isn't known
                        self._unset_outputs[device_id] = frozenset(self._pins_of(runner.device))
                        await asyncio.to_thread(self._keep_unset)
                    elif stopped and not keep:
                        await asyncio.to_thread(self._forget_unset, {device_id})
            # A device that was stuck in a call: once the call has returned, its module releases
            # its hardware, whether or not the device is started again
            stuck = self._stuck.get(device_id)
            if stuck is not None and await stuck.finish():
                del self._stuck[device_id]
                stuck = None
            self._not_running.pop(device_id, None)
            self._changed_at.pop(device_id, None)
            try:
                device = await self._in_database(lambda: self.devices.get(device_id, secrets=True))
            except NotFound:
                noted = self._wont_go_on(device_id)
                self._left.pop(device_id, None)
                if self._give_up(device_id, None, self._pins_in_use()) or noted:
                    await asyncio.to_thread(self._keep_unset)
                self.sharing.forget(device_id)
                self.sharing.leave(device_id)
                # What used it has lost it, and may be deactivated for that
                self._look_now.set()
                await self._forget_its_files(device_id)
                for measurement_id in self._measurements.pop(device_id, ()):
                    self.writer.forget(measurement_id)
                    self._on_change.pop(measurement_id, None)
                    self._stored_in.pop(measurement_id, None)
                    self._reads_as.pop(measurement_id, None)
                    self._shown_in.pop(measurement_id, None)
                return None
            self._know(device)
            left = self._left.get(device_id)
            other = left is not None and not left.drives_same(device)
            # What the one before was left at, also when that was a while ago: its module was still in a call,
            # or it couldn't be started again
            resume = left.kept if left is not None and not other and device.enabled else None
            noted = resume is None and self._wont_go_on(device_id)
            if other:
                # Another pin or address now: what the one before was left at says nothing about it
                del self._left[device_id]
                await self._in_database(self._forget_ends, device_id)
            if self._give_up(device_id, device, self._pins_in_use(), other) or noted:
                await asyncio.to_thread(self._keep_unset)
            self._changed_at[device_id] = device.updated_at
            if device.enabled and self._is_older(device):
                # It can take a while, in which its page says so
                message = "Its options are from an older version of its module, and are being converted"
                self._not_running[device_id] = Status(state=ERROR, message=message)
                self._publish_status(device_id, self._not_running[device_id])
                await self._convert([device_id])
                self._not_running.pop(device_id, None)
                device = await self._in_database(lambda: self.devices.get(device_id, secrets=True))
                self._know(device)
                self._changed_at[device_id] = device.updated_at
            if not device.enabled and runner is not None and not isinstance(runner, FunctionRunner):
                # As a Function's, above: the place it had in a method
                await self._in_database(self._forget_run, device_id)
            if not device.enabled or device.kind == DeviceKind.ACTION:
                # Also one that couldn't be started any more, and still kept something off
                self.sharing.leave(device_id)
                return None
            if stuck is not None:
                # Starting it again would put two of them on the same hardware
                self._cant_run(device, "A call of its module from before it was restarted still hasn't returned")
                return self._not_running[device_id]
            await self._know_new_outputs()
            await self._start(device, resume=resume)
            return self.status_of(device_id)

    async def _device_ids(self) -> list[str]:
        return [device.id for device in await self._in_database(self.devices.all)]

    async def _environments(self) -> list[str]:
        assert self.libraries is not None
        return await self.libraries.names()

    def _look_after_libraries(self, modules: Iterable[LoadedModule]) -> None:
        """Have the libraries ready that users' modules declare. Their devices wait for it when they start,
        and nothing else does."""
        if self.libraries is not None:
            for module in modules:
                if module.source != "builtin":
                    self.libraries.look_after((module.kind, module.id), module.declaration)

    async def _forget_its_files(self, device_id: str) -> None:
        """A device was deleted: what its module wrote in its own folder goes too."""
        if self._modules is not None:
            try:
                await self._modules.forget(device_id)
            except ServiceError as error:
                logger.warning("What the module of a deleted device kept wasn't deleted: %s", error)

    def _forget_run(self, device_id: str) -> None:
        """A device that was deactivated has stopped: what it saved of its run since then ends too."""
        saved = SavedState(self.database, device_id)
        for key in [key for key in saved if key.startswith(RUN_KEY)]:
            del saved[key]

    async def command(self, device_id: str, command: str, fields: Mapping[str, Any], by: str = "") -> str:
        """Run one of the commands a device's module declares. Returns what it says. Raises LookupError
        when the device isn't running or has no such command, and what Runner.command() raises."""
        runner = self._runners.get(device_id)
        if runner is None:
            raise LookupError("The device isn't running")
        module = self.registry.find(runner.device.kind, runner.device.module)
        declared = module.declaration.get("commands", []) if module is not None else []
        if command == "measure" and isinstance(runner, InputRunner) and all(one["id"] != command for one in declared):
            # Every Input has this one: one that listens says that it can't
            runner.log.info("Measure now%s", f", by {by}" if by else "")
            # What it measured is on its page, in the units it's stored in
            return "Measured" if await runner.measure_now() else "Nothing was measured"
        return await runner.command(command, fields, by)

    async def clock_is_right(self, by: str = "") -> None:
        """A user says that the system's clock is right."""
        if not self.clock.right:
            logger.info("The clock is right%s", f", says {by}" if by else "")
            self.clock.user_says_right()
            await self._see_the_clock()

    async def measure(self, device_id: str) -> dict[int, float]:
        """Have a running Input measure now. Raises LookupError when it isn't running."""
        runner = self._runners.get(device_id)
        if not isinstance(runner, InputRunner):
            raise LookupError("The device isn't running" if runner is None else "Only an Input measures")
        return await runner.measure_now()

    async def switch(
        self,
        channel_id: str,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        by: str = "",
        again: bool = False,
    ) -> ChannelState:
        """Set an Output's channel, by hand or for an Input. Raises LookupError when its Output isn't
        running, Refused when a Function controls it (then ``override()`` does it), and what
        OutputRunner.switch() raises."""
        if duration is None:
            self._keep_an_off(channel_id, state, amount, by)
        runner, number = self._channel(channel_id)
        if name := self.sharing.controlled_by(channel_id):
            label = runner.channels[number].label
            raise Refused(f"{label} is controlled by {name}: a manual override switches it, for as long as you say")
        on, wanted = runner.wanted(number, state, amount)
        taken = self.sharing.taken(channel_id, on, wanted, by, duration)
        return await runner.switch(number, state, amount, duration, by, taken=taken, again=again)

    async def hold(self, channel_id: str, hold: str | None, by: str = "") -> ChannelState:
        """Keep a channel off or on until it's released (None). One that a Function controls isn't held
        on: that's a manual override."""
        if hold == OFF:
            self._keep_an_off(channel_id, OFF, None, by, hold=True)
        runner, number = self._channel(channel_id)
        name = self.sharing.controlled_by(channel_id)
        if hold == ON and name:
            label = runner.channels[number].label
            raise Refused(f"{label} is controlled by {name}: a manual override keeps it on, for as long as you say")
        taken = None
        if hold in (ON, OFF) and not name:
            on, wanted = runner.wanted(number, hold, None)
            taken = self.sharing.taken(channel_id, on, wanted, by)
        return await runner.hold(number, hold, by, taken=taken)

    async def override(
        self,
        channel_id: str,
        state: str | None = None,
        amount: float | None = None,
        duration: float | None = None,
        by: str = "",
        despite: Iterable[str] = (),
    ) -> ChannelState:
        """Switch a channel over what the Functions want, for some seconds or until it's given back. What
        can't be done yet is done as soon as it can be: the channel says what it waits for.

        :param despite: the Functions that keep it off, which the user was told about and doesn't mind
        """
        waiting = self._waiting_channel(channel_id)
        runner, number = waiting or self._channel(channel_id)
        on, wanted = runner.wanted(number, state, amount)
        if duration is not None:
            check_duration(duration)
        if on and waiting is not None:
            self._channel(channel_id)
        await self.sharing.take_over(channel_id, on, wanted, by, duration, despite)
        if self._waiting_channel(channel_id) is not None:
            # The override is there when it starts
            why = self._not_running[runner.device.id].message
            raise NotKnown(f"{runner.channels[number].label} is off as soon as its Output runs again: {why}")
        return runner.channels[number]

    async def give_back(self, channel_id: str) -> ChannelState:
        """End a manual override."""
        runner, number = self._channel(channel_id)
        await self.sharing.give_back(channel_id)
        return runner.channels[number]

    async def allow(self, channel_id: str) -> ChannelState:
        """Let a channel go on again that's off since its longest time on."""
        runner, number = self._channel(channel_id)
        await self.sharing.allow(channel_id)
        return runner.channels[number]

    def describe(self, channel: ChannelState) -> dict[str, Any]:
        """A channel as plain values: what it's at, and who wants what of it."""
        return channel.as_dict() | {"wanted": self.sharing.describe(channel.id)}

    def channel_states(self) -> list[ChannelState]:
        """Every running Output's channels, as they are now."""
        return [
            channel
            for runner in self._runners.values()
            if isinstance(runner, OutputRunner)
            for channel in runner.channels.values()
        ]

    def _channel(self, channel_id: str) -> tuple[OutputRunner, int]:
        found = self._running_channel(channel_id)
        if found is None:
            if waiting := self._waiting_channel(channel_id):
                runner, number = waiting
                raise LookupError(
                    f"{runner.channels[number].label} can't be switched now: its Output isn't running. "
                    f"{self._not_running[runner.device.id].message}"
                )
            raise LookupError("There's no such channel of an Output that's running")
        return found

    def _waiting_channel(self, channel_id: str) -> tuple[OutputRunner, int] | None:
        """A channel of an Output that was to be started again and couldn't be yet: at what it was left at."""
        for device_id, runner in self._left.items():
            if device_id in self._not_running and runner.kept is not None:
                for number, channel in runner.kept.channels.items():
                    if channel.id == channel_id:
                        return runner, number
        return None

    def _keep_an_off(
        self, channel_id: str, state: str | None, amount: float | None, by: str, hold: bool = False
    ) -> None:
        """An off by hand for an Output that couldn't be started again yet is kept, and done when it starts.
        Raises that it isn't done now. Returns for all else."""
        found = self._waiting_channel(channel_id)
        if found is None:
            return
        runner, number = found
        name = self.sharing.controlled_by(channel_id)
        if runner.wanted(number, state, amount)[0] or (name and not hold):
            return
        kept = runner.off_for_the_next(number, by, self._not_running[runner.device.id].message, hold)
        if runner.kept is not None and (taken := self.sharing.taken(channel_id, False, None, by)) is not None:
            taken(runner.kept.channels[number])
        raise kept

    def _running_channel(self, channel_id: str) -> tuple[OutputRunner, int] | None:
        for runner in self._runners.values():
            if isinstance(runner, OutputRunner):
                for channel in runner.channels.values():
                    if channel.id == channel_id:
                        return runner, channel.number
        return None

    def _state_of_channel(self, channel_id: str) -> ChannelState | None:
        found = self._running_channel(channel_id)
        return found[0].channels[found[1]] if found is not None else None

    async def _switch_linked(self, channel_id: str, state: str, by: str, again: bool) -> ChannelState:
        return await self.switch(channel_id, state, by=by, again=again)

    def _wanted_of(self, channel_id: str) -> bool | None:
        """What Functions, an override or a limit want of a channel, also by way of an Output that switches it."""
        wanted = self.sharing.wants(channel_id)
        if wanted is not None:
            return wanted
        for runner in self._runners.values():
            if not isinstance(runner, LinkedRunner):
                continue
            for link in runner.links:
                if link.channel_id == channel_id:
                    of_it = [self._wanted_of(channel.id) for channel in runner.channels.values()]
                    if of_it and of_it[0] is not None:
                        return of_it[0] != link.invert
        return None

    def _linked_of(
        self, listed: Iterable[DeviceInfo]
    ) -> tuple[dict[str, tuple[str, list[Link], bool]], dict[str, SavedState]]:
        """The Outputs that switch others, and what's saved of each."""
        found, saved = {}, {}
        for device in listed:
            if switches_others(self.registry.find(device.kind, device.module)):
                saved[device.id] = state = SavedState(self.database, device.id, self._database_thread)
                for channel in device.channels:
                    held = is_held_off(state.get(HOLD_KEY + channel.id))
                    found[device.id] = (channel.id, links(device.options), held)
        return found, saved

    def _standing_down(self, listed: Iterable[DeviceInfo]) -> set[str]:
        """The Functions that want no say over what they switch: they were paused before Mycodo was stopped."""
        functions = [one.id for one in listed if one.kind == DeviceKind.FUNCTION]
        return {one for one in functions if SavedState(self.database, one, self._database_thread).get(STANDS_DOWN_KEY)}

    def _keep_off_first(self, device: DeviceInfo, problem: str = "") -> None:
        """A Function that can keep channels off does so until it has run and knows that it needn't.

        :param problem: why it can't run
        """
        if device.keeps_off and device.id not in self._paused:
            why = f"It isn't running: {problem}" if problem else NOT_LOOKED_YET
            self.sharing.keep_off_first(device.keeps_off, device.id, device.name, why, anew=bool(problem))

    def _kept_off(self, channel_id: str) -> str | None:
        """For an Output that starts: what keeps a channel from starting as on. That's an Output that switches it,
        also by way of another, and is held off, overridden to off or kept off by a Function. One that's inverted
        there isn't kept from anything."""
        holds = self._keeps_off(channel_id)
        if holds is None:
            return None
        by = f"{STARTUP} ({self._name_of_channel(holds)} is kept off)"
        self.sharing.kept_off(channel_id, by)
        return by

    def _stays_off(self, channel_id: str) -> bool:
        """For an Output that stops: whether a channel is overridden to off, or kept off by a Function or by an
        Output that switches it. An override to on doesn't count: it ends with Mycodo."""
        by_one = self.sharing.overridden_off(channel_id) or self.sharing.is_kept_off(channel_id)
        return by_one or self._keeps_off(channel_id) is not None

    def _all_linked(self) -> dict[str, tuple[str, list[Link], bool]]:
        """The Outputs that switch others by their IDs: their channel, what they switch, and whether they're held
        off."""
        linked = dict(self._linked_yet)
        for runner in self._runners.values():
            if isinstance(runner, LinkedRunner):
                for channel in runner.channels.values():
                    linked[runner.device.id] = (channel.id, runner.links, runner.held_off)
        return linked

    def _keeps_off(self, channel_id: str) -> str | None:
        """The channel of the Output that keeps another one off, if one does."""
        linked = self._all_linked()
        switched = {channel: which for channel, which, _ in linked.values()}
        for holds, which, held in linked.values():
            off = held or self.sharing.overridden_off(holds) or self.sharing.is_kept_off(holds)
            waiting = [(link.channel_id, link.invert) for link in which] if off else []
            while waiting:
                one, goes_on = waiting.pop()
                if one == channel_id and not goes_on:
                    return holds
                waiting += [(link.channel_id, link.invert != goes_on) for link in switched.get(one, ())]
        return None

    def _ends_with(self, channel_id: str) -> float | None:
        """When an Output that switches a channel goes off by itself, also by way of another: the first of them. One
        that's inverted there goes on then."""
        linked = [one for one in self._runners.values() if isinstance(one, LinkedRunner)]
        switched = {channel.id: one.links for one in linked for channel in one.channels.values()}
        found = []
        for one in linked:
            if (when := one.ends_at()) is None:
                continue
            waiting, seen = [(link.channel_id, link.invert) for link in one.links], set()
            while waiting:
                which = waiting.pop()
                if which in seen:
                    continue
                seen.add(which)
                waiting += [(link.channel_id, link.invert != which[1]) for link in switched.get(which[0], ())]
            if (channel_id, False) in seen:
                found.append(when)
        return min(found, default=None)

    def _switched_by(self, device_id: str) -> set[str]:
        """The channels that an Output switches by itself, if it's one that does."""
        runner = self._runners.get(device_id)
        return {link.channel_id for link in runner.links} if isinstance(runner, LinkedRunner) else set()

    def _note_end(self, channel_id: str) -> None:
        found = self._running_channel(channel_id)
        if found is not None:
            found[0].note_end(found[1])

    def _forget_ends(self, device_id: str) -> None:
        """What was saved of when an Output's channels go off was for something else."""
        saved = SavedState(self.database, device_id)
        for key in [key for key in saved if key.startswith(ENDS_KEY)]:
            del saved[key]

    def _is_starting(self, channel_id: str) -> bool:
        device_id = self.sharing.device_of(channel_id) or ""
        runner = self._runners.get(device_id)
        return device_id in self._reloading or (isinstance(runner, OutputRunner) and runner.is_starting)

    def _tell_linked(self, device_id: str) -> None:
        """An Output runs now, or doesn't any more: those that switch others look whether it's one of theirs."""
        for runner in list(self._runners.values()):
            if isinstance(runner, LinkedRunner) and runner.device.id != device_id:
                runner.outputs_changed()

    def _name_of_channel(self, channel_id: str) -> str:
        try:
            return self.sharing.type_of(channel_id)[1]
        except LookupError:
            return "An output that was deleted"

    def _channel_state(self, channel_id: str) -> str | float | None:
        """What a channel is at, as a module asks: "on", "off", a duty cycle, or None."""
        found = next((one for one in self.channel_states() if one.id == channel_id), None)
        return None if found is None else self._value_of(found)

    @staticmethod
    def _value_of(found: ChannelState) -> str | float | None:
        if found.state == "unknown":
            return None
        if found.type == "on_off" or not found.on or found.amount is None:
            return found.state
        return found.amount

    def _blocked(self, channel: ChannelState) -> Refused | None:
        """Why a channel can't go on now: something it's never on together with is on, went off too
        short a time ago, or isn't known to be off."""
        now = asyncio.get_running_loop().time()
        for partner in self._partners.get(channel.id, ()):
            running = self._runners.get(partner.device_id)
            # One that was stopped is at what it was left at. One that hasn't run since Mycodo started
            # can be at anything.
            known = running if running is not None else self._left.get(partner.device_id)
            channels = known.channels.values() if isinstance(known, OutputRunner) else ()
            other = next((one for one in channels if one.id == partner.channel_id), None)
            on = other.may_be_on if other is not None else None
            if on:
                return Refused(
                    f"{channel.label} isn't switched on while {partner.label} is on: they're never on together"
                )
            if on is None or other is None:
                look = (
                    f"Look at the Output {partner.device_name}"
                    if running is not None or partner.device_id in self._not_running
                    else f"The Output {partner.device_name} isn't active: activate it"
                )
                return Refused(
                    f"{channel.label} isn't switched on: it isn't known whether {partner.label} is off, and they're "
                    f"never on together. {look}, or take it off that list of {channel.label}",
                    passes=True,
                )
            if other.last_on_at is not None and (left := other.last_on_at + partner.wait - now) > 0:
                return Refused(
                    f"{channel.label} isn't switched on for another {in_words(left)}: {partner.label} went off "
                    "only just, and they're never on together",
                    passes=True,
                    wait=left,
                    about=f"{channel.label} isn't switched on yet: {partner.label} went off only just, and they're "
                    "never on together",
                )
        return None

    async def _read_partners(self) -> None:
        """What each channel is never on together with, as it's saved now."""
        partners: dict[str, list[_Partner]] = {}
        for pair in await self._in_database(self.devices.interlocks):
            for one, other in ((0, 1), (1, 0)):
                partners.setdefault(pair.channel_ids[one], []).append(
                    _Partner(
                        pair.channel_ids[other],
                        pair.labels[other],
                        pair.device_ids[other],
                        pair.device_names[other],
                        pair.wait,
                    )
                )
        self._partners = partners

    def status_of(self, device_id: str) -> Status | None:
        """How an active device is doing, or None for one that isn't active."""
        runner = self._runners.get(device_id)
        return runner.status if runner is not None else self._not_running.get(device_id)

    def statuses(self) -> dict[str, Status]:
        return {device_id: runner.status for device_id, runner in self._runners.items()} | self._not_running

    def status(self) -> dict[str, Any]:
        """How the daemon is doing, for the System page."""
        states = [status.state for status in self.statuses().values()]
        return {
            "version": __version__,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "devices": {state: states.count(state) for state in sorted(set(states))},
            "loop_delay": round(self.loop_delay, 4),
            "clock_is_right": self.clock.right,
            "measurements": {
                "waiting": self.writer.pending,
                "store_reachable": self.writer.store_reachable,
                "dropped": self.writer.dropped,
                "refused": self.writer.refused,
            },
        }

    def latest(self, measurement_ids: list[str]) -> dict[str, Point]:
        """The newest value of each measurement that has reported since the daemon started."""
        found = {measurement_id: self.writer.latest(measurement_id) for measurement_id in measurement_ids}
        return {measurement_id: point for measurement_id, point in found.items() if point is not None}

    async def find(self, kind: str, module_id: str, option_id: str) -> list[dict[str, str]]:
        """What's there to choose from for an option of a module that says so with its find(). Raises LookupError,
        and ModuleError with what's in the way."""
        module = self.registry.get(kind, module_id)
        if not any(option["id"] == option_id and option.get("finds") for option in module.options):
            raise LookupError(f"{module.name} finds nothing for {option_id}")
        try:
            async with asyncio.timeout(FIND_TIMEOUT):
                if module.isolated or module.cls is None:
                    return found_of(await self.files.find(module, option_id))
                return found_of(await self._find_once(module, functools.partial(module.cls.find, option_id)))
        except TimeoutError:
            raise ModuleError(f"{module.name} was still looking after {FIND_TIMEOUT:g} seconds") from None
        except (ModuleError, NotDone) as error:
            raise ModuleError(str(error)) from None
        except Exception as error:
            raise ModuleError(reason(error)) from None

    async def _find_once(self, module: LoadedModule, look: Callable[[], Any]) -> Any:
        """Have one of Mycodo's own modules look for something, in a thread of its own: one that hangs keeps none of
        those that the daemon needs. And one at a time of each module: the next waits until it has returned."""
        key = (module.kind, module.id)
        while (before := self._finding.get(key)) is not None and not before.done():
            await asyncio.wait({before})
        looking = self._finding[key] = asyncio.ensure_future(in_a_thread(f"find-{module.id}", look))
        # It may be that nobody waits any more when it ends with an error
        looking.add_done_callback(lambda done: done.cancelled() or done.exception())
        return await asyncio.shield(looking)

    async def try_input(self, module_id: str, options: Mapping[str, Any]) -> tuple[Tried, DeviceInfo]:
        """Set an Input up as it would be, have it measure once, and let go of it. Nothing of it is stored, and its
        Pre Output isn't switched. Raises InvalidOptions, CantCheck and LookupError."""
        module = self.registry.get(DeviceKind.INPUT, module_id)
        device = await self._in_database(self.devices.as_added, DeviceKind.INPUT, module_id, options)
        if module.isolated and self._modules is None:
            return Tried(False, "Modules that aren't Mycodo's own can't be run on this system"), device
        if missing := option_tools.missing_required(module.options, device.options):
            labels = {str(one["id"]): str(one.get("label", one["id"])) for one in module.options}
            return Tried(False, f"Set first: {', '.join(labels.get(one, one) for one in missing)}"), device
        # One at a time: two can want the same bus or pin, and a small computer has enough with one
        try:
            async with asyncio.timeout(TURN_TIMEOUT):
                await self._one_try.acquire()
        except TimeoutError:
            return Tried(False, "Another Input is being tried. Try this one again in a moment"), device
        try:
            if self._stopped:
                return Tried(False, "Mycodo is stopping"), device
            # One that was cut off is let go of without anyone who waits
            await self._trial_over()
            for one in list(self._tried_stuck):
                before = self._stuck.get(one)
                if before is not None and not before.stuck:
                    # It has returned since: it's let go of now
                    await self.reload(one)
                if one not in self._stuck:
                    self._tried_stuck.discard(one)
                elif self._stuck[one].device.module == module_id:
                    said = "It still hasn't returned from the last time it was tried"
                    return Tried(False, said), device
            heard = Heard(self.writer)
            state = await self._in_database(Forgetful, self.database, device.id)
            context = DeviceContext(
                device,
                module,
                self.database,
                heard,  # type: ignore[arg-type]
                self.store,
                self.registry.units,
                asyncio.get_running_loop(),
                state=state,
                buses=self.buses,
                pins=self.pins,
                on_change=self._is_on_change,
                clock_right=lambda: self.clock.right,
                methods=self.methods,
                stored_in=self._stored_in.get,
                shown_in=self._shown_in.get,
            )
            # Now, and not before it waited: either can have become so meanwhile
            others = []
            for other in (*self._runners.values(), *self._leaving.values(), *self._stuck.values()):
                of = self.registry.find(other.device.kind, other.device.module)
                if of is not None:
                    others.append((of, other.device))
            if user := taken(module, device, others):
                return Tried(False, f"{user} uses the same sensor or port already"), device
            if self._stopped:
                return Tried(False, "Mycodo is stopping"), device
            runner = InputRunner(module, context, stop_timeout=self._stop_timeout, calls=self._apart(module, context))
            # Ended with the others if Mycodo is stopped meanwhile
            trial = self._trial = Trial(runner, module)
            try:
                tried = await try_out(runner, heard, bool(module.declaration.get("listens")))
                if trial.gives_way_to:
                    tried = Tried(
                        False, f"{trial.gives_way_to} was started meanwhile, and uses the same sensor or port"
                    )
                return tried, device
            finally:
                await self._trial_over()
        finally:
            self._one_try.release()

    async def _trial_over(self) -> None:
        """End the try there is, if there's one, and wait until its module has let go of everything."""
        trial = self._trial
        if trial is None:
            return
        if trial.ending is None:
            trial.ending = asyncio.create_task(self._let_go_of_trial(trial))
        # It goes on when what waits for it is cut off
        await asyncio.shield(trial.ending)

    async def _let_go_of_trial(self, trial: Trial) -> None:
        stopped = False
        try:
            trial.runner.close_methods()
            stopped = await trial.runner.stop()
        except Exception:
            logger.exception("%s didn't stop cleanly after it was tried", trial.device.name)
        finally:
            if not stopped:
                # Its teardown() is still owed
                self._stuck[trial.device.id] = trial.runner
                self._tried_stuck.add(trial.device.id)
            self._trial = None

    async def _comes_first(self, device: DeviceInfo, module: LoadedModule) -> None:
        """End the try of an Input that has the hardware of a device that's about to start."""
        while (trial := self._trial) is not None and same_hardware(module, device, trial.module, trial.device):
            trial.gives_way_to = device.name
            await self._trial_over()

    def bus_answers(self, bus: int, path: str | None = None) -> tuple[Answers, dict[int, list[str]]]:
        """What answers on an I2C bus, and the IDs of Mycodo's devices that are reading an address of it
        now, which isn't asked. One in error is: whether it answers is what one wants to know then.
        Waits for the bus: not on the loop. Raises ModuleError saying what's in the way."""
        reading = [
            (on, address, device_id)
            for device_id, runner in list(self._runners.items())
            for on, address in runner.reading()
        ]
        found = ask(self.buses, bus, path, [(on, address) for on, address, _ in reading])
        users: dict[int, list[str]] = {}
        for on, address, device_id in reading:
            if on == found.bus:
                users.setdefault(address, []).append(device_id)
        return found, users

    def subscribe(self) -> "asyncio.Queue[Event | None]":
        """A queue that gets every event from now on, and None when the stream ends. Give it back to unsubscribe()."""
        queue: asyncio.Queue[Event | None] = asyncio.Queue(maxsize=EVENT_BACKLOG)
        if self._streams_ended:
            queue.put_nowait(None)
        else:
            self._listeners.add(queue)
        return queue

    def unsubscribe(self, queue: "asyncio.Queue[Event | None]") -> None:
        self._listeners.discard(queue)

    async def _read_users_files(self, listed: Iterable[DeviceInfo]) -> None:
        """Read the new and changed files of users, while all that doesn't need them runs already. Each device
        whose module was read is started then."""
        try:
            # Of modules that are known, and whose devices were saved by an older version all the same
            older = {(device.kind, device.module) for device in listed if self._is_older(device)}
            for kind, module_id in older:
                await self._module_is_there(self.registry.get(kind, module_id))
            if self.files.unread:
                await self.files.read_the_rest(self._module_is_there)
                for device_id in list(self._not_running):
                    # Its file couldn't be used, or there's none: that's what its page says now
                    if self.registry.find(*await self._in_database(self._module_of, device_id)) is None:
                        await self.reload(device_id)
            if self.libraries is not None and not self._stopped:
                # A module whose file is gone keeps no libraries. One whose file can't be used keeps them, and
                # so do all of them when the folder itself isn't there or can't be listed: a disk that isn't
                # mounted yet doesn't cost every module its versions.
                self.libraries.all_are_known(gone_for_sure=self.files.listed and not self.registry.problems)
        except Exception:
            logger.exception("Reading the users' module files failed")

    def _module_of(self, device_id: str) -> tuple[str, str]:
        try:
            device = self.devices.get(device_id)
        except NotFound:
            return "", ""
        return device.kind, device.module

    async def _module_is_there(self, module: LoadedModule) -> None:
        """A user's module was read: what an older version of it saved is converted, and its devices start."""
        self._look_after_libraries([module])
        its = [one for one in await self._in_database(self.devices.all, module.kind) if one.module == module.id]
        # The others get it once they're converted: what they pick in their options can say what it's of
        await self._add_what_is_new([device.id for device in its if not self._is_older(device)])
        # Those that are active are converted as they're started
        await asyncio.gather(*(self.reload(device.id) for device in its if device.enabled))
        await self._convert([device.id for device in its if not device.enabled and self._is_older(device)])

    async def _add_what_is_new(self, device_ids: list[str] | None = None) -> None:
        """The measurements and channels that a newer version of a module has, for the devices that are there."""
        added = await self._in_database(self.devices.add_what_is_new, device_ids)
        for device_id, names in added.items():
            logger.info("Device %s has something new from its module: %s", device_id, ", ".join(names))

    def _is_older(self, device: DeviceInfo) -> bool:
        module = self.registry.find(device.kind, device.module)
        return module is not None and device.options_version < module.options_version

    async def _convert(self, device_ids: list[str]) -> None:
        """Convert options of users' modules. Not in the database's thread: their processes are waited for."""
        if device_ids:
            results = await asyncio.to_thread(self.devices.upgrade_options, device_ids)
            self._say_converted(results)
            await self._add_what_is_new([device_id for device_id, problem in results.items() if problem is None])

    def _say_converted(self, results: Mapping[str, str | None]) -> None:
        for device_id, problem in results.items():
            if problem is None:
                self._not_converted.pop(device_id, None)
            else:
                self._not_converted[device_id] = problem
                logger.warning("The options of device %s couldn't be converted: %s", device_id, problem)

    def _why_older(self, device: DeviceInfo) -> str:
        problem = self._not_converted.get(device.id)
        return f"and couldn't be converted: {problem}" if problem else "and are being converted"

    async def check_options(self, kind: str, module_id: str, digest: str, values: Mapping[str, Any]) -> None:
        """Have a user's module look at options, for the web server. Raises InvalidOptions, CantCheck, and
        LookupError when there's no such module or its file isn't the one that was read."""
        module = self.registry.get(kind, module_id)
        if module.digest != digest:
            raise UnknownModule(f"{module.name} has changed: load the page again")
        await self._look_at(module, module.validate(values))

    def _libraries(self) -> Libraries:
        if self.libraries is None:
            raise NoLibraries("Users' modules aren't run on this system, so there are no libraries for them")
        return self.libraries

    async def choose_libraries(self, kind: str, module_id: str, own: bool) -> None:
        """A user's choice for one of their modules: libraries of its own, or the ones that modules share. Its
        devices are started again with them. Raises LookupError, and LibrariesError when that can't be: it has
        what it had then."""
        module = self.registry.get(kind, module_id)
        if module.source == "builtin":
            raise UnknownModule(f"{module.name} comes with Mycodo, and has Mycodo's libraries")
        await self._libraries().choose((kind, module_id), module.declaration, own)
        await self._start_again([module])

    async def try_libraries_again(self, kind: str, module_id: str) -> None:
        """Try again now to install what a module needs, and start its devices. Raises LookupError."""
        module = self.registry.get(kind, module_id)
        await self._libraries().try_again((kind, module_id))
        await self._start_again([module])

    async def set_typed_libraries(self, libraries: Sequence[str]) -> None:
        """The libraries for the Python that's typed into Mycodo. The devices that run such are started again
        with them. Raises LibraryError and LibrariesError: what there was stays as it is then."""
        await self._libraries().set_typed(libraries)
        await self._start_again([one for one in self.registry.all() if one.source == "builtin" and one.isolated])

    async def update_libraries(self, name: str, compare: bool = True) -> None:
        """Find the newest versions that fit for one environment, and start the devices of its modules again
        when it has others then. Raises LibrariesError: nothing has changed then.

        :param compare: False: built afresh whatever the files of the one there are like
        """
        await self._moved(await self._libraries().update(name, compare=compare))

    async def libraries_as_before(self, name: str) -> None:
        """Have the versions again that an environment had before its last update, and start the devices of
        its modules again. Raises LibrariesError: nothing has changed then."""
        await self._moved(await self._libraries().go_back(name))

    async def _moved(self, keys: Iterable[tuple[str, str]]) -> None:
        moved = set(keys)
        typed = TYPED in moved
        await self._start_again(
            one
            for one in self.registry.all()
            if (one.kind, one.id) in moved or (typed and one.source == "builtin" and one.isolated)
        )

    async def _start_again(self, modules: Iterable[LoadedModule]) -> None:
        """Start the active devices of modules again: a process has the libraries it was started with."""
        keys = {(module.kind, module.id) for module in modules}
        listed = await self._in_database(self.devices.all)
        its = [device for device in listed if device.enabled and (device.kind, device.module) in keys]
        await asyncio.gather(*(self.reload(device.id) for device in its))

    async def _look_at(self, module: LoadedModule, options: BaseModel) -> None:
        try:
            await self.files.check_options(module, options)
        except NotDone as error:
            raise CantCheck(str(error)) from None
        except ModuleError as error:
            raise InvalidOptions({"options": str(error)}) from None
        except Exception as error:
            raise check_failed(str(error)) from None

    async def _start(self, device: DeviceInfo, resume: Resume | None = None) -> None:
        """
        :param resume: for an Output started again while the daemon runs, still driving what it did: its
            channels as they were, which it carries on as
        """
        self._measurements[device.id] = tuple(measurement.id for measurement in device.measurements)
        self._changed_at[device.id] = device.updated_at
        module = self.registry.find(device.kind, device.module)
        if module is None:
            self._cant_run(
                device,
                "The files of users' modules are being read: it starts once its own was"
                if self.files.unread
                else f"The module {device.module} isn't installed, or its file can't be used",
            )
            return
        if device.options_version < module.options_version:
            self._cant_run(device, f"Its options are from an older version of its module, {self._why_older(device)}")
            return
        if not device.options_valid:
            self._cant_run(device, "Its saved options don't fit the module any more: save the device's options again")
            return
        if module.isolated and self._modules is None:
            self._cant_run(device, "Modules that aren't Mycodo's own can't be run on this system")
            return
        if device.kind not in (*_ORDER, DeviceKind.ACTION):
            self._cant_run(device, f"Devices of kind {device.kind} aren't run by this version of Mycodo yet")
            return
        try:
            picked, (state, last) = await self._with_methods(
                device, module, lambda picked: self._state_of(device.id, picked)
            )
            context = DeviceContext(
                device,
                module,
                self.database,
                self.writer,
                self.store,
                self.registry.units,
                asyncio.get_running_loop(),
                state=state,
                on_stored=lambda points, late, device_id=device.id: self._publish_points(device_id, points, late),  # type: ignore[misc]
                buses=self.buses,
                pins=self.pins,
                on_change=self._is_on_change,
                holds=lambda measurement_id: measurement_id in self._holding,
                outputs=lambda made, device=device: self._outputs_for(device, made),  # type: ignore[misc]
                devices=lambda made, module=module: OtherDevices(  # type: ignore[misc]
                    made,
                    module,
                    self._asked_to_activate,
                    self._asked_to_command,
                    asyncio.get_running_loop(),
                    self.how_it_is,
                ),
                clock_right=lambda: self.clock.right,
                methods=self.methods,
                stored_in=self._stored_in.get,
                shown_in=self._shown_in.get,
                name_of=self._name_of,
            )
            context.methods.use(picked, last)
            (self._paused.add if state.get(STANDS_DOWN_KEY) else self._paused.discard)(device.id)
            self._keep_off_first(device)
            context.on_message = functools.partial(self._send_message, device, module)
        except Exception as error:
            self._cant_run(device, reason(error))
            return
        await self._comes_first(device, module)
        runner: Runner
        apart = self._apart(module, context)
        if device.kind == DeviceKind.OUTPUT:
            self.sharing.restore(device.id, context.state)
            made = functools.partial(LinkedRunner, others=self._others) if switches_others(module) else OutputRunner
            runner = made(
                module,
                context,
                on_change=self._publish_status,
                on_channel=self._channel_changed,
                blocked=self._blocked,
                resume=resume,
                not_known=device.id in self._unset_outputs,
                starts_off=self.sharing.starts_off,
                wants_off=self.sharing.wants_off,
                kept_off=self._kept_off,
                stays_off=self._stays_off,
                ends_with=self._ends_with,
                on_longest=self.sharing.ran_out,
                stop_timeout=self._stop_timeout,
                calls=apart,
            )
        elif device.kind == DeviceKind.FUNCTION:
            context.on_save_options = lambda values, device_id=device.id: self._save_its_options(device_id, values)
            runner = FunctionRunner(
                module,
                context,
                context.outputs,
                self.clock,
                on_change=self._publish_status,
                stop_timeout=self._stop_timeout,
                calls=apart,
            )
        elif device.kind == DeviceKind.ACTION:
            runner = ActionRunner(
                module, context, on_change=self._publish_status, stop_timeout=self._stop_timeout, calls=apart
            )
        else:
            runner = InputRunner(
                module,
                context,
                on_change=self._publish_status,
                stop_timeout=self._stop_timeout,
                calls=apart,
                before=PreOutput(device, self.sharing, self._pre_output_turns).on,
            )
        if apart is not None:
            apart.on_ended = runner.ended
        self._runners[device.id] = runner
        self._left.pop(device.id, None)
        self._hold(device)
        if isinstance(runner, FunctionRunner | InputRunner):
            self._give_lists(runner, module)
        runner.start()
        self._publish_status(device.id, runner.status)

    def _apart(self, module: LoadedModule, context: DeviceContext) -> Apart | None:
        """A process of its own for a module that runs in one. None for Mycodo's own."""
        if not module.isolated or self._modules is None:
            return None
        return Apart(module, context, self._modules, self.libraries)

    def _outputs_for(self, device: DeviceInfo, context: DeviceContext) -> FunctionOutputs | DeviceOutputs | NoOutputs:
        """What a device switches other devices' channels with: requests for a Function, and one switch at
        a time for the others."""
        loop = asyncio.get_running_loop()
        if device.kind == DeviceKind.FUNCTION:
            return FunctionOutputs(device, self.sharing, self.switch, self._channel_state, loop)
        parent = self._runners.get(device.parent_id or "")
        if isinstance(parent, FunctionRunner):
            # Its Function's requests
            return ActionOutputs(parent.outputs, parent.device, self.sharing, self.switch, self._channel_state, loop)
        if parent is not None:
            by = f"the action {device.name} of {parent.device.name}"
            return DeviceOutputs(self.switch, self._channel_state, loop, by, context.log)
        if device.kind == DeviceKind.ACTION:
            # Its parent isn't running: it isn't run either, and switches nothing if it were
            return NoOutputs()
        return DeviceOutputs(self.switch, self._channel_state, loop, f"the {device.kind} {device.name}", context.log)

    def _functions(self) -> list[FunctionRunner]:
        return [runner for runner in self._runners.values() if isinstance(runner, FunctionRunner)]

    async def units_changed(self, device_id: str) -> None:
        """A device's measurements are shown in other units: a Function says values in those. So can those of
        others be that go by them, such as the setpoints for them."""
        for device in await self._in_database(self.devices.all):
            for measurement in device.measurements:
                if measurement.id in self._shown_in:
                    self._shown_in[measurement.id] = measurement.display_unit or ""

    async def _know_new_outputs(self) -> None:
        """Nobody tells of an Output that was added and isn't active yet. What's about to start may be set to use
        one, and is to find it as it is: on or off, say, and that it isn't active."""
        ids = await self._in_database(self.devices.ids, DeviceKind.OUTPUT)
        if all(self.sharing.knows(id) for id in ids):
            return
        new = [one for one in await self._in_database(self.devices.all, DeviceKind.OUTPUT) if one.id in ids]
        new = [one for one in new if not self.sharing.knows(one.id)]
        for output in new:
            self._know(output)
        # One that was deleted while it was read can have been forgotten before it was known here
        there = await self._in_database(self.devices.ids, DeviceKind.OUTPUT)
        for output in new:
            if output.id not in there and output.id not in self._runners:
                self._forget_output(output)

    def _forget_output(self, output: DeviceInfo) -> None:
        self.sharing.forget(output.id)
        for measurement in output.measurements:
            for kept in (self._on_change, self._stored_in, self._reads_as, self._shown_in):
                kept.pop(measurement.id, None)

    def _know(self, device: DeviceInfo) -> None:
        """Which of a device's measurements are stored only when they change, active or not: another
        device can read them, on the loop, where the database isn't asked."""
        self._called[device.id] = device.name
        for channel in device.channels:
            self._called[channel.id] = channel_label(device.name, len(device.channels), channel.name, channel.number)
        for measurement in device.measurements:
            self._called[measurement.id] = f"{device.name}: {measurement.name or self._kind_in_words(measurement)}"
            self._on_change[measurement.id] = measurement.on_change
            self._stored_in[measurement.id] = measurement.storage_unit
            reads_as = (measurement.kind, measurement.source_unit, measurement.storage_unit, measurement.transform)
            if self._reads_as.setdefault(measurement.id, reads_as) != reads_as:
                # Rescaled, say: 2.5 V isn't a pH of 2.5
                self._reads_as[measurement.id] = reads_as
                self.writer.forget(measurement.id)
            self._shown_in[measurement.id] = measurement.display_unit or ""
        if device.kind == DeviceKind.OUTPUT:
            self.sharing.know(device)
        self.notifier.know(device.id, device.name, device.kind)

    def _kind_in_words(self, measurement: MeasurementInfo) -> str:
        try:
            return self.registry.units.kind(measurement.kind).name
        except UnitError:
            return measurement.kind

    def _send_message(
        self,
        device: DeviceInfo,
        module: LoadedModule,
        text: str,
        title: str,
        by: Sequence[str],
        to: Sequence[str],
        needed: str,
    ) -> str:
        """Queue a message that a device's module wants sent to the user. On the loop."""
        if to and module.isolated:
            # A user's code: its message goes to those the user has set up
            raise ModuleError("Only Mycodo's own modules choose who a message goes to")
        page = device.parent_id or device.id
        return self.notifier.send((device.id, device.name), text, title, by, to, needed, page)

    def _hold(self, device: DeviceInfo) -> None:
        """A running device: its measurements stored when they change hold their last value."""
        self._held[device.id] = tuple(one.id for one in device.measurements if one.on_change)
        self._holding = frozenset(one for ids in self._held.values() for one in ids)

    def _not_known_from_now(self, runner: Runner, measurement_ids: tuple[str, ...]) -> None:
        """An Input stored only when it changes, stopped: what it's at isn't known from now, and its
        last value doesn't hold across the time it's not running. An Output's state is what it was
        set to stop as, or its own not known point."""
        if not isinstance(runner, InputRunner):
            return
        now = datetime.now(UTC)
        points = [Point(measurement_id, now, UNKNOWN) for measurement_id in measurement_ids]
        for point in points:
            self.writer.add(point)
        self._tell_functions(points)

    def _tell_functions(self, points: list[Point]) -> None:
        """New values, for the Functions that run when something they use changes."""
        for runner in self._functions():
            runner.measured(points, lambda point: point.value >= 0 or not self._on_change.get(point.measurement_id))

    def _let_go(self, device_id: str) -> None:
        """A device that isn't running: what it last stored isn't known to be so now."""
        if self._held.pop(device_id, None) is not None:
            self._holding = frozenset(one for ids in self._held.values() for one in ids)

    def _is_on_change(self, measurement_id: str) -> bool:
        """Whether a measurement is stored only when it changes. One of a device the daemon hasn't been
        told about is looked up in the database."""
        known = self._on_change.get(measurement_id)
        if known is None:
            try:
                device = self.devices.device_of_measurement(measurement_id)
            except NotFound:
                return False
            known = next((one.on_change for one in device.measurements if one.id == measurement_id), False)
            self._on_change[measurement_id] = known
        return known

    def _cant_run(self, device: DeviceInfo, problem: str) -> None:
        self._not_running[device.id] = Status(state=ERROR, message=problem, errors=1)
        if device.kind == DeviceKind.FUNCTION:
            # It was running before with other settings: what it asked for ends
            self.sharing.leave(device.id, failed=True)
            self._keep_off_first(device, problem)
        logger.warning("%s isn't running: %s", device.name, problem)
        self._publish_status(device.id, self._not_running[device.id])

    async def check_for_changes(self) -> None:
        """Take up what changed in the database without the daemon being told.

        The web server tells the daemon after each change. This catches a message that was lost,
        so a deleted device doesn't keep running until the next restart.
        """
        known_at = dict(self._changed_at)
        listed = await self._in_database(self.devices.all)
        await self._read_partners()
        wanted = {
            device.id: device.updated_at for device in listed if device.enabled and device.kind != DeviceKind.ACTION
        }
        # Actions are taken up with their parent
        known = (set(self._runners) | set(self._not_running)) - set(self._parent_of)
        changed = [device_id for device_id in known if device_id not in wanted]
        changed += [device_id for device_id, at in wanted.items() if self._changed_at.get(device_id) != at]
        # A device that was stuck in a call when it was stopped, and whose call has returned since:
        # its module can release its hardware now, and the device can start again if it's still active
        returned = [
            device_id for device_id, runner in self._stuck.items() if not runner.stuck and device_id not in changed
        ]
        # One that was taken up while the database was read isn't again: what was read is from before
        changed = [one for one in changed if self._changed_at.get(one) == known_at.get(one)]
        for device_id in changed:
            logger.info("Device %s changed in the database: taking it up now", device_id)
        await asyncio.gather(*(self.reload(device_id) for device_id in (*changed, *returned)))
        actions: dict[str, list[DeviceInfo]] = {}
        for device in listed:
            if device.parent_id is not None:
                actions.setdefault(device.parent_id, []).append(device)
        others = [
            parent_id
            for parent_id in set(actions) | set(self._actions_as)
            if self._actions_as.get(parent_id) != (_as_they_are(actions[parent_id]) if parent_id in actions else None)
        ]
        await asyncio.gather(*(self._take_up_actions(parent_id) for parent_id in others if parent_id not in changed))
        if any(runner.picked for runner in self._runners.values()):
            stamp = await self._in_database(self.methods.stamp)
            if stamp != self._methods_stamp:
                self.methods.changes += 1
                await self._take_up_methods()
                self._methods_stamp = stamp

    async def _check_every_interval(self) -> None:
        while True:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._check_interval):
                    await self._look_now.wait()
            self._look_now.clear()
            try:
                await self.check_for_changes()
            except Exception:
                logger.exception("Checking the database for changes failed, trying again later")

    def _publish_status(self, device_id: str, status: Status) -> None:
        if status.state == STOPPED and device_id in self._runners:
            return
        self._publish({"type": "status", "device": device_id} | status.as_dict())
        self.notifier.seen(device_id, status)
        self._tell_how_it_is(device_id)
        if status.state == RUNNING:
            self.sharing.running(device_id)
        elif status.state == ERROR and isinstance(self._runners.get(device_id), OutputRunner):
            self._tell_linked(device_id)

    def how_it_is(self, device_id: str) -> str:
        """How a device is doing, for the Functions that look at it: "inactive", "starting", "running" or
        "error". Read from modules' threads. An Action is as it was when it ran last."""
        return self._doing.get(device_id, INACTIVE)

    def _tell_how_it_is(self, device_id: str) -> None:
        """Take note of how a device is doing, and tell the Functions that look at it. One that's started again
        with other settings isn't inactive in between, and one in error stays so until it runs."""
        if device_id in self._reloading or self._stopped:
            return
        status, before = self.status_of(device_id), self.how_it_is(device_id)
        state = INACTIVE if status is None or status.state == STOPPED else status.state
        if state == STARTING and before != INACTIVE:
            return
        if state == INACTIVE:
            self._doing.pop(device_id, None)
        else:
            self._doing[device_id] = state
        if state != before:
            for runner in self._functions():
                runner.device_is(device_id, state)

    def _name_of(self, chosen: str) -> str:
        """What a measurement, a channel or a device is called, for a module's texts. Read from their threads."""
        return self._called.get(chosen, "")

    def _publish_channel(self, channel: ChannelState) -> None:
        self._publish({"type": "channel"} | self.describe(channel))

    def _channel_changed(self, channel: ChannelState) -> None:
        self.sharing.changed(channel)
        for one in self._runners.values():
            if isinstance(one, LinkedRunner) and one.switches(channel.id):
                one.outputs_changed()
        self._publish_channel(channel)
        value = self._value_of(channel)
        for runner in self._functions():
            runner.switched(channel.id, value)

    async def _mark_outputs_not_known(self, listed: list[DeviceInfo]) -> None:
        """When the daemon ended without stopping: a point that says the channels it left on aren't
        known from then. They may have been switched by hand, or lost power. Before the outputs start,
        which sets each to what it starts as."""
        recorded = {
            channel.id: measurement.id
            for device in listed
            if device.kind == DeviceKind.OUTPUT
            for channel in device.channels
            for measurement in device.measurements
            if measurement.channel == channel.number
            and measurement.kind == STATE_MEASUREMENTS.get(channel.type, ("",))[0]
        }
        ended_badly, last_alive = False, None
        if self._running_file is not None:
            with contextlib.suppress(OSError):
                last_alive = datetime.fromtimestamp(self._running_file.stat().st_mtime, UTC)
                ended_badly = True
        if not ended_badly or not recorded:
            return
        try:
            last = await self.store.last(list(recorded.values()))
        except Exception as error:
            logger.warning(
                "What the outputs were set to before couldn't be read (%s): what isn't known isn't marked",
                reason(error),
            )
            return
        for measurement_id in recorded.values():
            point = last.get(measurement_id)
            if point is None or point.value < 0:
                continue
            if point.value > 0 and last_alive is not None:
                # Not known from when the daemon was last seen running, or from right after the
                # channel's own last point where that's later
                at = max(last_alive, point.time + timedelta(milliseconds=1))
                if at >= datetime.now(UTC):
                    # The clock is behind what was recorded: a Pi without a clock of its own, before
                    # it's set. A point now would be older than the one it says isn't true any more.
                    logger.warning("The clock is behind the last record: what the outputs were isn't marked")
                    continue
                self.writer.add(Point(measurement_id, at, UNKNOWN), own_time=True)

    def _last_seen_running(self) -> float | None:
        """When the daemon before this one was, by the system's clock, if it ended without stopping."""
        try:
            return self._running_file.stat().st_mtime if self._running_file is not None else None
        except OSError:
            return None

    async def _say_its_running(self) -> None:
        """Keep the file that says the daemon runs, with the time it was last seen to."""
        if self._running_file is None:
            return
        while True:
            try:
                await asyncio.to_thread(self._say_so)
            except OSError as error:
                logger.warning("%s couldn't be written: %s", self._running_file, error)
            await asyncio.sleep(RUNNING_FILE_INTERVAL)

    def _say_so(self) -> None:
        with self._files_lock:
            # Not once it's being stopped, which removes the file
            if self._running_file is not None and not self._stopped:
                self._running_file.touch()

    def _wont_go_on(self, device_id: str) -> bool:
        """An Output that was left as it was, for the next one to carry on from, isn't started again as that.
        Returns whether it's noted now as one that's still to be set to what it stops as."""
        left = self._left.get(device_id)
        if left is None or left.kept is None:
            return False
        self.sharing.left(device_id)
        left.wont_go_on()
        if left.unset:
            self._unset_outputs[device_id] = frozenset(self._pins_of(left.device))
        return bool(left.unset)

    def _pins_in_use(self) -> dict[str, str]:
        """The pins of the devices that run, each with whose it is."""
        return {pin: one.device.name for one in self._runners.values() for pin in self._pins_of(one.device)}

    def _give_up(
        self, device_id: str, device: DeviceInfo | None, taken: Mapping[str, str], other: bool = False
    ) -> bool:
        """See whether a noted Output still has what it couldn't set. With other settings it can't be set any
        more, which is said once. Returns whether the note changed.

        :param device: as it is now, or None when it was deleted
        :param taken: pins that others set by now
        :param other: it's known to drive something else now, also where it has no pins
        """
        pins = self._unset_outputs.get(device_id)
        if pins is None or (device is not None and self.registry.find(device.kind, device.module) is None):
            # Which pins it has isn't known while its module isn't installed
            return False
        left = pins & self._pins_of(device) if device is not None else frozenset[str]()
        if device is not None and (left == pins if pins else not other):
            return False
        if left:
            self._unset_outputs[device_id] = left
        else:
            del self._unset_outputs[device_id]
        lost = sorted(pins - left - set(taken))
        if lost or not pins:
            why = "its Output was deleted" if device is None else f"{device.name} has other settings now"
            logging.getLogger(f"{DEVICE_LOGGER}.{device_id}").error(
                "%s may still be on: it couldn't be switched off before, and %s",
                " and ".join(lost) if lost else "What an Output switched",
                why,
            )
        return True

    def _give_up_what_changed(self, devices: Iterable[DeviceInfo], taken: Mapping[str, str]) -> None:
        """The same for all that are noted, after a time in which no daemon ran."""
        there = {device.id: device for device in devices}
        if any([self._give_up(device_id, there.get(device_id), taken) for device_id in list(self._unset_outputs)]):
            self._keep_unset()

    def _noted_unset(self) -> dict[str, frozenset[str]]:
        """The Outputs a daemon noted, each with its pins."""
        if self._unset_file is None:
            return {}
        try:
            noted = json.loads(self._unset_file.read_text(encoding="utf-8"))
            return {str(device_id): frozenset(map(str, pins)) for device_id, pins in noted.items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, AttributeError, TypeError) as error:
            logger.warning("%s couldn't be read: %s", self._unset_file, error)
            return {}

    def _forget_unset(self, device_ids: set[str]) -> None:
        """Those are at what they stop as now."""
        if any([self._unset_outputs.pop(device_id, None) is not None for device_id in device_ids]):
            self._keep_unset()

    def _keep_unset(self) -> None:
        """Write down which are noted now. One at a time: Outputs are deactivated side by side."""
        if self._unset_file is None:
            return
        beside = self._unset_file.with_suffix(".new")
        with self._files_lock:
            noted = {device_id: sorted(pins) for device_id, pins in self._unset_outputs.copy().items()}
            try:
                if noted:
                    beside.write_text(json.dumps(noted), encoding="utf-8")
                    beside.replace(self._unset_file)
                else:
                    self._unset_file.unlink(missing_ok=True)
            except OSError as error:
                logger.warning("%s couldn't be written: %s", self._unset_file, error)

    async def _watch_the_clock(self) -> None:
        """Until the clock is right, see whether it is; then keep a note of the time. And see when it
        jumps: what goes by the time of day is worked out again then."""
        loop = asyncio.get_running_loop()
        looked, saved = loop.time(), None
        while True:
            await asyncio.sleep(_LAG_INTERVAL)
            now = loop.time()
            if not self.clock.right and (abs(self._jump()) > CLOCK_JUMP or now - looked >= CLOCK_INTERVAL):
                looked = now
                await asyncio.to_thread(self.clock.look)
                if self.clock.right:
                    logger.info("The system's clock is right now")
            await self._see_the_clock()
            if self.clock.right and (saved is None or now - saved >= CLOCK_SAVED_EVERY):
                saved = now
                await asyncio.to_thread(self.clock.save)

    def _jump(self) -> float:
        """By how many seconds the system's clock was set since the daemon last saw it. Small ones are none:
        a clock that's kept right by a time server goes a little faster or slower."""
        return time.time() - time.monotonic() - self.methods.seen.apart

    async def _see_the_clock(self) -> None:
        """Hand on what became of the system's clock since it was last seen. After it was looked at whether
        it's right: a time server sets it and says so in one, and a user presses the button right after
        setting it. The jump was one of a clock that was wrong then."""
        seen, seconds = self.methods.seen, self._jump()
        jumped = abs(seconds) > CLOCK_JUMP
        if jumped:
            logger.warning("The system's clock was set %+.0f seconds", seconds)
        if jumped or self.clock.right != seen.right:
            await self._clock_was_set(seconds if jumped else 0.0, seen.right)
        else:
            self.methods.seen = dataclasses.replace(seen, apart=seen.apart + seconds)

    async def _clock_was_set(self, seconds: float, was_right: bool) -> None:
        """The system's clock was set by so many seconds, or is known to be right now.

        :param was_right: whether it was right before that
        """
        right = self.clock.right
        self.methods.clock_was_set(seconds, right)
        for runner in self._runners.values():
            runner.clock_was_moved(seconds, was_right)
        try:
            await self._in_database(self.methods.move_saved, seconds, was_right, right, frozenset(self._runners))
        except Exception:
            logger.exception("The places in methods that were saved couldn't be moved with the clock")
        await self._look_at_runs(self.methods.runs)
        self.sharing.clock_was_set()
        for runner in self._functions():
            runner.clock_was_set()

    def _publish_points(self, device_id: str, points: list[Point], late: bool = False) -> None:
        if not late:
            self._tell_functions(points)
            self._run_for_input(device_id, points)
        self._publish(
            {
                "type": "measurements",
                "device": device_id,
                "points": [
                    {"measurement": point.measurement_id, "time": point.time.isoformat(), "value": point.value}
                    for point in points
                ],
            }
        )

    def _publish_line(self, device_id: str, line: Line) -> None:
        """A device logged a line. Called from whichever thread logged it: a module's own, often."""
        loop = self._loop
        if loop is None or self._streams_ended:
            return
        with contextlib.suppress(RuntimeError):
            # RuntimeError: the loop is closed, and there's nobody left to tell
            loop.call_soon_threadsafe(self._publish, {"type": "log", "device": device_id} | line)

    def _publish(self, event: Event) -> None:
        for queue in self._listeners:
            _put(queue, event)

    async def _watch_the_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            due = loop.time() + _LAG_INTERVAL
            await asyncio.sleep(_LAG_INTERVAL)
            self.loop_delay = max(0.0, loop.time() - due)


def _put(queue: "asyncio.Queue[Event | None]", event: Event | None) -> None:
    if queue.full():
        # A listener that fell behind loses the oldest, and the daemon doesn't wait for it
        with contextlib.suppress(asyncio.QueueEmpty):
            queue.get_nowait()
    queue.put_nowait(event)


def _as_they_are(actions: Sequence[DeviceInfo]) -> tuple[Any, ...]:
    """What of a parent's Actions the daemon runs them by: when that's something else, they're taken up."""
    return tuple(
        sorted((one.id, one.updated_at, one.enabled, one.position, one.action_list, one.no_wait) for one in actions)
    )


class _Checks:
    """What the settings' rules ask users' modules, from a thread."""

    def __init__(self, daemon: Daemon) -> None:
        self._daemon = daemon

    def _wait_for(self, asked: Coroutine[Any, Any, T]) -> T:
        loop = self._daemon._loop
        if loop is None or not loop.is_running():
            asked.close()
            raise CantCheck("Mycodo's daemon isn't running")
        return asyncio.run_coroutine_threadsafe(asked, loop).result()

    def validate(self, module: LoadedModule, options: BaseModel) -> None:
        self._wait_for(self._daemon._look_at(module, options))

    def upgrade(self, module: LoadedModule, version: int, options: dict[str, Any]) -> Any:
        try:
            return self._wait_for(self._daemon.files.upgrade_options(module, version, options))
        except NotDone as error:
            raise CantCheck(str(error)) from None
        except Exception as error:
            raise ModuleError(str(error)) from None
