"""The service that has a process for each module that isn't Mycodo's own: ``mycodo-modules``.

systemd starts it when the daemon first connects to its socket. It takes the daemon's orders there, and
does each by copying itself: a copy changes to a user ID of its own, gives up every right and becomes the
program in ``guest``. The daemon is handed the copy's own connection and talks to it directly.

The service runs no code of a user's, and what a device is set to never passes through it: a copy begins
with all the service has in its memory. It has one thread, as a process with more can't be copied safely.

When the daemon's connection closes, the service ends, and systemd ends all that's left of the copies. So
nothing of a user's goes on without the daemon, however either of them ended.
"""

import contextlib
import functools
import gc
import json
import logging
import os
import re
import selectors
import signal
import socket
import sys
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

from mycodo.admin.system import MODULES_DEVICE_IDS, MODULES_FIRST_ID, MODULES_SHORT_IDS
from mycodo.isolation.fence import LEAST, SHARED, Fence, FenceError, Limits, Room, clean, report
from mycodo.isolation.libraries import (
    SEAL_REFUSALS,
    LibraryError,
    SealError,
    environment_name,
    python_version,
    seal,
    serve,
)

logger = logging.getLogger("mycodo.modules")

# The first user ID for devices, and how many. After them, the ones for copies that do one thing and end.
# systemd and Debian both leave 65536 to 99999 alone, but nobody has them reserved for Mycodo.
FIRST_ID, DEVICE_IDS, SHORT_IDS = MODULES_FIRST_ID, MODULES_DEVICE_IDS, MODULES_SHORT_IDS
# Bytes of an order or an answer, and seconds the daemon has to take one
ORDER_MOST, SEND_TIMEOUT = 65536, 10.0
# Seconds between two looks at whether a group has ended, at first and later, and the most that cleaning
# up can take
LOOK, SELDOM, CLEAN_MOST = 0.005, 0.25, 60.0
# Seconds for looking at every file of an environment that was built, and comparing with the one before
SEAL_MOST = 600.0
# An environment has a user ID like a device, under its name with this before it: no device's ID has a /
ENVIRONMENT = "environment/"
# What a copy that installs libraries is kept to: a compiler takes more than a module, and a library can
# be larger than anything a module writes
BUILD = Limits(processes=512, memory=4 * 2**30, file=4 * 2**30)
_KEY = re.compile("[0-9A-Za-z_-]{1,64}")
_SIGNALS = {
    signal.SIGSEGV: "a segmentation fault",
    signal.SIGBUS: "a bus error",
    signal.SIGILL: "an instruction this processor doesn't have",
    signal.SIGABRT: "an abort of a library",
    signal.SIGFPE: "an arithmetic error of a library",
    signal.SIGKILL: "the system, which may have run out of memory",
}


class Refused(Exception):
    """An order that can't be done, with why."""


@dataclass(frozen=True)
class Watch:
    """How the service looks at what devices have written to disk. Each has its own limits (``Limits``)."""

    # Seconds between two looks at how full the folders are that everyone can write in. A device's share is
    # counted when they hold more than it may have, and then again when they've grown by enough for it to be
    # past that.
    every: float = 2.0
    # Seconds between two looks at the devices' own folders. One is counted when the disk has lost enough room
    # since its last count for it to be past its limit, and every ``seldom`` seconds anyway.
    folders: float = 10.0
    seldom: float = 300.0
    # Seconds a count can take, and the one before a device starts: nothing of it runs then, and a folder
    # with many small files takes long to go through on a slow card that many devices are read from at once.
    # Less than the daemon waits for an answer.
    most: float = 10.0
    before: float = 25.0
    # Bytes of the disk that are kept free for Mycodo and its measurements, and the number of files it can
    # still take. With less, every folder is counted at each look (less often once no device is found
    # writing), and of the devices that write this many bytes a second or more, the one that writes most is
    # ended.
    keep_free: int = 500 * 1024 * 1024
    keep_files: int = 10_000
    writing: int = 100 * 1024
    # Seconds over which a nearly full disk is seen to lose room that fast. When it has twice in a row, with
    # no device seen writing, one is ended that has a process nobody can look at.
    unseen: float = 60.0
    # Bytes that are next to no room: with less free (or a tenth of ``keep_files``), such a device is ended
    # without waiting to see more room lost. Mycodo can't store anything by then.
    brim: int = 50 * 1024 * 1024
    # Bytes a device that's started to remove what it doesn't need can have more than it had: starting writes
    # a little
    more: int = 1024 * 1024


@dataclass
class Copy:
    """One copy of the service, which runs one module."""

    number: int
    uid: int
    # The device it's for. None: it does one thing and ends.
    key: str | None
    folder: Path
    # The order that asked for it
    order: int
    pid: int = 0
    # Its process, to be told when it ends
    handle: int = -1
    ended_at: float = 0.0
    # The daemon said to end it, and the orders to answer once it's gone
    told_to: bool = False
    waiting: list[int] = field(default_factory=list)
    limits: Limits = field(default_factory=Limits)
    # Why the service ended it, when it did
    why: str = ""
    # Bytes in its folder at the last count, when that was, and the room the disk had then. The first count
    # is before it starts.
    folder_bytes: int = 0
    counted_at: float = 0.0
    free_then: Room | None = None
    # How often it was counted, and how often in a row it hadn't grown
    counts: int = 1
    quiet: int = 0
    # How fast it writes: how much more it had at the last count than at an earlier one, and the seconds
    # between the two. Not less than half the time between two looks: one file in a moment is no speed.
    grew: int = 0
    grew_in: float = 0.0
    earlier_bytes: int = 0
    earlier_at: float = 0.0
    # From when on its speed was last measured. 0: not yet.
    speed_since: float = 0.0
    # The most its folder may have, when that isn't its limit: see ``Past``
    allowed: int | None = None
    # The same for the folders everyone can write in: its own bytes there, when, and what all had there then
    shared_bytes: int | None = None
    shared_at: float = 0.0
    used_then: int = 0
    # A count is under way, and how many in a row gave nothing
    counting: bool = False
    uncounted: int = 0
    # One of its processes couldn't be looked at when it was last counted: what that has open isn't counted
    hidden: bool = False
    # The environment that has its libraries
    environment: str | None = None
    # It installs libraries, and the environment it builds when it does
    installs: bool = False
    builds: str | None = None

    @property
    def name(self) -> str:
        return f"copy-{self.number}"

    @property
    def turn(self) -> str | None:
        """What orders wait their turn for: the device, or the environment it builds."""
        return self.key if self.builds is None else ENVIRONMENT + self.builds


@dataclass
class Cleaning:
    """Removing what an ID left, by a copy that has that ID. The ID isn't used before it's done."""

    uid: int
    pid: int
    handle: int
    ends: float
    folder: Path | None
    then: Callable[[bool], None]
    # What ``then`` is told is whether the copy said it's done, and not whether the folder is gone
    says: bool = False
    # What the copy ended with, once it has
    code: int = 0


