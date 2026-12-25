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

from mycodo.isolation.fence import Fence, FenceError, Limits, clean

logger = logging.getLogger("mycodo.modules")

# The first user ID for devices, and how many. After them, the ones for copies that do one thing and end.
# systemd and Debian both leave 65536 to 99999 alone, but nobody has them reserved for Mycodo.
FIRST_ID, DEVICE_IDS, SHORT_IDS = 70000, 5000, 1000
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
        self._file, self._fence, self.first = file, fence, first
        self._devices: dict[str, int] = {}
        # Copies that do one thing and end have these, one after the other
        self._short = deque(range(first + DEVICE_IDS, first + DEVICE_IDS + SHORT_IDS))
        with contextlib.suppress(FileNotFoundError):
            kept = json.loads(file.read_text(encoding="ascii"))
            self._devices = {str(key): int(uid) for key, uid in kept.items()}

    def of(self, key: str) -> int:
        if key in self._devices:
            uid = self._devices[key]
            if not self._fence.is_free(uid):
                raise Refused(f"A user of the system has the user ID {uid}, which Mycodo gave to this device")
            return uid
        taken = set(self._devices.values())
        for uid in range(self.first, self.first + DEVICE_IDS):
            if uid not in taken and self._fence.is_free(uid):
                self._devices[key] = uid
                self._save()
                return uid
        raise Refused("There's no free user ID for another device")

    def forget(self, key: str) -> None:
        if self._devices.pop(key, None) is not None:
            self._save()

    def known(self, key: str) -> int | None:
        return self._devices.get(key)

    def take_short(self) -> int:
        for _ in range(len(self._short)):
            uid = self._short.popleft()
            if self._fence.is_free(uid):
                return uid
        raise Refused("Too many of these are running")

    def give_back(self, uid: int) -> None:
        """The one that was used longest ago is the next."""
        self._short.append(uid)

    def _save(self) -> None:
        # Beside it, then renamed: half of it would give one device another's ID
        beside = self._file.with_suffix(".new")
        with beside.open("w", encoding="ascii") as file:
            json.dump(self._devices, file)
            file.flush()
            os.fsync(file.fileno())
        beside.replace(self._file)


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
        # User IDs in use: by a copy, or while what one left is removed
        self._busy: set[int] = set()
        self._cleaning: list[Cleaning] = []
        # Orders for a device whose last copy isn't gone yet, by its ID
        self._later: dict[int, deque[Callable[[], None]]] = {}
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
        order = json.loads(said)
        number = int(order["id"])
        do = {"start": self._start, "end": self._end, "forget": self._forget}.get(str(order["do"]))
        try:
            if do is None:
                raise Refused(f"There's no order {order['do']}")
            do(number, order)
        except (Refused, FenceError) as error:
            self._answer(number, refused=str(error))
        except OSError as error:
            self._answer(number, refused=f"The service couldn't do it: {error}")

    def _answer(self, number: int, handed: socket.socket | None = None, **said: Any) -> None:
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
        key = order.get("key")
        if key is None:
            uid = self._ids.take_short()
            folder = self._state / "short" / str(uid)
        else:
            key = _checked(key)
            if any(copy.key == key and not copy.told_to and copy not in self._ending for copy in self._copies.values()):
                raise Refused("It's running already")
            uid = self._ids.of(key)
            folder = self._state / "devices" / str(uid)
        self._when_free(uid, number, lambda: self._begin(number, key, uid, folder, limits))

    def _begin(self, number: int, key: str | None, uid: int, folder: Path, limits: Limits) -> None:
        if key is None and folder.exists():
            # Left by a service that ended in the middle of it: cleaned before another's code finds it
            self._clean(
                uid, folder, lambda _: self._try(uid, number, lambda: self._begin_short(number, uid, folder, limits))
            )
            return
        if not folder.exists():
            self._fence.make_folder(folder, uid)
        self._number += 1
        copy = Copy(self._number, uid, key, folder)
        ours, theirs = socket.socketpair()
        with ours, theirs:
            copy.pid = self._copy(copy.name, uid, limits, lambda: self._be_a_guest(theirs, folder))
            copy.handle = os.pidfd_open(copy.pid)
            self._events.register(copy.handle, selectors.EVENT_READ, lambda: self._ended(copy))
            self._copies[copy.number] = copy
            self._busy.add(uid)
            self._answer(number, handed=ours, copy=copy.number, uid=uid)

    def _begin_short(self, number: int, uid: int, folder: Path, limits: Limits) -> None:
        if folder.exists():
            raise Refused(f"What was left in {folder} can't be removed")
        self._begin(number, None, uid, folder, limits)

    def _end(self, number: int, order: Mapping[str, Any]) -> None:
        """End a copy, and answer when nothing of it runs any more."""
        copy = self._copies.get(int(order["copy"]))
        if copy is None:
            self._answer(number)
            return
        copy.told_to = True
        copy.waiting.append(number)
        self._fence.end(copy.name)

    def _forget(self, number: int, order: Mapping[str, Any]) -> None:
        """A device was deleted: end what runs of it, remove what it wrote, and give its ID back."""
        key = _checked(order["key"])
        uid = self._ids.known(key)
        if uid is None:
            self._answer(number)
            return
        for copy in self._copies.values():
            if copy.key == key:
                copy.told_to = True
                self._fence.end(copy.name)
        folder = self._state / "devices" / str(uid)

        def forgotten(clean: bool) -> None:
            if clean:
                self._ids.forget(key)
                self._answer(number)
            else:
                # Its ID isn't given to another while something of it is left
                self._answer(number, refused=f"What it wrote in {folder} can't be removed")
            self._free(uid)

        self._when_free(uid, number, lambda: self._clean(uid, folder, forgotten))

    def _when_free(self, uid: int, number: int, do: Callable[[], None]) -> None:
        """Do it once nothing uses an ID: at once, or after what's under way with it."""
        if uid in self._busy:
            self._later.setdefault(uid, deque()).append(lambda: self._try(uid, number, do))
        else:
            self._busy.add(uid)
            self._try(uid, number, do)

    def _try(self, uid: int, number: int, do: Callable[[], None]) -> None:
        """Do something with an ID that's in use for it. When it can't be done, the ID is free again."""
        try:
            do()
        except (Refused, FenceError, OSError) as error:
            self._answer(number, refused=str(error))
            self._free(uid)

    def _free(self, uid: int) -> None:
        """Nothing uses an ID any more: what waited for that is next."""
        self._busy.discard(uid)
        waiting = self._later.get(uid)
        if waiting:
            do = waiting.popleft()
            if not waiting:
                del self._later[uid]
            self._busy.add(uid)
            do()
        elif uid >= self._first_short:
            self._ids.give_back(uid)

    @property
    def _first_short(self) -> int:
        return self._ids.first + DEVICE_IDS

    # Copies

    def _copy(self, name: str, uid: int, limits: Limits, do: Callable[[], None]) -> int:
        """Copy this process, and have the copy do something as another user. Returns its process ID."""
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
        try:
            self._fence.enclose(name, pid, limits)
            os.write(go, b"1")
            os.close(go)
        except OSError as error:
            # It isn't told to go on, and ends
            os.close(go)
            os.waitpid(pid, 0)
            raise FenceError(f"A process can't be given a group of its own: {error}") from None
        return pid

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
        self._free(copy.uid)

    def _clean(self, uid: int, folder: Path | None, then: Callable[[bool], None]) -> None:
        """Remove what an ID left, and then its folder when one is given."""
        self._number += 1
        name = f"copy-{self._number}"
        pid = self._copy(name, uid, Limits(), lambda: clean(uid, folder))
        cleaning = Cleaning(uid, pid, os.pidfd_open(pid), time.monotonic() + CLEAN_MOST, folder, then)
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
