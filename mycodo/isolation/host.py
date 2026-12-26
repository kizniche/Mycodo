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
from mycodo.isolation.fence import Fence, FenceError, Limits, clean

logger = logging.getLogger("mycodo.modules")

# The first user ID for devices, and how many. After them, the ones for copies that do one thing and end.
# systemd and Debian both leave 65536 to 99999 alone, but nobody has them reserved for Mycodo.
FIRST_ID, DEVICE_IDS, SHORT_IDS = MODULES_FIRST_ID, MODULES_DEVICE_IDS, MODULES_SHORT_IDS
# Bytes of an order or an answer, and seconds the daemon has to take one
ORDER_MOST, SEND_TIMEOUT = 65536, 10.0
# Seconds between two looks at whether a group has ended, at first and later, and the most that cleaning
# up can take
LOOK, SELDOM, CLEAN_MOST = 0.005, 0.25, 60.0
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

    @property
    def name(self) -> str:
        return f"copy-{self.number}"


@dataclass
class Cleaning:
    """Removing what an ID left, by a copy that has that ID. The ID isn't used before it's done."""

    uid: int
    pid: int
    handle: int
    ends: float
    folder: Path | None
    then: Callable[[bool], None]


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
        return list(self._devices)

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
        guest: Callable[[socket.socket], NoReturn],
        first_id: int = FIRST_ID,
    ) -> None:
        """
        :param orders: the daemon's connection
        :param state: the service's folder, which has one for each device
        :param guest: what a copy does with its connection. It never returns.
        """
        self._orders, self._state, self._fence, self._guest = orders, state, fence, guest
        self._orders.settimeout(SEND_TIMEOUT)
        for name in ("devices", "short"):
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
        # Devices an order is working on: one at a time, until nothing of its last copy is left
        self._busy: set[str] = set()
        self._cleaning: list[Cleaning] = []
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
        return SELDOM if self._cleaning else None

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
        orders = {"start": self._start, "end": self._end, "forget": self._forget, "only": self._only}
        try:
            if order.get("do") not in orders:
                raise Refused(f"There's no order {order.get('do')}")
            orders[order["do"]](number, order)
        except (Refused, FenceError) as error:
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
        if order.get("key") is None:
            uid = self._ids.take_short()
            self._try(number, lambda: self._start_short(number, uid, limits), lambda: self._ids.give_back(uid))
            return
        key = _checked(order["key"])
        if key in self._wanted:
            raise Refused("It's running already, or about to")
        self._wanted[key] = number
        self._in_turn(key, number, lambda: self._start_device(number, key, limits))

    def _start_short(self, number: int, uid: int, limits: Limits) -> None:
        folder = self._state / "short" / str(uid)

        def begin(clean: bool) -> None:
            if not clean:
                raise Refused(f"What was left in {folder} can't be removed")
            self._begin(number, None, uid, folder, limits)

        self._when_empty(uid, folder, number, begin, lambda: self._ids.give_back(uid))

    def _start_device(self, number: int, key: str, limits: Limits) -> None:
        self._still_wanted(key, number)
        uid, new = self._ids.of(key)
        folder = self._state / "devices" / str(uid)
        if not new:
            self._begin(number, key, uid, folder, limits)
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

    def _begin(self, number: int, key: str | None, uid: int, folder: Path, limits: Limits) -> None:
        """Copy the service for a device, or for one thing. Nothing else has the ID."""
        if not folder.exists():
            self._fence.make_folder(folder, uid)
        self._number += 1
        copy = Copy(self._number, uid, key, folder, number)
        ours, theirs = socket.socketpair()
        with ours, theirs:
            copy.pid, copy.handle = self._copy(copy.name, uid, limits, lambda: self._be_a_guest(theirs, folder))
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
        if copy.key is not None and self._wanted.get(copy.key) == copy.order:
            del self._wanted[copy.key]

    def _forget(self, number: int, order: Mapping[str, Any]) -> None:
        self._delete(_checked(order["key"]), number)

    def _only(self, number: int, order: Mapping[str, Any]) -> None:
        """The devices there are. One that was deleted when the service didn't run is forgotten now."""
        there = {_checked(key) for key in order["keys"]}
        for key in self._ids.devices():
            if key not in there:
                self._delete(key, None)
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
            self._answer(number)
            self._free(key)

        if uid is None:
            deleted(True)
        else:
            self._when_empty(uid, folder, number, deleted, lambda: self._free(key))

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

    def _copy(self, name: str, uid: int, limits: Limits, do: Callable[[], None]) -> tuple[int, int]:
        """Copy this process, and have the copy do something as another user. Returns its process ID, and a file
        descriptor that tells when it ends."""
        ready, go = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(go)
                # Not before it's in its group: all it starts has to be in it too
                if os.read(ready, 1) == b"1":
                    os.setsid()
                    os.umask(0o077)
                    self._fence.become(uid, limits)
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

    def _be_a_guest(self, connection: socket.socket, folder: Path) -> None:
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, signal.SIG_DFL)
        kept = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL", "TZ") if name in os.environ}
        os.environ.clear()
        os.environ.update(kept, HOME=str(folder), TMPDIR=str(folder), XDG_CACHE_HOME=str(folder / ".cache"))
        os.chdir(folder)
        self._guest(connection)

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
            self._tell({"ended": copy.number, "why": _why(code)})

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
                self._clean(copy.uid, copy.folder if copy.key is None else None, functools.partial(self._gone, copy))
            except (FenceError, OSError) as error:
                logger.error("What %s left can't be removed: %s", copy.key or copy.name, error)
                self._gone(copy)
        for cleaning in self._cleaning:
            if time.monotonic() > cleaning.ends:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(cleaning.pid, signal.SIGKILL)

    def _gone(self, copy: Copy, clean: bool = True) -> None:
        if copy.key is None:
            self._ids.give_back(copy.uid)
        else:
            self._free(copy.key)

    def _clean(self, uid: int, folder: Path | None, then: Callable[[bool], None]) -> None:
        """Remove what an ID left, and then its folder when one is given."""
        self._number += 1
        name = f"copy-{self._number}"
        pid, handle = self._copy(name, uid, Limits(), lambda: clean(uid, folder))
        cleaning = Cleaning(uid, pid, handle, time.monotonic() + CLEAN_MOST, folder, then)
        self._cleaning.append(cleaning)
        self._events.register(cleaning.handle, selectors.EVENT_READ, lambda: self._cleaned(cleaning, name))

    def _cleaned(self, cleaning: Cleaning, name: str) -> None:
        self._events.unregister(cleaning.handle)
        os.close(cleaning.handle)
        os.waitpid(cleaning.pid, 0)
        self._fence.is_empty(name)
        self._cleaning.remove(cleaning)
        is_clean = True
        if cleaning.folder is not None:
            try:
                cleaning.folder.rmdir()
            except FileNotFoundError:
                pass
            except OSError as error:
                logger.error("%s can't be removed: %s", cleaning.folder, error)
                is_clean = False
        cleaning.then(is_clean)


def _checked(key: Any) -> str:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise Refused("That isn't a device's ID")
    return key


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
    Host(orders, Path(os.environ["STATE_DIRECTORY"]), fence, guest.run, first).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
