"""The machine mycodo-admin works on: its files, its commands and its users.

Everything the admin tool does to the system goes through here, so the tests can give it a
folder to work in and see which commands it would run. Only Python's own library is used in
the admin tool's install, status and service commands: the first install runs them with the
system's Python, before Mycodo's own environment exists.
"""

import contextlib
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

USER = "mycodo"

OPT = "/opt/mycodo"
RELEASES = "/opt/mycodo/releases"
CURRENT = "/opt/mycodo/current"
# In each release: which version it is, of which commit, and when it was installed
INFO = "release.json"
# In a source that was fetched by an update: which commit it is. One from git says so itself.
SOURCE_INFO = ".mycodo-source.json"
ETC = "/etc/mycodo"
CONFIG = "/etc/mycodo/mycodo.toml"
OPERATOR_TOKEN = "/etc/mycodo/influxdb-operator-token"
DATA = "/var/lib/mycodo"
CACHE = "/var/cache/mycodo"
# The daemon's own socket is in it
RUN = "/run/mycodo"
# What the admin tool downloads to build releases from. Root's own: the service can't change
# what's installed from it.
ADMIN_CACHE = "/var/cache/mycodo-admin"
UNITS = "/etc/systemd/system"
DAEMON_UNIT = "mycodo-daemon.service"
WEB_UNIT = "mycodo-web.service"
# The socket the web server listens on is systemd's: made for the mycodo user and nginx's group
WEB_SOCKET_UNIT = "mycodo-web.socket"
# The web server's socket, in a folder of its own: nginx gets into this one and not into the daemon's
WEB_RUN = "/run/mycodo-web"
WEB_SOCKET = "/run/mycodo-web/web.sock"
CERTIFICATE = "/etc/mycodo/ssl/cert.pem"
CERTIFICATE_KEY = "/etc/mycodo/ssl/key.pem"
NGINX = "/etc/nginx"
# There while nginx's own first site is turned off for Mycodo's, so uninstalling turns it on again
NGINX_DEFAULT_OFF = "/etc/mycodo/nginx-default-site-off"
ADMIN_LINK = "/usr/local/bin/mycodo-admin"
# The service that runs users' modules (see mycodo.isolation.host): its units, its user, which can't read or
# change anything of Mycodo's, the socket the daemon reaches it on, and what its modules keep
MODULES_UNIT, MODULES_SOCKET_UNIT = "mycodo-modules.service", "mycodo-modules.socket"
MODULES_USER = "mycodo-modules"
MODULES_SOCKET = "/run/mycodo-modules.sock"
MODULES_STATE = "/var/lib/mycodo-modules"
# The first user ID its processes run as, unless the settings name another, and how many follow: one for each
# device, then the ones for what's done once. systemd and Debian both leave 65536 to 99999 alone, but nobody
# has them reserved for Mycodo.
MODULES_FIRST_ID, MODULES_DEVICE_IDS, MODULES_SHORT_IDS = 70000, 5000, 1000
MODULES_IDS = MODULES_DEVICE_IDS + MODULES_SHORT_IDS
# Looks for a newer version and installs it, for the web interface, which can't become root (see mycodo.admin.update)
UPDATE_UNIT = "mycodo-update.service"
UPDATE_SOCKET_UNIT = "mycodo-update.socket"
UPDATE_SOCKET = "/run/mycodo-update/update.sock"
# What it found and how the last update went: root's, for the mycodo user to read
UPDATE_STATE = "/var/lib/mycodo-update"
# The switch to another release that's under way, and a link to the release whose program can undo it: always the
# newer of the two
NOTE = "/opt/mycodo/under-way.json"
UNDOER = "/opt/mycodo/under-way"
# Undoes a switch to another release that was cut off, when the system starts (see mycodo.admin.switch)
RECOVER_UNIT = "mycodo-recover.service"
# Where Mycodo 8 is, on a system that has it
MYCODO_8 = "/opt/Mycodo"
# Held by an install or uninstall while it runs
LOCK = "/run/mycodo-admin.lock"
# Held by an update while it's being done, the install that it runs included
UPDATE_LOCK = "/run/mycodo-update.lock"


class AdminError(Exception):
    """A step can't be done, with the reason and what to do about it."""


def say(line: str) -> None:
    """Print a line, and carry on when there's nobody to print it to.

    A terminal that has gone away (a dropped SSH session) makes print() fail. What the admin
    tool is in the middle of matters more than the line.
    """
    with contextlib.suppress(OSError, ValueError):
        print(line, flush=True)