@dataclass
class Counting:
    """Counting what a device has written, by a copy that has its ID: it tells on a pipe."""

    name: str
    pid: int
    handle: int
    result: int
    ends: float
    then: "Callable[[Found | None], None]"


@dataclass(frozen=True)
class Found:
    """What a count found."""

    # Bytes in the device's folder, and how many files and folders that is. None: it wasn't counted.
    folder: int | None
    files: int
    # Bytes of its own in the folders everyone can write in
    shared: int
    # One of its processes couldn't be looked at
    hidden: bool


@dataclass
class Brim:
    """A disk with next to no room left: see ``Host._end_one_at_the_brim``."""

    # From when on every device's speed has to have been measured
    since: float
    # The room there was when one was ended for it, until it's seen whether that gave any
    ended: Room | None = None
    # The room after an ending that gave some, or of a device that was seen writing: nobody else is ended
    # while there isn't less
    hold: Room | None = None


@dataclass
class Past:
    """A device that had more in its folder than it may when it was started, or that was ended for writing the
    most when the disk was nearly full. It's started to remove what it doesn't need: it's ended as soon as it
    has more than it had, and from then on isn't started while it has."""

    # What its folder held when it was first started so. None: not yet.
    held: int | None = None
    # For the disk, which holds while that's nearly full
    disk: bool = False


