"""What keeps a module's process apart from Mycodo and from other modules: the kernel's own means.

Each copy of the service gets a group of its own (a cgroup), which has every process it starts, and a
user ID of its own. The service itself isn't root. systemd gives it four rights: to change users
(``CAP_SETUID``, ``CAP_SETGID``), to end their processes (``CAP_KILL``) and to give folders away
(``CAP_CHOWN``). A copy drops all four before it loads any code.
"""

import contextlib
import ctypes
import grp
import os
import pwd
import resource
import shutil
from dataclasses import dataclass
from pathlib import Path

CGROUPS = Path("/sys/fs/cgroup")
# The groups that reach hardware, as the installer gives them to the daemon's user
HARDWARE_GROUPS = ("gpio", "i2c", "spi", "dialout", "video", "bluetooth", "plugdev")
# Folders of the system's that anyone can write in. The service has its own of each, in memory.
SHARED = (Path("/tmp"), Path("/var/tmp"), Path("/dev/shm"))
# Of a copy's share of the processor, where the daemon and the web server have 100
WEIGHT = 20
# How soon the system ends a copy when memory runs out, from -1000 to 1000: before everything of Mycodo's
END_FIRST = 800

_PR_SET_NO_NEW_PRIVS, _PR_CAP_AMBIENT, _PR_CAP_AMBIENT_CLEAR_ALL = 38, 47, 4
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

    def become(self, uid: int, limits: Limits) -> None:
        """In a copy: change to its ID, give up every right, and take on its limits. No way leads back.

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
        # A crash doesn't write the device's passwords to the disk
        (resource.RLIMIT_CORE, 0),
    ):
        hardest = resource.getrlimit(what)[1]
        most = most if hardest == resource.RLIM_INFINITY else min(most, hardest)
        resource.setrlimit(what, (most, most))


def clean(uid: int, folder: Path | None, shared: tuple[Path, ...] = SHARED) -> None:
    """Remove what an ID left. Run by a process that has become that ID: it can't remove anything else.

    :param folder: emptied when it's given. The folder itself is the service's to remove.
    """
    if folder is not None:
        _empty(folder)
    for place in shared:
        with contextlib.suppress(OSError):
            for entry in os.scandir(place):
                with contextlib.suppress(OSError):
                    if entry.stat(follow_symlinks=False).st_uid == uid:
                        _remove(entry)


def _empty(folder: Path) -> None:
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