def unfinished(file: Path) -> Path:
    """What a file is called while it's being written: it's left behind when that's cut off."""
    return file.with_name(f".{file.name}.new")


def write_whole(file: Path, text: str, mode: int, own: Callable[[Path], None] | None = None) -> None:
    """Write a file so that it's either as before or as it should be, also when the power is cut. Until it's as it
    should be, nobody but its owner can read it.

    :param own: gives it to whom it belongs, called before it takes the place of the one before
    """
    new = unfinished(file)
    new.unlink(missing_ok=True)
    descriptor = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as opened:
        opened.write(text)
        opened.flush()
        os.fsync(opened.fileno())
    new.chmod(mode)
    if own is not None:
        own(new)
    new.replace(file)


class Result:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err

    @property
    def ok(self) -> bool:
        return self.code == 0


class System:
    def __init__(self, root: Path = Path("/")) -> None:
        self.root = root
        # A command that's being followed (see follow)
        self._followed: subprocess.Popen[str] | None = None

    def path(self, absolute: str | Path) -> Path:
        """A path of the system, inside the folder this System works in."""
        return self.root / str(absolute).lstrip("/")

    def is_root(self) -> bool:
        # Only Linux has it; anywhere else nobody is root
        return getattr(os, "geteuid", lambda: -1)() == 0

    def which(self, program: str) -> str | None:
        return shutil.which(program)

    def run(
        self,
        command: Sequence[str | Path],
        *,
        user: str | None = None,
        env: Mapping[str, str] | None = None,
        check: bool = True,
        secret: bool = False,
    ) -> Result:
        """Run a command and wait for it.

        :param user: run it as this user, not as root
        :param check: raise AdminError when it fails
        :param secret: its output holds a password or token, so it's left out of the error
        """
        words = [str(word) for word in command]
        shown = " ".join(words[:4]) + (f" (as {user})" if user is not None else "")
        if user is not None:
            # Nothing run as that user can become somebody else, as its services can't: another program of that user
            # might get to change what it does
            words = ["runuser", "-u", user, "--", "setpriv", "--no-new-privs", *words]
        try:
            done = subprocess.run(  # noqa: S603
                words, capture_output=True, text=True, env={**os.environ, **env} if env else None, check=False
            )
        except OSError as error:
            raise AdminError(f"{words[0]} couldn't be run: {error}") from None
        result = Result(done.returncode, done.stdout, done.stderr)
        if check and not result.ok:
            said = "" if secret else (result.err.strip() or result.out.strip())[-2000:]
            raise AdminError(f"{shown} failed" + (f":\n{said}" if said else ""))
        return result

    def follow(self, command: Sequence[str | Path], folder: Path, line: Callable[[str], None]) -> tuple[int, str]:
        """Run a command in a folder and give each line it writes as it comes.

        Returns its exit code and what it complained about. It's told to stop when this is interrupted, or by
        ``stop_following()`` from another thread, and waited for: it may have something to put back.
        """
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as complaints:
            try:
                process = subprocess.Popen(  # noqa: S603
                    [str(word) for word in command],
                    cwd=folder,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=complaints,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except OSError as error:
                raise AdminError(f"{command[0]} couldn't be run: {error}") from None
            self._followed = process
            try:
                assert process.stdout is not None
                with process.stdout:
                    for one in process.stdout:
                        line(one.rstrip("\n"))
                code = process.wait()
            except BaseException:
                process.terminate()
                process.wait()
                raise
            finally:
                self._followed = None
            complaints.seek(0)
            return code, complaints.read()[-8000:]

    def stop_following(self) -> None:
        """Tell the command that's being followed to stop. It ends in its own time."""
        process = self._followed
        if process is not None and process.poll() is None:
            process.terminate()

    def user_exists(self, name: str) -> bool:
        import pwd

        try:
            pwd.getpwnam(name)
        except KeyError:
            return False
        return True

    def group_exists(self, name: str) -> bool:
        import grp

        try:
            grp.getgrnam(name)
        except KeyError:
            return False
        return True

    def groups_of(self, user: str) -> set[str]:
        import grp
        import pwd

        primary = grp.getgrgid(pwd.getpwnam(user).pw_gid).gr_name
        return {primary} | {group.gr_name for group in grp.getgrall() if user in group.gr_mem}

    def ids_taken(self, first: int, count: int) -> list[str]:
        """The users and groups of the system that have an ID from ``first`` on, ``count`` of them, and the
        ranges given out for containers (/etc/subuid, /etc/subgid) that reach into them. Each as words."""
        import grp
        import pwd

        last = first + count - 1
        taken = [f"the user {user.pw_name} ({user.pw_uid})" for user in pwd.getpwall() if first <= user.pw_uid <= last]
        taken += [f"the group {one.gr_name} ({one.gr_gid})" for one in grp.getgrall() if first <= one.gr_gid <= last]
        for name in ("/etc/subuid", "/etc/subgid"):
            try:
                lines = self.path(name).read_text(encoding="utf-8", errors="replace").splitlines()
            except FileNotFoundError:
                continue
            except OSError as error:
                raise AdminError(
                    f"{name} can't be read, so Mycodo can't tell which IDs are given out: {error}"
                ) from None
            for number, line in enumerate(lines, 1):
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                try:
                    owner, start_text, size_text = line.split(":")
                    start, size = int(start_text), int(size_text)
                except ValueError:
                    # Not skipped: the lines after it would be looked at, but this one could be a range too
                    raise AdminError(
                        f"Line {number} of {name} can't be read (a name, a first ID and a count, with a colon "
                        "between them), so Mycodo can't tell which IDs are given out. Correct or remove it."
                    ) from None
                if start <= last and first < start + size:
                    taken.append(f"{owner}'s range in {name} ({start} to {start + size - 1})")
        return taken

    def owner(self, path: Path) -> str:
        return path.owner()

    def own(self, path: Path, user: str, group: str, mode: int) -> None:
        shutil.chown(path, user, group)
        path.chmod(mode)

    def ask(self, question: str) -> str | None:
        """Ask whoever runs the command, and give back what they type. None when there's nobody to
        ask: the command isn't run from a terminal (a script runs it), or the terminal is gone."""
        try:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                return None
            return input(question + " ").strip()
        except (EOFError, OSError, ValueError):
            return None

    def hostname(self) -> str:
        return socket.gethostname()

    def port_free(self, port: int) -> bool:
        """Whether nothing listens on a TCP port of this system."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tried:
            # A port that was only just closed counts as free; one that's listened on doesn't
            tried.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                tried.bind(("0.0.0.0", port))  # noqa: S104
            except OSError:
                return False
        return True

    def port_holder(self, port: int) -> str | None:
        """The program that listens on a TCP port, None when nothing does, "another program" when it isn't known."""
        if self.port_free(port):
            return None
        listed = self.run(["ss", "-H", "-ltnp", f"sport = :{port}"], check=False) if self.which("ss") else None
        named = re.search(r'users:\(\("([^"]+)"', listed.out) if listed is not None and listed.ok else None
        return named.group(1) if named else "another program"

    def web_answers(self, port: int, timeout: float = 5.0) -> bool:
        """Whether Mycodo's web interface answers on this system's https port, through nginx."""
        # The certificate is this system's own, signed by itself: there's nothing to check it against
        unchecked = ssl.create_default_context()
        unchecked.check_hostname = False
        unchecked.verify_mode = ssl.CERT_NONE
        url = f"https://127.0.0.1:{port}/ready"
        try:
            with urllib.request.urlopen(url, timeout=timeout, context=unchecked) as answer:  # noqa: S310
                return bool(json.loads(answer.read()).get("mycodo"))
        except (OSError, ValueError, AttributeError, urllib.error.URLError):
            return False

    def become(self, user: str) -> None:
        """Carry on as another user, for good: what's written from here on is theirs."""
        import grp
        import pwd

        found = pwd.getpwnam(user)
        groups = [group.gr_gid for group in grp.getgrall() if user in group.gr_mem]
        os.setgroups(groups)
        os.setgid(found.pw_gid)
        os.setuid(found.pw_uid)

    def sync(self) -> None:
        """Have everything that was written on the disk before going on."""
        getattr(os, "sync", lambda: None)()

    def boot(self) -> str:
        """What this start of the system is called by the kernel: another one each time."""
        try:
            return self.path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        except OSError:
            return ""

    def free_space(self, path: Path) -> int:
        """Bytes free where ``path`` is, or its nearest folder that exists."""
        while not path.exists():
            path = path.parent
        return shutil.disk_usage(path).free