class Ids:
    """Which device has which user ID: always the same one, as what it has written belongs to it."""

    def __init__(self, file: Path, fence: Fence, first: int = FIRST_ID) -> None:
        self._file, self._fence, self._first = file, fence, first
        self._devices: dict[str, int] = {}
        # Given to a device, but not saved before nothing of another's is left in its folder
        self._new: dict[str, int] = {}
        # Those whose folder couldn't be emptied
        self._unusable: set[int] = set()
        # Copies that do one thing and end have these, one after the other
        self._short = deque(range(first + DEVICE_IDS, first + DEVICE_IDS + SHORT_IDS))
        # Why the list can't be used. No device is started then: with a new list each would get another's ID.
        self._unreadable = ""
        try:
            kept = json.loads(file.read_text(encoding="ascii"))
            self._devices = {str(key): int(uid) for key, uid in kept.items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as error:
            self._unreadable = f"The list of the devices' user IDs, {file}, can't be read: {error}"
            logger.error("%s", self._unreadable)

    def of(self, key: str) -> tuple[int, bool]:
        """The ID a device has, or gets now, and whether it's new: then ``keep`` it once its folder is empty."""
        if self._unreadable:
            raise Refused(self._unreadable)
        if key in self._devices:
            uid = self._devices[key]
            if not self._fence.is_free(uid):
                raise Refused(f"A user or group of the system has the ID {uid}, which Mycodo gave to this device")
            return uid, False
        if key not in self._new:
            taken = {*self._devices.values(), *self._new.values(), *self._unusable}
            free = (uid for uid in range(self._first, self._first + DEVICE_IDS) if uid not in taken)
            uid = next(filter(self._fence.is_free, free), 0)
            if not uid:
                raise Refused("There's no free user ID for another device")
            self._new[key] = uid
        return self._new[key], True

    def keep(self, key: str) -> None:
        """Nothing of another's is left where a new ID can read it: from now on it's this device's."""
        self._save({**self._devices, key: self._new[key]})
        del self._new[key]

    def give_up(self, key: str) -> None:
        """A new ID can't be used. The device gets another the next time."""
        self._unusable.add(self._new.pop(key))

    def forget(self, key: str) -> None:
        self._new.pop(key, None)
        if key in self._devices:
            self._save({other: uid for other, uid in self._devices.items() if other != key})

    def known(self, key: str) -> int | None:
        return self._devices.get(key)

    def devices(self) -> list[str]:
        return [key for key in self._devices if not key.startswith(ENVIRONMENT)]

    def environments(self) -> list[str]:
        return [key.removeprefix(ENVIRONMENT) for key in self._devices if key.startswith(ENVIRONMENT)]

    def take_short(self) -> int:
        """An ID for a copy that does one thing. Not a device's, which can be among these when the first ID was
        another before."""
        for _ in range(len(self._short)):
            uid = self._short.popleft()
            if uid not in self._devices.values() and self._fence.is_free(uid):
                return uid
            self._short.append(uid)
        raise Refused("Too many of these are running")

    def give_back(self, uid: int) -> None:
        """The one that was used longest ago is the next."""
        self._short.append(uid)

    def _save(self, devices: dict[str, int]) -> None:
        # Beside it, then renamed: half of it would give one device another's ID
        beside = self._file.with_suffix(".new")
        with beside.open("w", encoding="ascii") as file:
            json.dump(devices, file)
            file.flush()
            os.fsync(file.fileno())
        beside.replace(self._file)
        # And the new name too, or a power cut brings the old list back
        folder = os.open(self._file.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
        self._devices = devices


class Host:
    """The service, for as long as the daemon is connected."""

    def __init__(
        self,
        orders: socket.socket,
        state: Path,
        fence: Fence,
        guest: Callable[[socket.socket, Path | None], NoReturn],
        first_id: int = FIRST_ID,
        watch: Watch | None = None,
        shared: tuple[Path, ...] = SHARED,
        uv: Path | None = None,
    ) -> None:
        """
        :param orders: the daemon's connection
        :param state: the service's folder, which has one for each device
        :param guest: what a copy does with its connection, and the environment that has its libraries. It
            never returns.
        :param uv: the program that installs libraries
        """
        self._orders, self._state, self._fence, self._guest = orders, state, fence, guest
        self._uv = uv
        self._orders.settimeout(SEND_TIMEOUT)
        for name in ("devices", "short", "environments"):
            # Whoever knows a folder's name can go through these, and nobody can list them
            (state / name).mkdir(mode=0o711, exist_ok=True)
            (state / name).chmod(0o711)
        self._ids = Ids(state / "ids.json", fence, first_id)
        self._events = selectors.DefaultSelector()
        self._events.register(orders, selectors.EVENT_READ, self._order)
        self._copies: dict[int, Copy] = {}
        self._number = 0
        # The order each device was last started by. It's gone once it was ended or deleted, or ended by itself.
        # A start that waited looks here when its turn comes: what was asked for since may have overtaken it.
        self._wanted: dict[str, int] = {}
        # The environment a start asked for, by the order's number, until the order is answered
        self._with: dict[int, str] = {}
        # Devices an order is working on: one at a time, until nothing of its last copy is left
        self._busy: set[str] = set()
        self._cleaning: list[Cleaning] = []
        # What devices have written to disk: how it's looked at, where everyone can write, the counts under
        # way, and when the next looks are due
        self._watch, self._shared = watch or Watch(), shared
        self._counting: list[Counting] = []
        self._look_at = self._folders_at = 0.0
        # Devices that are started only to remove what they don't need
        self._past: dict[str, Past] = {}
        # Whether the disk was nearly full at the last look, at how many of the folders' turns in a row no
        # device was found writing, and whether one was since the last
        self._nearly_full, self._quiet, self._wrote = False, 0, False
        # The room a nearly full disk had, and when: from when on it's seen whether it gets fuller. And the
        # same from when it began to, while it goes on.
        self._losing: tuple[Room, float] | None = None
        self._lost_from: tuple[Room, float] | None = None
        # While the disk has next to no room left
        self._brim: Brim | None = None
        # The orders that wait for that
        self._later: dict[str, deque[Callable[[], None]]] = {}
        # Copies whose process has ended, until all it started has too
        self._ending: list[Copy] = []
        self._over = False

    def serve(self) -> None:
        """Do what the daemon orders until its connection closes."""
        while not self._over:
            for key, _ in self._events.select(self._wait()):
                key.data()
            self._look()
        for copy in self._copies.values():
            self._fence.end(copy.name)

    def _wait(self) -> float | None:
        """Seconds until there's something to look at that nothing tells of."""
        if self._ending:
            # One that doesn't end at once waits for something in the kernel
            return LOOK if time.monotonic() - self._ending[-1].ended_at < 1 else SELDOM
        if self._cleaning or self._counting:
            return SELDOM
        return max(0.0, self._look_at - time.monotonic()) if self._devices() or self._installing() else None

    # Orders

    def _order(self) -> None:
        try:
            said = self._orders.recv(ORDER_MOST)
        except TimeoutError:
            return
        except OSError:
            said = b""
        if not said:
            self._over = True
            return
        try:
            order = json.loads(said)
            number = int(order["id"])
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            logger.error("An order without a number: %s: %s", type(error).__name__, error)
            return
        orders = {
            "start": self._start,
            "end": self._end,
            "forget": self._forget,
            "only": self._only,
            "build": self._build,
            "seal": self._seal,
            "about": self._about,
        }
        try:
            if order.get("do") not in orders:
                raise Refused(f"There's no order {order.get('do')}")
            orders[order["do"]](number, order)
        except (Refused, FenceError, LibraryError) as error:
            self._answer(number, refused=str(error))
        except OSError as error:
            self._answer(number, refused=f"The service couldn't do it: {error}")
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            # A mistake in one order isn't the end of every other device's
            self._answer(number, refused=f"That order makes no sense: {type(error).__name__}: {error}")

    def _answer(self, number: int | None, handed: socket.socket | None = None, **said: Any) -> None:
        if number is None:
            # Nobody asked for it by itself
            if "refused" in said:
                logger.error("%s", said["refused"])
            return
        self._with.pop(number, None)
        self._tell({"id": number, **said}, handed)

    def _tell(self, message: Mapping[str, Any], handed: socket.socket | None = None) -> None:
        packed = json.dumps(message).encode("ascii")
        try:
            if handed is None:
                self._orders.send(packed)
            else:
                socket.send_fds(self._orders, [packed], [handed.fileno()])
        except OSError:
            # Gone, or it doesn't take anything any more: either way there's no daemon to work for
            self._over = True

    def _start(self, number: int, order: Mapping[str, Any]) -> None:
        """Start a copy: for a device when there's a key, else one that does one thing and ends."""
        limits = Limits(**{name: int(value) for name, value in order.get("limits", {}).items()})
        if order.get("environment") is not None:
            # Looked at now, and again when the copy is made: it can be removed while this waits its turn
            self._ready(environment_name(order["environment"]))
            self._with[number] = order["environment"]
        if order.get("key") is None:
            uid = self._ids.take_short()
            finds = bool(order.get("libraries"))
            self._try(
                number,
                lambda: self._start_short(number, uid, BUILD if finds else limits, finds),
                lambda: self._ids.give_back(uid),
            )
            return
        key = _checked(order["key"])
        if key in self._wanted:
            raise Refused("It's running already, or about to")
        self._wanted[key] = number
        self._in_turn(key, number, lambda: self._start_device(number, key, limits))

    def _start_short(self, number: int, uid: int, limits: Limits, finds: bool = False) -> None:
        """
        :param finds: it finds the versions of libraries that fit together, and runs no module
        """
        folder = self._state / "short" / str(uid)

        def begin(clean: bool) -> None:
            if not clean:
                raise Refused(f"What was left in {folder} can't be removed")
            self._begin(number, None, uid, folder, limits, installs=finds)

        self._when_empty(uid, folder, number, begin, lambda: self._ids.give_back(uid))

    def _start_device(self, number: int, key: str, limits: Limits) -> None:
        self._still_wanted(key, number)
        uid, new = self._ids.of(key)
        folder = self._state / "devices" / str(uid)
        if not new:
            self._count_and_begin(number, key, uid, folder, limits)
            return

        def begin(clean: bool) -> None:
            if not clean:
                self._ids.give_up(key)
                raise Refused(f"What another device left in {folder} can't be removed")
            self._still_wanted(key, number)
            self._ids.keep(key)
            self._begin(number, key, uid, folder, limits)

        self._when_empty(uid, folder, number, begin, lambda: self._not_started(key, number))

    def _still_wanted(self, key: str, number: int) -> None:
        if self._wanted.get(key) != number:
            raise Refused("It was ended or deleted before it could start")

    def _not_started(self, key: str, number: int) -> None:
        if self._wanted.get(key) == number:
            del self._wanted[key]
        self._free(key)

    def _begin(
        self,
        number: int,
        key: str | None,
        uid: int,
        folder: Path,
        limits: Limits,
        held: int = 0,
        free: Room | None = None,
        allowed: int | None = None,
        installs: bool = False,
        builds: str | None = None,
    ) -> None:
        """Copy the service for a device, or for one thing. Nothing else has the ID.

        :param held: bytes its folder has, counted just now. A new one has none.
        :param free: the room the disk had then
        :param allowed: the most its folder may have when that isn't its limit: see ``Past``
        :param installs: it installs libraries, and runs no module
        :param builds: the environment it builds, in ``folder``
        """
        environment = self._with.get(number)
        libraries = None if environment is None else self._ready(environment)
        if not folder.exists():
            self._fence.make_folder(folder, uid)
        self._number += 1
        if free is None:
            free = self._room()[0]
        copy = Copy(self._number, uid, key, folder, number, limits=limits)
        copy.folder_bytes, copy.counted_at, copy.free_then, copy.allowed = held, time.monotonic(), free, allowed
        copy.earlier_bytes, copy.earlier_at = held, copy.counted_at
        copy.environment, copy.installs, copy.builds = environment, installs, builds
        ours, theirs = socket.socketpair()
        with ours, theirs:
            if installs:
                # What a library runs while it's installed can't look at the program that installs it
                venv = None if builds is None else folder / "venv"
                copy.pid, copy.handle = self._copy(
                    copy.name, uid, limits, lambda: self._be_a_builder(theirs, folder, venv)
                )
            else:
                copy.pid, copy.handle = self._copy(
                    copy.name, uid, limits, lambda: self._be_a_guest(theirs, folder, libraries), looked_at=True
                )
            self._events.register(copy.handle, selectors.EVENT_READ, lambda: self._ended(copy))
            self._copies[copy.number] = copy
            self._answer(number, handed=ours, copy=copy.number, uid=uid)

    def _end(self, number: int, order: Mapping[str, Any]) -> None:
        """End a copy, and answer when nothing of it runs any more."""
        copy = self._copies.get(int(order["copy"]))
        if copy is None:
            self._answer(number)
            return
        copy.waiting.append(number)
        self._tell_to_end(copy)

    def _tell_to_end(self, copy: Copy) -> None:
        copy.told_to = True
        self._no_longer_wanted(copy)
        self._fence.end(copy.name)

    def _no_longer_wanted(self, copy: Copy) -> None:
        # Not a start that was asked for since, which waits for this copy to be gone
        if copy.turn is not None and self._wanted.get(copy.turn) == copy.order:
            del self._wanted[copy.turn]

    def _forget(self, number: int, order: Mapping[str, Any]) -> None:
        if "environment" in order:
            self._remove(environment_name(order["environment"]), number)
        else:
            self._delete(_checked(order["key"]), number)

    def _only(self, number: int, order: Mapping[str, Any]) -> None:
        """The devices there are, and the environments. What was deleted when the service didn't run is
        forgotten now."""
        there = {_checked(key) for key in order["keys"]}
        for key in self._ids.devices():
            if key not in there:
                self._delete(key, None)
        if "environments" in order:
            kept = {environment_name(name) for name in order["environments"]}
            for name in self._ids.environments():
                if name not in kept:
                    self._remove(name, None)
        self._answer(number)

    def _delete(self, key: str, number: int | None) -> None:
        """A device was deleted: end what runs of it, remove what it wrote, and give its ID back. A start that
        waits isn't wanted any more."""
        self._wanted.pop(key, None)
        for copy in self._copies.values():
            if copy.key == key:
                self._tell_to_end(copy)
        self._in_turn(key, number, lambda: self._delete_now(key, number))

    def _delete_now(self, key: str, number: int | None) -> None:
        uid = self._ids.known(key)
        folder = self._state / "devices" / str(uid)

        def deleted(clean: bool) -> None:
            if not clean:
                # Its ID isn't given to another while something of it is left
                raise Refused(f"What it wrote in {folder} can't be removed")
            self._ids.forget(key)
            self._past.pop(key, None)
            self._answer(number)
            self._free(key)

        if uid is None:
            deleted(True)
        else:
            self._when_empty(uid, folder, number, deleted, lambda: self._free(key))

    # Environments

    def _marker(self, name: str) -> Path:
        """The file that says an environment is built and sealed, with the Python it's for. It's the service's
        own: nothing that was run while libraries were installed can make one."""
        return self._state / "environments" / f"{name}.ready"

    def _ready(self, name: str) -> Path:
        """Where an environment is, when modules can be started with it."""
        try:
            built_for = self._marker(name).read_text(encoding="ascii").strip()
        except FileNotFoundError:
            raise Refused(f"There's no environment {name} that's built") from None
        if built_for != python_version():
            raise Refused(f"The environment {name} is for Python {built_for}, and this is Python {python_version()}")
        return self._state / "environments" / name / "venv"

    def _about(self, number: int, order: Mapping[str, Any]) -> None:
        """What the daemon has to know to decide about libraries."""
        ready = []
        for name in self._ids.environments():
            with contextlib.suppress(Refused, OSError):
                self._ready(name)
                ready.append(name)
        self._answer(
            number,
            python=python_version(),
            uv=self._uv is not None and self._uv.is_file(),
            environments=sorted(ready),
        )

    def _build(self, number: int, order: Mapping[str, Any]) -> None:
        """Start the copy that builds an environment, with a user ID that only this environment ever has. The
        daemon tells the copy which libraries, and orders the seal when it's done."""
        name = environment_name(order["environment"])
        key = ENVIRONMENT + name
        if key in self._wanted:
            raise Refused(f"The environment {name} is being built already")
        self._wanted[key] = number
        self._in_turn(key, number, lambda: self._build_now(number, name))

    def _build_now(self, number: int, name: str) -> None:
        key = ENVIRONMENT + name
        self._still_wanted(key, number)
        folder = self._state / "environments" / name
        if self._marker(name).exists():
            if self._ids.known(key) is not None and folder.exists():
                raise Refused(f"There's an environment {name} already, and one that's built is never changed")
            # Left over from one that's gone
            self._marker(name).unlink()
        uid, new = self._ids.of(key)

        def begin(clean: bool) -> None:
            if not clean:
                if new:
                    self._ids.give_up(key)
                raise Refused(f"What was left in {folder} can't be removed")
            self._still_wanted(key, number)
            if new:
                self._ids.keep(key)
            self._begin(number, None, uid, folder, BUILD, installs=True, builds=name)

        self._when_empty(uid, folder, number, begin, lambda: self._not_started(key, number))

    def _seal(self, number: int, order: Mapping[str, Any]) -> None:
        """An environment is built: end what's left of the copy that built it, and make it one that modules
        can be started with."""
        name = environment_name(order["environment"])
        like = environment_name(order["like"]) if order.get("like") is not None else None
        self._end_the_build(name)
        self._in_turn(ENVIRONMENT + name, number, lambda: self._seal_now(number, name, like))

    def _end_the_build(self, name: str) -> None:
        self._wanted.pop(ENVIRONMENT + name, None)
        for copy in self._copies.values():
            if copy.builds == name:
                self._tell_to_end(copy)

    def _seal_now(self, number: int, name: str, like: str | None = None) -> None:
        key = ENVIRONMENT + name
        uid, folder = self._ids.known(key), self._state / "environments" / name
        if uid is None or not folder.exists():
            raise Refused(f"There's no environment {name} to make ready")
        # One that modules run with: what it has is what the new one has to have of the same libraries
        before = self._ready(like) if like is not None else None
        helper: list[Cleaning] = []

        def sealed(worked: bool) -> None:
            if not worked:
                why = SEAL_REFUSALS.get(helper[0].code if helper else 0, "see the service's log")
                raise Refused(f"What was installed can't be used: {why}")
            _write_whole(self._marker(name), python_version())
            self._answer(number)
            self._free(key)

        if self._marker(name).exists():
            sealed(True)
            return
        # Nothing else runs with its ID now: the copy that built it is gone, with all it started

        def do() -> None:
            try:
                seal(folder, before)
            except SealError as error:
                # To the service's log, with the file it's about
                print(f"The environment {name} isn't made ready: {error}", file=sys.stderr, flush=True)
                os._exit(error.code)
            os._exit(0)

        helper.append(
            self._help(
                uid,
                do,
                None,
                lambda worked: self._try(number, lambda: sealed(worked), lambda: self._free(key)),
                says=True,
                most=SEAL_MOST,
            )
        )

    def _remove(self, name: str, number: int | None) -> None:
        """An environment isn't needed any more. Not while a module runs with it."""
        self._in_use(name)
        self._end_the_build(name)
        self._in_turn(ENVIRONMENT + name, number, lambda: self._remove_now(name, number))

    def _in_use(self, name: str) -> None:
        if any(copy.environment == name for copy in self._copies.values()):
            raise Refused(f"A module still runs with the environment {name}")

    def _remove_now(self, name: str, number: int | None) -> None:
        key = ENVIRONMENT + name
        self._in_use(name)
        uid, folder = self._ids.known(key), self._state / "environments" / name
        # From here on no module is started with it
        self._marker(name).unlink(missing_ok=True)

        def removed(clean: bool) -> None:
            if not clean:
                raise Refused(f"What's in {folder} can't be removed")
            self._ids.forget(key)
            self._answer(number)
            self._free(key)

        if uid is None:
            removed(True)
        else:
            self._when_empty(uid, folder, number, removed, lambda: self._free(key))

    def _installing(self) -> list[Copy]:
        """The copies that install libraries, and that nobody has said to end."""
        return [
            copy
            for copy in self._copies.values()
            if copy.installs and not copy.ended_at and not copy.told_to and not copy.why
        ]

    def _look_at_those_that_install(self) -> None:
        """Libraries aren't installed on a disk that's nearly full: what they need is known only afterwards,
        and nothing is easier to do again."""
        installing = self._installing()
        if not installing:
            return
        free, nearly_full = self._room()
        if nearly_full and free is not None:
            for copy in installing:
                self._end_for(
                    copy,
                    f"The disk is nearly full ({_mb(free.bytes)} free, and it can take {free.files} more files), "
                    f"so libraries aren't installed now: {_mb(self._watch.keep_free)} are kept free",
                )

    # One order at a time for a device

    def _in_turn(self, key: str, number: int | None, do: Callable[[], None]) -> None:
        """Do something for a device: at once, or after what's under way for it. ``do`` finds out what's so
        only then: it can have changed while it waited."""

        def turn() -> None:
            self._try(number, do, lambda: self._not_started(key, number) if number is not None else self._free(key))

        if key in self._busy:
            self._later.setdefault(key, deque()).append(turn)
        else:
            self._busy.add(key)
            turn()

    def _free(self, key: str) -> None:
        """Nothing is under way for a device any more: what waited for that is next."""
        waiting = self._later.get(key)
        if not waiting:
            self._busy.discard(key)
            return
        do = waiting.popleft()
        if not waiting:
            del self._later[key]
        do()

    def _try(self, number: int | None, do: Callable[[], None], failed: Callable[[], None]) -> None:
        """Do something, and say so when it can't be done."""
        try:
            do()
        except (Refused, FenceError, OSError) as error:
            self._answer(number, refused=str(error))
            failed()

    def _when_empty(
        self, uid: int, folder: Path, number: int | None, do: Callable[[bool], None], failed: Callable[[], None]
    ) -> None:
        """Remove a folder with what's in it, and then do something, told whether it's gone."""
        if folder.exists():
            self._clean(uid, folder, lambda clean: self._try(number, lambda: do(clean), failed))
        else:
            do(True)

    # Copies

    def _copy(
        self, name: str, uid: int, limits: Limits, do: Callable[[], None], looked_at: bool = False
    ) -> tuple[int, int]:
        """Copy this process, and have the copy do something as another user. Returns its process ID, and a file
        descriptor that tells when it ends.

        :param looked_at: see ``Fence.become``
        """
        ready, go = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(go)
                # Not before it's in its group: all it starts has to be in it too
                if os.read(ready, 1) == b"1":
                    os.setsid()
                    os.umask(0o077)
                    self._fence.become(uid, limits, looked_at)
                    do()
            except BaseException as error:
                logger.error("A copy couldn't start: %s: %s", type(error).__name__, error)
            finally:
                os._exit(70)
        os.close(ready)
        handle = -1
        try:
            handle = os.pidfd_open(pid)
            self._fence.enclose(name, pid, limits)
            os.write(go, b"1")
            os.close(go)
        except OSError as error:
            # It isn't told to go on, and ends
            os.close(go)
            os.waitpid(pid, 0)
            if handle >= 0:
                os.close(handle)
            raise FenceError(f"A process can't be given a group of its own: {error}") from None
        return pid, handle

    # What devices write to disk

    def _devices(self) -> list[Copy]:
        """The devices' copies that run, and that nobody has said to end."""
        return [
            copy
            for copy in self._copies.values()
            if copy.key is not None and not copy.ended_at and not copy.told_to and not copy.why
        ]

    def _room(self) -> tuple[Room | None, bool]:
        """The room the disk has that the devices' folders are on, and whether that's too little."""
        free = self._fence.free(self._state)
        watch = self._watch
        return free, free is not None and (free.bytes < watch.keep_free or free.files < watch.keep_files)

    def _look_at_the_disk(self) -> None:
        """Count what devices have written, where one could be past a limit: none is counted for nothing."""
        devices = self._devices()
        if not devices:
            return
        watch = self._watch
        now = time.monotonic()
        used = self._fence.used(self._shared)
        free, nearly_full = self._room()
        # The devices' own folders have their turn less often. Half a look early: looks aren't on the dot.
        folders = now >= self._folders_at or (nearly_full and not self._nearly_full)
        wait = watch.folders
        ended = False
        if nearly_full and free is not None:
            if free.bytes >= watch.brim and free.files >= watch.keep_files // 10:
                self._brim = None
            elif self._brim is None:
                # Next to no room: every device is counted now, and again at the next look
                self._brim = Brim(now)
                folders = self._wrote = True
            if self._end_the_one_that_writes_most(devices, free):
                ended = True
                if self._brim is not None:
                    # That one was seen filling it: no other is ended for it unless more room is lost
                    self._brim = Brim(now, hold=free)
            else:
                at_the_brim = self._brim is not None and self._end_one_at_the_brim(self._brim, devices, free, now)
                ended = at_the_brim or self._end_one_that_hides(devices, free, now)
            if ended:
                # Whether the disk still gets fuller without that one is seen from here on: the next has as
                # long again
                self._wrote, self._losing, self._lost_from = True, (free, now), None
            if folders:
                # Every look while one is found writing. Less and less often while none is: then something
                # else has filled the disk, which can stay so for days.
                self._quiet = 0 if self._wrote else min(self._quiet + 1, 8)
                self._wrote = False
                wait = min(watch.every * 2**self._quiet, 3 * watch.folders)
        else:
            self._quiet, self._wrote, self._losing, self._lost_from, self._brim = 0, False, None, None, None
        self._nearly_full = nearly_full
        if folders:
            self._folders_at = now + wait - watch.every / 2
        if ended:
            # How fast the others write is measured anew, from the next look on
            self._quiet, self._folders_at = 0, 0.0
        for copy in devices:
            if copy.counting or copy.why:
                continue
            if copy.uncounted:
                # A count that gave nothing is made again at once: the next that doesn't is the device's end
                folder = True
            elif copy.allowed is not None:
                # It's there to remove. Looked at often, and less often while it doesn't write.
                folder = now - copy.counted_at >= min(watch.every * 2**copy.quiet, watch.folders) - watch.every / 2
            else:
                folder = folders and (nearly_full or self._could_be_past(copy, now, free))
            if nearly_full and copy.counts < 2:
                # One that has just started doesn't wait for its turn: how fast it writes takes two counts
                folder = True
            if folder or self._share_could_be_past(copy, now, used):
                self._count_running(copy, folder, free, used)

    def _share_could_be_past(self, copy: Copy, now: float, used: int) -> bool:
        """Whether a device can have more than its share of the folders everyone can write in: not while all
        have less there together, and after a count only once that has grown by enough."""
        if used <= copy.limits.shared:
            return False
        if copy.shared_bytes is None or now - copy.shared_at >= self._watch.seldom:
            return True
        return used - copy.used_then >= (copy.limits.shared - copy.shared_bytes) / 2

    def _could_be_past(self, copy: Copy, now: float, free: Room | None) -> bool:
        """Whether a device's folder can have grown past its limit since it was counted: only by as much as
        the disk has lost room. Other things free room meanwhile, so it's counted now and then anyway."""
        if now - copy.counted_at >= self._watch.seldom:
            return True
        if free is None or copy.free_then is None:
            return True
        # A file without content takes no room but one of the disk's file numbers, and counts as LEAST
        lost = max(copy.free_then.bytes - free.bytes, (copy.free_then.files - free.files) * LEAST)
        return lost >= (copy.limits.folder - copy.folder_bytes) / 2

    def _how_full(self, free: Room) -> str:
        watch = self._watch
        if free.bytes < watch.keep_free:
            return f"{_mb(free.bytes)} are free, and {_mb(watch.keep_free)} are kept free for Mycodo"
        return f"it can take {free.files} more files, and room for {watch.keep_files} is kept for Mycodo"

    def _end_one_that_hides(self, devices: list[Copy], free: Room, now: float) -> bool:
        """The disk is nearly full. If it has gone on losing room for a while, and no device is seen writing,
        one with a process that can't be looked at may be: what that has open isn't counted, and goes with it.
        Returns whether one was ended.

        Not for what's lost at one time, which a database does all the time: the room is looked at over
        ``Watch.unseen`` seconds, and has to be less by enough twice in a row. And not before every device was
        found not to be writing in that same while: how fast one writes takes two counts."""
        watch = self._watch
        if self._losing is None:
            self._losing = (free, now)
        then, since = self._losing
        if now - since < watch.unseen:
            return False
        self._losing = (free, now)
        lost = max(then.bytes - free.bytes, (then.files - free.files) * LEAST)
        if lost / (now - since) < watch.writing:
            # It isn't getting fuller
            self._lost_from = None
            return False
        if self._lost_from is None:
            # Once: it can have been all at one time
            self._lost_from = (then, since)
            return False
        first_room, began = self._lost_from
        hiding = [copy for copy in devices if copy.hidden]
        if not hiding or any(copy.speed_since < began for copy in devices):
            return False
        lost = max(first_room.bytes - free.bytes, (first_room.files - free.files) * LEAST)
        self._end_the_first_that_hides(
            hiding,
            f"The disk is nearly full ({self._how_full(free)}) and has lost {_mb(lost)} more in "
            f"{now - began:.0f} seconds, while no module is seen writing.",
        )
        return True

    def _end_one_at_the_brim(self, brim: Brim, devices: list[Copy], free: Room, now: float) -> bool:
        """The disk has next to no room left, which one that writes fast and unseen brings about sooner than
        it can be seen to go on losing room: with nothing left there's nothing to lose. So one with a process
        that can't be looked at is ended as soon as every device was found not to be writing, and the next
        after as long again if that gave no room. Returns whether one was ended."""
        hiding = [copy for copy in devices if copy.hidden]
        if not hiding or any(copy.speed_since < brim.since for copy in devices):
            return False
        if brim.ended is not None:
            gained = max(free.bytes - brim.ended.bytes, (free.files - brim.ended.files) * LEAST)
            if gained > self._watch.more:
                # It was that one
                brim.hold = free
            brim.ended = None
        if brim.hold is not None:
            lost = max(brim.hold.bytes - free.bytes, (brim.hold.files - free.files) * LEAST)
            if lost <= self._watch.more:
                return False
            brim.hold = None
        self._end_the_first_that_hides(
            hiding,
            f"The disk has next to no room left ({_mb(free.bytes)} free, and it can take {free.files} more "
            "files), and no module is seen writing.",
        )
        brim.since, brim.ended = now, free
        return True

    def _end_the_first_that_hides(self, hiding: list[Copy], why: str) -> None:
        first = min(hiding, key=lambda copy: copy.number)
        if first.key is not None:
            self._past.setdefault(first.key, Past()).disk = True
        self._end_for(
            first,
            f"{why} One of this module's processes can't be looked at, so what it has open can't be counted, "
            "and it was ended for that. A program does that to itself with prctl(PR_SET_DUMPABLE, 0), as "
            "gpg-agent and ssh-agent do.",
        )

    def _end_the_one_that_writes_most(self, devices: list[Copy], free: Room) -> bool:
        """The disk is nearly full. Of the devices that are writing now, the one that writes most is ended. If
        it's something else that fills the disk, none is. Returns whether one was found writing."""
        watch = self._watch
        writing = [
            copy
            for copy in devices
            if 0 < copy.grew_in <= 4 * watch.folders and copy.grew / copy.grew_in >= watch.writing
        ]
        if writing:
            most = max(writing, key=lambda copy: copy.grew / copy.grew_in)
            if most.key is not None:
                # Started again, it's there to remove
                self._past.setdefault(most.key, Past()).disk = True
            self._end_for(
                most,
                f"The disk is nearly full: {self._how_full(free)}. Of the users' modules this one was writing "
                f"the most ({_mb(most.grew)} in {most.grew_in:.0f} seconds), so it was ended.",
            )
        for copy in devices:
            # Each count is looked at once
            copy.grew, copy.grew_in = 0, 0.0
        return bool(writing)

    def _count(
        self,
        uid: int,
        folder: Path,
        own: bool,
        processes: tuple[int, ...],
        then: Callable[[Found | None], None],
        most: float | None = None,
    ) -> None:
        """Have a copy with a device's ID count what it has: the service can't look into its folders.

        :param own: whether its own folder is counted too, and not only what it has where everyone writes
        :param processes: the device's processes: what they have open that was deleted is on the disk too
        :param then: told what was found. None: nothing in time.
        :param most: seconds it can take, when not ``Watch.most``

        Raises FenceError or OSError when no copy can be made."""
        self._number += 1
        name = f"copy-{self._number}"
        result, tell = os.pipe()
        try:
            pid, handle = self._copy(name, uid, Limits(), lambda: report(tell, folder, own, self._shared, processes))
        except (FenceError, OSError):
            os.close(result)
            raise
        finally:
            os.close(tell)
        ends = time.monotonic() + (self._watch.most if most is None else most)
        counting = Counting(name, pid, handle, result, ends, then)
        self._counting.append(counting)
        self._events.register(handle, selectors.EVENT_READ, lambda: self._counted(counting))

    def _counted(self, counting: Counting) -> None:
        self._events.unregister(counting.handle)
        os.close(counting.handle)
        os.waitpid(counting.pid, 0)
        self._fence.is_empty(counting.name)
        self._counting.remove(counting)
        try:
            said = os.read(counting.result, 4096)
        except OSError:
            said = b""
        finally:
            os.close(counting.result)
        found: Found | None
        try:
            told = json.loads(said)
            folder = None if told["folder"] is None else int(told["folder"])
            found = Found(folder, int(told["files"]), int(told["shared"]), bool(told["hidden"]))
        except (ValueError, TypeError, KeyError):
            found = None
        counting.then(found)

    def _count_running(self, copy: Copy, folder: bool, free: Room | None, used: int) -> None:
        try:
            self._count(
                copy.uid,
                copy.folder,
                folder,
                self._fence.members(copy.name),
                lambda found: self._counted_running(copy, found, free, used),
            )
        except (FenceError, OSError) as error:
            logger.error("What %s has written can't be counted: %s", copy.key, error)
            return
        copy.counting = True

    def _counted_running(self, copy: Copy, found: Found | None, free: Room | None, used: int) -> None:
        copy.counting = False
        if copy.ended_at or copy.told_to or copy.why:
            return
        if found is None:
            # Once can be a system that's busy
            copy.uncounted += 1
            if copy.uncounted >= 2:
                self._end_for(
                    copy,
                    f"What it has written couldn't be counted in {self._watch.most:.0f} seconds, twice in a "
                    "row, so it can't be kept to its limits: there may be too many files",
                )
            return
        copy.uncounted = 0
        if found.hidden and not copy.hidden:
            # Programs that guard keys do that, and mean no harm. It isn't ended for it: what can be seen is
            # counted, and what can't is gone when it ends, which it does first if the disk fills unseen.
            logger.warning(
                "One of the processes of %s can't be looked at, so what that has open isn't counted", copy.key
            )
        copy.hidden = found.hidden
        now = time.monotonic()
        copy.shared_bytes, copy.shared_at, copy.used_then = found.shared, now, used
        if found.folder is not None:
            copy.quiet = 0 if found.folder > copy.folder_bytes else copy.quiet + 1
            if now - copy.earlier_at >= self._watch.every / 2:
                copy.grew, copy.grew_in = found.folder - copy.earlier_bytes, now - copy.earlier_at
                copy.speed_since = copy.earlier_at
                copy.earlier_bytes, copy.earlier_at = found.folder, now
            copy.folder_bytes, copy.counted_at, copy.free_then = found.folder, now, free
            copy.counts += 1
        if found.shared > copy.limits.shared:
            places = ", ".join(str(place) for place in self._shared)
            self._end_for(
                copy,
                f"It had {_mb(found.shared)} in the folders that all modules share ({places}), where a device "
                f"can have {_mb(copy.limits.shared)}. What it had there is removed. Its own folder has more "
                "room.",
            )
        elif found.folder is not None:
            self._keep_to_its_folder(copy, found.folder, found.files)

    def _keep_to_its_folder(self, copy: Copy, held: int, files: int) -> None:
        assert copy.key is not None
        most = copy.limits.folder
        if copy.allowed is None:
            if held > most:
                self._end_for(
                    copy,
                    f"It had {_held(held, files)}, and {_mb(most)} is the most. What's in the folder is kept: "
                    "started again, the module can remove what it doesn't need. It's ended when it writes more "
                    "instead.",
                )
            return
        past = self._past.get(copy.key)
        for_the_disk = past is not None and past.disk
        if held > copy.allowed:
            again = "It was started again to remove what it doesn't need, and wrote more"
            if held > most:
                why = f"It had {_held(held, files)}, and {_mb(most)} is the most. {again}."
            else:
                why = (
                    "The disk is nearly full, and this module was ended for writing the most. "
                    f"{again}: it had {_held(held, files)}."
                )
            self._end_for(copy, why)
        elif held <= most and not (for_the_disk and self._nearly_full):
            # It removed enough, or the disk has room again
            copy.allowed = None
            self._past.pop(copy.key, None)

    def _count_and_begin(self, number: int, key: str, uid: int, folder: Path, limits: Limits) -> None:
        """Start a device that has been there before. What's in its folder is counted first: what it wrote the
        times before counts too, whether it was ended for it or ended by itself."""
        if not folder.exists():
            self._begin(number, key, uid, folder, limits)
            return

        def counted(found: Found | None) -> None:
            self._try(
                number,
                lambda: self._begin_counted(number, key, uid, folder, limits, found),
                lambda: self._not_started(key, number),
            )

        self._count(uid, folder, True, (), counted, self._watch.before)

    def _begin_counted(
        self, number: int, key: str, uid: int, folder: Path, limits: Limits, found: Found | None
    ) -> None:
        self._still_wanted(key, number)
        if found is None or found.folder is None:
            raise Refused(
                f"What it has in {folder} couldn't be counted in {self._watch.before:.0f} seconds, so it isn't "
                "started: there may be too many files"
            )
        held, watch = found.folder, self._watch
        free, nearly_full = self._room()
        past = self._past.get(key)
        if held <= limits.folder and not (past is not None and past.disk and nearly_full):
            self._past.pop(key, None)
            self._begin(number, key, uid, folder, limits, held, free)
            return
        # It's started to remove what it doesn't need. What it had the first time is the most it can ever have
        # (and a little, as starting writes a little), so that starting it again and again adds nothing.
        if past is None:
            past = self._past[key] = Past()
        if past.held is not None and held > past.held + watch.more:
            if held > limits.folder:
                why = f"Its folder has {_held(held, found.files)}, and {_mb(limits.folder)} is the most. It"
            else:
                why = "The disk is nearly full, and this module was ended for writing the most. It"
            raise Refused(
                f"{why} was started again to remove what it doesn't need, and wrote more. So it isn't started "
                f"until there's less in {folder}" + ("." if held > limits.folder else ", or the disk has room again.")
            )
        past.held = held if past.held is None else min(past.held, held)
        self._begin(number, key, uid, folder, limits, held, free, past.held + watch.more)

    def _end_for(self, copy: Copy, why: str) -> None:
        """End a device's copy for what it did. The daemon is told why when it has ended."""
        logger.warning("%s is ended: %s", copy.key or copy.builds or copy.name, why)
        copy.why = why
        self._fence.end(copy.name)

    def _be_a_guest(self, connection: socket.socket, folder: Path, libraries: Path | None) -> None:
        self._be_on_its_own(folder)
        os.environ.update(HOME=str(folder), TMPDIR=str(folder), XDG_CACHE_HOME=str(folder / ".cache"))
        self._guest(connection, libraries)

    def _be_a_builder(self, connection: socket.socket, folder: Path, venv: Path | None) -> None:
        self._be_on_its_own(folder)
        serve(connection, self._uv, folder / "work", venv)

    @staticmethod
    def _be_on_its_own(folder: Path) -> None:
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, signal.SIG_DFL)
        kept = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL", "TZ") if name in os.environ}
        os.environ.clear()
        os.environ.update(kept)
        os.chdir(folder)

    def _ended(self, copy: Copy) -> None:
        """A copy's own process ended. All it started ends with it."""
        self._events.unregister(copy.handle)
        os.close(copy.handle)
        _, status = os.waitpid(copy.pid, 0)
        code = os.waitstatus_to_exitcode(status)
        self._fence.end(copy.name)
        copy.ended_at = time.monotonic()
        self._ending.append(copy)
        self._no_longer_wanted(copy)
        if not copy.told_to:
            self._tell({"ended": copy.number, "why": copy.why or _why(code)})

    def _look(self) -> None:
        """What was waited for: groups that are to be empty, and cleaning that takes too long."""
        for copy in list(self._ending):
            if not self._fence.is_empty(copy.name):
                continue
            self._ending.remove(copy)
            del self._copies[copy.number]
            for number in copy.waiting:
                self._answer(number)
            # A device keeps its folder. What it left where everyone can write goes, as its copy did.
            try:
                # And one that builds an environment keeps what it built
                folder = copy.folder if copy.turn is None else None
                self._clean(copy.uid, folder, functools.partial(self._gone, copy))
            except (FenceError, OSError) as error:
                logger.error("What %s left can't be removed: %s", copy.key or copy.name, error)
                self._gone(copy)
        for cleaning in self._cleaning:
            if time.monotonic() > cleaning.ends:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(cleaning.pid, signal.SIGKILL)
        for counting in self._counting:
            if time.monotonic() > counting.ends:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(counting.pid, signal.SIGKILL)
        if time.monotonic() >= self._look_at:
            self._look_at = time.monotonic() + self._watch.every
            self._look_at_those_that_install()
            self._look_at_the_disk()

    def _gone(self, copy: Copy, clean: bool = True) -> None:
        if copy.turn is None:
            self._ids.give_back(copy.uid)
        else:
            self._free(copy.turn)

    def _clean(self, uid: int, folder: Path | None, then: Callable[[bool], None]) -> None:
        """Remove what an ID left, and then its folder when one is given."""
        self._help(uid, lambda: clean(uid, folder, self._shared), folder, then)

    def _help(
        self,
        uid: int,
        do: Callable[[], None],
        folder: Path | None,
        then: Callable[[bool], None],
        says: bool = False,
        most: float = CLEAN_MOST,
    ) -> Cleaning:
        """Have a copy with an ID do what only that ID can, and then go on.

        :param says: ``do`` ends the copy itself when it's done (with 0), and ``then`` is told whether it did
        :param most: the seconds it has
        """
        self._number += 1
        name = f"copy-{self._number}"
        pid, handle = self._copy(name, uid, Limits(), do)
        cleaning = Cleaning(uid, pid, handle, time.monotonic() + most, folder, then, says)
        self._cleaning.append(cleaning)
        self._events.register(cleaning.handle, selectors.EVENT_READ, lambda: self._cleaned(cleaning, name))
        return cleaning

    def _cleaned(self, cleaning: Cleaning, name: str) -> None:
        self._events.unregister(cleaning.handle)
        os.close(cleaning.handle)
        _, status = os.waitpid(cleaning.pid, 0)
        self._fence.is_empty(name)
        self._cleaning.remove(cleaning)
        cleaning.code = os.waitstatus_to_exitcode(status)
        is_clean = not cleaning.says or cleaning.code == 0
        if cleaning.folder is not None:
            try:
                cleaning.folder.rmdir()
            except FileNotFoundError:
                pass
            except OSError as error:
                logger.error("%s can't be removed: %s", cleaning.folder, error)
                is_clean = False
        cleaning.then(is_clean)


def _write_whole(file: Path, text: str) -> None:
    """Write a small file so that it's there whole or not at all, also after a power cut."""
    beside = file.with_name(file.name + ".new")
    with beside.open("w", encoding="ascii") as written:
        written.write(text)
        written.flush()
        os.fsync(written.fileno())
    beside.replace(file)
    folder = os.open(file.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def _checked(key: Any) -> str:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise Refused("That isn't a device's ID")
    return key


def _held(size: int, files: int) -> str:
    number = "1 file or folder" if files == 1 else f"{files} files and folders"
    return f"{_mb(size)} in its folder (in {number}; each counts as {LEAST // 1024} KB at least)"


def _mb(size: int) -> str:
    return f"{size / 2**20:.1f} MB" if size < 10 * 2**20 else f"{size / 2**20:.0f} MB"


def _why(code: int) -> str:
    """Why a process ended, for the device's page."""
    if code >= 0:
        return f"Its process ended by itself (with {code})"
    with contextlib.suppress(ValueError):
        ended_by = signal.Signals(-code)
        return f"Its process was ended by {_SIGNALS.get(ended_by, ended_by.name)}"
    return f"Its process was ended by the signal {-code}"


def main() -> int:
    """Started by systemd, with the socket the daemon connects to."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    if os.environ.get("LISTEN_FDS") != "1" or "STATE_DIRECTORY" not in os.environ:
        logger.error("This is started by systemd, when Mycodo first needs it")
        return 2
    # All a module needs of Mycodo, loaded once here: a copy has it from the start
    from mycodo.isolation import guest

    fence = Fence()
    try:
        fence.prepare()
    except FenceError as error:
        logger.error("%s", error)
        return 1
    with socket.socket(fileno=3) as listening:
        orders, _ = listening.accept()
    # What's here now stays: looking for garbage would touch every page, and each copy would get its own
    gc.collect()
    gc.freeze()
    first = int(os.environ.get("MYCODO_FIRST_ID", FIRST_ID))
    # The installer puts uv beside the release's environment
    uv = Path(os.environ.get("MYCODO_UV") or Path(sys.prefix).parent / "uv")
    Host(orders, Path(os.environ["STATE_DIRECTORY"]), fence, guest.run, first, uv=uv).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
