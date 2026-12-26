"""What keeps a module's process apart from Mycodo and from other modules: the kernel's own means.

Each copy of the service gets a group of its own (a cgroup), which has every process it starts, and a
user ID of its own. The service itself isn't root. systemd gives it four rights: to change users
(``CAP_SETUID``, ``CAP_SETGID``), to end their processes (``CAP_KILL``) and to give folders away
(``CAP_CHOWN``). A copy drops all four before it loads any code.
"""

import contextlib
import ctypes
import grp
import json
import os
import pwd
import resource
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

CGROUPS = Path("/sys/fs/cgroup")
# The groups that reach hardware, as the installer gives them to the daemon's user
HARDWARE_GROUPS = ("gpio", "i2c", "spi", "dialout", "video", "bluetooth", "plugdev")
# Folders of the system's that anyone can write in. The service has its own of each, in memory.
SHARED = (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm"))
# Of a copy's share of the processor, where the daemon and the web server have 100
WEIGHT = 20
# How soon the system ends a copy when memory runs out, from -1000 to 1000: before everything of Mycodo's
END_FIRST = 800

# What anything on a disk counts as at least, in bytes: a file without content takes one of the disk's file
# numbers, which run out too
LEAST = 4096


class Room(NamedTuple):
    """What a disk can still take: bytes, and files (each needs a number of the disk's, which run out too)."""

    bytes: int
    files: int


_PR_SET_NO_NEW_PRIVS, _PR_CAP_AMBIENT, _PR_CAP_AMBIENT_CLEAR_ALL = 38, 47, 4
_PR_SET_DUMPABLE = 4
# How many of a process's threads are tried to see what it has open, when it can't be seen itself
THREADS = 16
_CAPABILITY_VERSION_3 = 0x20080522


class FenceError(Exception):
    """A copy can't be kept apart, so it isn't started."""


@dataclass(frozen=True)
class Limits:
    """What the kernel keeps a copy to."""

    # Processes and threads
    processes: int = 64
    # Bytes of memory of one process, and of one file
    memory: int = 256 * 1024 * 1024
    file: int = 500 * 1024 * 1024
    # The service looks at these, of a device: bytes in its folder, and in the folders everyone can write in
    folder: int = 500 * 1024 * 1024
    shared: int = 4 * 1024 * 1024


class Fence:
    """The kernel's side of it. The service is the only one that uses it."""

    def __init__(self, cgroups: Path = CGROUPS) -> None:
        self._libc = ctypes.CDLL(None, use_errno=True)
        own = Path("/proc/self/cgroup").read_text(encoding="ascii").strip().rpartition("::")[2]
        self._own = cgroups / own.lstrip("/")
        groups = {group.gr_name: group.gr_gid for group in grp.getgrall()}
        self._hardware = [groups[name] for name in HARDWARE_GROUPS if name in groups]

    def prepare(self) -> None:
        """Make room for a group for each copy: the service's own processes go into one too, as the kernel
        has no processes in a group that has others in it."""
        try:
            (self._own / "service").mkdir(exist_ok=True)
            (self._own / "service/cgroup.procs").write_text(str(os.getpid()), encoding="ascii")
        except OSError as error:
            raise FenceError(f"The service can't make groups for its processes: {error}") from None
        for controller in ("pids", "cpu"):
            # One the system doesn't have, or doesn't give: the limit of each user ID counts all the same
            with contextlib.suppress(OSError):
                (self._own / "cgroup.subtree_control").write_text(f"+{controller}", encoding="ascii")

    def is_free(self, uid: int) -> bool:
        """Whether no user and no group of the system has an ID: a copy gets it as both."""
        for look in (pwd.getpwuid, grp.getgrgid):
            with contextlib.suppress(KeyError):
                look(uid)
                return False
        for name in ("/etc/subuid", "/etc/subgid"):
            try:
                lines = Path(name).read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                # One that can't be read doesn't hide the ones after it. The installer refuses such a file.
                with contextlib.suppress(ValueError):
                    _, first, count = line.split(":")
                    if int(first) <= uid < int(first) + int(count):
                        return False
        return True

    def used(self, places: tuple[Path, ...]) -> int:
        """Bytes that are in use in file systems, by anyone: of the folders everyone can write in. Each file
        counts as ``LEAST`` more, so this is never less than what counting each device's gives."""
        total = 0
        for place in places:
            with contextlib.suppress(OSError):
                found = os.statvfs(place)
                total += (found.f_blocks - found.f_bfree) * found.f_frsize
                total += (found.f_files - found.f_ffree) * LEAST
        return total

    def free(self, folder: Path) -> Room | None:
        """The room the disk has that a folder is on. None when that can't be told."""
        try:
            found = os.statvfs(folder)
        except OSError:
            return None
        # A file system that doesn't count its files says 0 of 0
        return Room(found.f_bavail * found.f_frsize, found.f_favail if found.f_files else 2**62)

    def members(self, name: str) -> tuple[int, ...]:
        """The processes in a group."""
        try:
            return tuple(int(one) for one in (self._own / name / "cgroup.procs").read_text(encoding="ascii").split())
        except (OSError, ValueError):
            return ()

    def make_folder(self, folder: Path, uid: int) -> None:
        """A folder that only an ID can open. The service itself can't look into it any more."""
        folder.mkdir(mode=0o700)
        os.chown(folder, uid, uid)

    def enclose(self, name: str, pid: int, limits: Limits) -> None:
        """Put a process into a group of its own. All it starts from now on is in it too."""
        group = self._own / name
        group.mkdir(exist_ok=True)
        for file, value in (("pids.max", limits.processes), ("cpu.weight", WEIGHT)):
            with contextlib.suppress(OSError):
                (group / file).write_text(str(value), encoding="ascii")
        (group / "cgroup.procs").write_text(str(pid), encoding="ascii")

    def end(self, name: str) -> None:
        """End every process in a group, whatever it's doing."""
        with contextlib.suppress(FileNotFoundError):
            (self._own / name / "cgroup.kill").write_text("1", encoding="ascii")

    def is_empty(self, name: str) -> bool:
        """Whether nothing in a group runs any more. The group is removed then."""
        group = self._own / name
        try:
            if "populated 1" in (group / "cgroup.events").read_text(encoding="ascii"):
                return False
            group.rmdir()
        except FileNotFoundError:
            pass
        except OSError:
            return False
        return True

    def become(self, uid: int, limits: Limits, looked_at: bool = False) -> None:
        """In a copy: change to its ID, give up every right, and take on its limits. No way leads back.

        :param looked_at: whether other processes with the same ID can look at what this one has open. For a
            device's copy, so that what it has written can be counted. Not for the copy that counts: the
            device's code could change what it tells.

        Raises FenceError when it didn't work: nothing of a user's may be loaded then."""
        with contextlib.suppress(OSError):
            Path("/proc/self/oom_score_adj").write_text(str(END_FIRST), encoding="ascii")
        try:
            os.setgroups(self._hardware)
            os.setresgid(uid, uid, uid)
            os.setresuid(uid, uid, uid)
        except OSError as error:
            raise FenceError(f"It can't change to the ID {uid}: {error}") from None
        self._libc.prctl(_PR_CAP_AMBIENT, _PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0)
        self._libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
        header, nothing = (ctypes.c_uint32 * 2)(_CAPABILITY_VERSION_3, 0), (ctypes.c_uint32 * 6)()
        self._libc.capset(header, nothing)
        self._check(uid)
        set_limits(limits)
        if looked_at:
            # After a change of user the kernel lets nobody but root look at a process (/proc/<pid>/fd). The
            # copy that counts what a device has on disk has to: a file that was deleted and is still open is
            # only found there. No crash is written for it: see RLIMIT_CORE in set_limits.
            self._libc.prctl(_PR_SET_DUMPABLE, 1, 0, 0, 0)

    @staticmethod
    def _check(uid: int) -> None:
        """Look whether it's so, rather than trust that nothing said otherwise."""
        status = dict(
            line.split(":", 1) for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines() if line
        )
        ids = [set(status[name].split()) for name in ("Uid", "Gid")]
        rights = [int(status[name], 16) for name in ("CapInh", "CapPrm", "CapEff", "CapAmb")]
        if ids != [{str(uid)}, {str(uid)}] or any(rights) or status["NoNewPrivs"].strip() != "1":
            raise FenceError("It still has rights it was to give up")


def set_limits(limits: Limits) -> None:
    """In a copy: the limits the kernel keeps for each process and each user."""
    for what, most in (
        (resource.RLIMIT_DATA, limits.memory),
        (resource.RLIMIT_FSIZE, limits.file),
        (resource.RLIMIT_NPROC, limits.processes),
        # Queues of messages (mq_open) would stay after the copy, where nothing finds them to clean up
        (resource.RLIMIT_MSGQUEUE, 0),
        # A crash doesn't write the device's passwords to the disk. 1 and not 0: with 0 the kernel still
        # hands a crash to a program that collects them (systemd-coredump), with 1 it doesn't, and one byte
        # is no file either.
        (resource.RLIMIT_CORE, 1),
    ):
        hardest = resource.getrlimit(what)[1]
        most = most if hardest == resource.RLIM_INFINITY else min(most, hardest)
        resource.setrlimit(what, (most, most))


def clean(uid: int, folder: Path | None, shared: tuple[Path, ...] = SHARED) -> None:
    """Remove what an ID left. Run by a process that has become that ID: it can't remove anything else.

    :param folder: emptied when it's given. The folder itself is the service's to remove.
    """
    if folder is not None:
        empty(folder)
    for place in shared:
        with contextlib.suppress(OSError):
            for entry in os.scandir(place):
                with contextlib.suppress(OSError):
                    if entry.stat(follow_symlinks=False).st_uid == uid:
                        _remove(entry)
        # And what it has in a folder that another made there

        def found(name: str, status: os.stat_result) -> None:
            if status.st_uid == uid and not stat.S_ISDIR(status.st_mode):
                with contextlib.suppress(OSError):
                    os.unlink(name)

        def left(name: str, status: os.stat_result) -> None:
            if status.st_uid == uid:
                with contextlib.suppress(OSError):
                    os.rmdir(name)

        with contextlib.suppress(OSError):
            _walk(str(place), found, left)


def empty(folder: Path) -> None:
    """Remove all that's in a folder, as far as this process can."""
    with contextlib.suppress(OSError):
        os.chmod(folder, 0o700)
        for entry in os.scandir(folder):
            _remove(entry)


def _remove(entry: "os.DirEntry[str]") -> None:
    with contextlib.suppress(OSError):
        if entry.is_dir(follow_symlinks=False):
            # A folder can be closed to its own user, and so can the ones in it
            os.chmod(entry.path, 0o700)
            for inside, folders, _ in os.walk(entry.path):
                for name in folders:
                    path = os.path.join(inside, name)
                    if not os.path.islink(path):
                        with contextlib.suppress(OSError):
                            os.chmod(path, 0o700)
            shutil.rmtree(entry.path, ignore_errors=True)
        else:
            os.unlink(entry.path)


def report(
    to: int, folder: Path, own: bool, shared: tuple[Path, ...] = SHARED, processes: tuple[int, ...] = ()
) -> None:
    """In a copy that has become a device's ID: tell the service what ``measure`` finds, on a pipe."""
    os.write(to, json.dumps(measure(folder, own, shared, processes)).encode("ascii"))


def measure(
    folder: Path, own: bool = True, shared: tuple[Path, ...] = SHARED, processes: tuple[int, ...] = ()
) -> dict[str, int | bool | None]:
    """How much the ID of this process has on disk: bytes in its folder and how many files and folders that is
    (None and 0 when ``own`` isn't set: only the rest is looked at), bytes of its own in the folders everyone
    can write in, and whether one of its processes can't be looked at.

    Run by a process that has become the ID: the service can't look into a folder that's closed to others. No
    link is followed, and a file with several names counts once. Everything counts as ``LEAST`` bytes at
    least, so files without content have a limit too. A file that was deleted while a program has it open is
    still on the disk: those are found in what the device's processes have open.

    :param processes: the device's processes, as the service knows them
    """
    seen: set[tuple[int, int]] = set()
    mine = os.getuid()
    in_folder, files, everyone, hidden = 0, 0, 0, False
    if own:
        in_folder, files = _held(str(folder), None, seen)
    for place in shared:
        everyone += _held(str(place), mine, seen)[0]
    try:
        folders_disk: int | None = os.stat(folder).st_dev
    except OSError:
        folders_disk = None
    shared_disks = set()
    for place in shared:
        with contextlib.suppress(OSError):
            shared_disks.add(os.stat(place).st_dev)
    for process in processes:
        if process == os.getpid():
            continue
        opened = _opened(process)
        if opened is None:
            # Ended meanwhile, or it made itself one that nobody can look at
            hidden = hidden or _is_there(process)
            continue
        for one in opened:
            try:
                found = os.stat(one)
            except OSError:
                continue
            if not stat.S_ISREG(found.st_mode) or found.st_nlink or found.st_uid != mine:
                continue
            if (found.st_dev, found.st_ino) in seen:
                continue
            seen.add((found.st_dev, found.st_ino))
            # Where the folder and the shared ones are one disk, as in a test, it's the folder's
            if found.st_dev == folders_disk:
                in_folder += max(found.st_blocks * 512, LEAST) if own else 0
                files += 1 if own else 0
            elif found.st_dev in shared_disks:
                everyone += max(found.st_blocks * 512, LEAST)
    return {"folder": in_folder if own else None, "files": files, "shared": everyone, "hidden": hidden}


def _opened(process: int) -> list[str] | None:
    """What a process has open, as paths to look at. None: it can't be looked at, or it's gone."""
    places = [f"/proc/{process}/fd"]
    # One whose first thread has ended while others run can only be looked at through one of those
    with contextlib.suppress(OSError):
        threads = [thread for thread in os.listdir(f"/proc/{process}/task") if thread != str(process)]
        places += [f"/proc/{process}/task/{thread}/fd" for thread in threads[:THREADS]]
    for place in places:
        with contextlib.suppress(OSError):
            return [f"{place}/{number}" for number in os.listdir(place)]
    return None


def _is_there(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _held(top: str, owner: int | None, seen: set[tuple[int, int]]) -> tuple[int, int]:
    """Bytes of what's in a folder, however deep, and how many files and folders that is: of everything, or of
    what one ID owns."""
    total = number = 0

    def found(name: str, status: os.stat_result) -> None:
        nonlocal total, number
        if owner is not None and status.st_uid != owner:
            return
        if not stat.S_ISDIR(status.st_mode) and status.st_nlink > 1:
            if (status.st_dev, status.st_ino) in seen:
                return
            seen.add((status.st_dev, status.st_ino))
        total += max(status.st_blocks * 512, LEAST)
        number += 1

    _walk(top, found)
    return total, number


def _walk(
    top: str,
    found: Callable[[str, os.stat_result], None],
    left: Callable[[str, os.stat_result], None] | None = None,
) -> None:
    """Go through all that's in a folder, however deep.

    It goes into each folder (chdir) and not by a path, which has a longest length that folders in folders can
    pass. One that's closed to its own user is opened for it, and closed again. No link is followed.

    :param found: called for everything, with its name, while this process is in the folder that has it
    :param left: called for a folder that has been gone through, while this process is in the one above
    """
    me = os.getuid()
    Folder = tuple[str, int | None, os.stat_result]

    def enter(name: str, mode: int | None) -> None:
        if mode is not None:
            os.chmod(name, mode | 0o500)
        folder = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchdir(folder)
        finally:
            os.close(folder)

    def closed(status: os.stat_result) -> int | None:
        """The rights to give back to a folder that has to be opened first. None: it's open."""
        return stat.S_IMODE(status.st_mode) if status.st_uid == me and status.st_mode & 0o500 != 0o500 else None

    def look() -> list[Folder]:
        """Tell of what's in the folder this process is in. Returns its folders."""
        folders = []
        with os.scandir(".") as entries:
            for entry in entries:
                try:
                    status = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                found(entry.name, status)
                if stat.S_ISDIR(status.st_mode):
                    folders.append((entry.name, closed(status), status))
        return folders

    def out_of(name: str, mode: int | None, status: os.stat_result) -> None:
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(name, mode)
        if left is not None:
            left(name, status)

    try:
        status = os.lstat(top)
    except OSError:
        return
    if not stat.S_ISDIR(status.st_mode):
        return
    first = closed(status)
    try:
        enter(top, first)
        # The folders still to go into, of each folder on the way down, and that folder itself
        levels: list[tuple[list[Folder], Folder]] = [(look(), (top, first, status))]
    except OSError:
        if first is not None:
            with contextlib.suppress(OSError):
                os.chmod(top, first)
        return
    while levels:
        waiting, (name, mode, status) = levels[-1]
        if not waiting:
            levels.pop()
            if levels:
                os.chdir("..")
                out_of(name, mode, status)
            continue
        inside = waiting.pop()
        try:
            enter(inside[0], inside[1])
        except OSError:
            out_of(*inside)
            continue
        try:
            levels.append((look(), inside))
        except OSError:
            levels.append(([], inside))
    if first is not None:
        with contextlib.suppress(OSError):
            os.chmod(top, first)
