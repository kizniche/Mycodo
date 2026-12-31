"""Updating Mycodo: from the web interface, and from the command line.

The web server can't become root, and must not: everybody on the network can talk to it. So it asks a small service
of root's (``mycodo-update``), on a socket that only the mycodo user can open. That understands three requests:

- ``{"ask": "look"}``: whether there's a newer version;
- ``{"ask": "update", "commit": "..."}``: update to this commit;
- ``{"ask": "back"}``: have the version before run again.

No address, path or option can be given. The service asks GitHub itself whether the commit is one of Mycodo's own
that passed its tests, and is newer than the one that runs. So whoever took over the web server could have a genuine,
newer Mycodo installed, or have the one before it run again, and nothing else.

The new version installs itself: its source is fetched into a folder of root's, and its own ``mycodo-admin install``
is run from there, as somebody would by hand. How it goes is written where the web interface can read it, and only
root can write: it's still there after the web server, and the whole system, has started again.
"""

import asyncio
import contextlib
import json
import logging
import os
import select
import shutil
import signal
import socket
import threading
import time
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mycodo import __version__, config
from mycodo.admin import install, switch
from mycodo.admin.github import COMMIT, REPOSITORY, RUNS, Commit, GitHub, GitHubError
from mycodo.admin.status import ask_daemon
from mycodo.admin.system import (
    CONFIG,
    INFO,
    OPT,
    SOURCE_INFO,
    UPDATE_LOCK,
    UPDATE_SOCKET,
    UPDATE_STATE,
    AdminError,
    System,
    write_whole,
)
from mycodo.admin.system import say as say_aloud

logger = logging.getLogger("mycodo.update")

# In the order they come. Mycodo works as usual through the first two.
STEPS = ("getting", "building", "stopping", "settings", "starting")
# Where the source goes while it's built: a folder of root's. Not in uv's cache, where uv builds nothing.
WORK = f"{OPT}/update"
LOOKED, PROGRESS = "looked.json", "progress.json"
# What the installer writes before the name of a step (mycodo-admin install --steps)
STEP_MARK = "@step "
# Seconds before GitHub is asked again for the same
LOOK_AGAIN = 60
# Lines of an update that are kept, and how long each may be
LINES_MOST, LINE_MOST = 300, 500
# Changes that are listed before an update. The others are there when they're asked for.
TITLES_SHOWN = 10
# Seconds the service waits for the next request before it ends
IDLE = 60.0
# Seconds whoever connects gets to say what it wants, and bytes for it
REQUEST_TIMEOUT, REQUEST_MOST = 5.0, 1024
# Another address to ask in place of GitHub's, for Mycodo's own tests of the whole. Only root can set it for the
# service, or for a command.
STAND_IN = "MYCODO_GITHUB_STAND_IN"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _read(file: Path) -> dict[str, Any] | None:
    try:
        found = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def about_release(release: Path | None) -> dict[str, Any]:
    """Which version a release is: its version, commit, the commit's date, and when it was installed."""
    return (release is not None and _read(release / INFO)) or {}


def looked(folder: Path, runs: str | None) -> dict[str, Any] | None:
    """What was found when GitHub was last asked, when that was for the commit that runs. For the web interface."""
    found = _read(folder / LOOKED)
    return found if found is not None and found.get("runs") == runs else None


def progress(folder: Path, boot: str, runs: str) -> dict[str, Any] | None:
    """How the update goes that's being done, or how the last one went. None when there was none.

    :param boot: what this start of the system is called: an update isn't being done any more after another one
    :param runs: the name of the release that runs now
    """
    found = _read(folder / PROGRESS)
    if found is None or found.get("state") not in ("running", "done", "failed"):
        return None
    if found["state"] == "running" and found.get("boot") != boot:
        # One that had begun to change something was undone, and that's written there (see cut_off)
        found |= _ended(found, runs, False, CUT_OFF)
    return found


CUT_OFF = "The computer was restarted, or lost its power, in the middle of it"
CUT_OFF_AFTER = "It was cut off once this version ran: only tidying up after it was still to be done"


def _ended(found: Mapping[str, Any], runs: str, went_back: bool, reason: str) -> dict[str, Any]:
    """How an update ended that was cut off, once what it had begun was undone: when it's no longer the release
    from before it that runs, it had worked by then."""
    release = (found.get("from") or {}).get("release")
    if release is not None and release != runs:
        return {"state": "done", "remark": CUT_OFF_AFTER}
    return {"state": "failed", "went_back": went_back, "reason": reason}


class Updates:
    """
    :param say: told every line of what's being done
    """

    def __init__(self, system: System, github: GitHub | None = None, say: switch.Say = say_aloud) -> None:
        self.system = system
        self.github = github or GitHub(os.environ.get(STAND_IN))
        self._say = say
        self._folder = system.path(UPDATE_STATE)
        self._progress: dict[str, Any] = {}

    # Looking

    def look(self) -> dict[str, Any]:
        """Ask GitHub whether there's a newer version, and keep the answer."""
        runs = about_release(switch.current(self.system))
        before = looked(self._folder, runs.get("commit"))
        if before is not None and "error" not in before and self._just_now(before.get("at")):
            return before
        try:
            found = self._look(runs)
        except GitHubError as error:
            # What was found before still holds
            found = {**(before or {"runs": runs.get("commit"), "state": None}), "error": str(error), "tried": _now()}
        self._write(LOOKED, found)
        return found

    @staticmethod
    def _just_now(at: Any) -> bool:
        with contextlib.suppress(TypeError, ValueError):
            # Not one from the future: the clock was wrong then
            return timedelta(0) <= datetime.now(UTC) - datetime.fromisoformat(at) < timedelta(seconds=LOOK_AGAIN)
        return False

    def _look(self, runs: Mapping[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = {"runs": runs.get("commit"), "at": _now(), "state": "current"}
        newest, beyond = self.github.newest()
        names = [one.name for one in beyond]
        if runs.get("commit") in names:
            # What runs didn't pass itself: only those after it are newer
            beyond = beyond[: names.index(runs["commit"])]
        found["beyond"] = [[one.name, one.number, one.title, one.why] for one in beyond]
        # None of those that were asked for passed: there can be more of them further back
        found["beyond_more"] = len(beyond) >= RUNS
        if newest is None:
            return found
        is_newer, what = self._compared(runs, newest)
        if not is_newer:
            return found
        return found | {
            "state": "update",
            "commit": newest.name,
            "committed": newest.date,
            # Whether what's new could be told: GitHub doesn't know a commit somebody made on their own computer
            "compared": what.status == "ahead",
            "titles": [list(title) for title in what.titles],
            "commits": what.commits,
            "cut": what.cut,
            "settings": what.settings,
        }

    def _compared(self, runs: Mapping[str, Any], to: Commit) -> tuple[bool, Any]:
        """Whether a commit is newer than the one that runs, and what's new in it."""
        what = self.github.difference(runs.get("commit"), to.name)
        if what.status in ("unknown", "diverged"):
            # What runs isn't one of master's: by the date, then
            with contextlib.suppress(TypeError, ValueError):
                return datetime.fromisoformat(to.date) > datetime.fromisoformat(runs["committed"]), what
            return True, what
        return what.status == "ahead", what

    # Updating, and going back

    def update(self, commit: str) -> dict[str, Any]:
        """Update to a commit. Returns how it went, which is also written where the web interface reads it."""
        with self._one("update"):
            work = self.system.path(WORK)
            try:
                self._update(commit, work)
            finally:
                shutil.rmtree(work, ignore_errors=True)
        return self._progress

    def back(self) -> dict[str, Any]:
        """Have the version before run again."""
        with self._one("back"), install.one_at_a_time(self.system):
            switch.undo_a_cut(self.system, self._line)
            found = switch.before(self.system)
            if found is not None:
                self._note(to=_shown(about_release(switch.release_of(self.system, found.release))))
            switch.go_back(self.system, self._settings(), self._line, self._step)
        return self._progress

    def _update(self, name: str, work: Path) -> None:
        system = self.system
        release = switch.current(system)
        if release is None:
            raise AdminError("Mycodo isn't installed here")
        install.check_space(system)
        install.check_programs(system)
        self._line("Asking GitHub about the new version")
        commit = self.github.passed(name)
        if commit is None:
            raise AdminError("That isn't a version of Mycodo that passed its tests")
        self._note(to={"commit": commit.name, "committed": commit.date})
        if not self._compared(about_release(release), commit)[0]:
            raise AdminError("That version isn't newer than the one that runs")
        self._line(f"Fetching commit {commit.name[:9]} of {commit.date}")
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        work.chmod(0o700)
        source = work / "source"
        self.github.download(commit, source)
        (source / SOURCE_INFO).write_text(
            json.dumps({"commit": commit.name, "committed": commit.date}), encoding="utf-8"
        )
        # Its own installer: it knows what the new version needs. With the uv this release was built with.
        command = [install.PYTHON, "-B", "-m", "mycodo.admin", "install", "--from-source", ".", "--steps"]
        command += ["--uv", str(release / "uv")]
        if not self._settings().influxdb_token:
            command.append("--no-influxdb")
        try:
            code, complaint = system.follow(command, source, self._installs)
        except BaseException:
            # Ctrl-C, which the installer gets too
            with contextlib.suppress(AdminError):
                self._undo_a_cut()
            raise
        if code == 0:
            return
        reason = complaint.removeprefix("mycodo-admin: ").strip()
        self._undo_a_cut()
        reason = reason or f"The installer ended without saying why ({code})"
        if switch.current(system) == release:
            raise AdminError(reason)
        # The new version runs, and something about it isn't as it should be: its site in nginx
        self._note(remark=reason)

    def _undo_a_cut(self) -> None:
        """Undo what the installer had begun, when it was ended before it could do that itself."""
        with switch.uninterrupted():
            if switch.cut_off(self.system):
                with install.one_at_a_time(self.system):
                    switch.undo_a_cut(self.system, self._line)

    def _installs(self, line: str) -> None:
        """A line the installer wrote."""
        if line.startswith(STEP_MARK):
            self._step(line.removeprefix(STEP_MARK).strip())
        else:
            self._line(line)

    def _settings(self) -> config.Config:
        try:
            return config.load(self.system.path(CONFIG))
        except config.ConfigError as error:
            raise AdminError(str(error)) from None

    @contextlib.contextmanager
    def _one(self, kind: str) -> Iterator[None]:
        """One update at a time, with how it goes and how it ended written down."""
        with one_update(self.system):
            release = switch.current(self.system)
            self._progress = {
                "kind": kind,
                "state": "running",
                "step": STEPS[0] if kind == "update" else "",
                "boot": self.system.boot(),
                "began": _now(),
                "from": _shown(about_release(release)) | {"release": None if release is None else release.name},
                "ran": self._running_devices(),
                "log": [],
            }
            self._save()
            try:
                yield
            except BaseException as error:
                reason = str(error) if isinstance(error, AdminError) else f"{type(error).__name__}: {error}"
                if isinstance(error, KeyboardInterrupt):
                    reason = "It was interrupted"
                if switch.current(self.system) != release:
                    # It had worked by then
                    self._note(state="done", ended=_now(), remark=reason)
                else:
                    # What was stopped by then runs again, with the version before
                    went_back = self._progress["step"] in STEPS[STEPS.index("stopping") :]
                    self._note(state="failed", ended=_now(), reason=reason, went_back=went_back)
                if not isinstance(error, (AdminError, OSError)):
                    raise
            else:
                self._note(state="done", ended=_now())

    def _running_devices(self) -> list[str]:
        """The devices that run now, to tell afterwards which of them don't."""
        with contextlib.suppress(AdminError):
            found = ask_daemon(self.system.path(self._settings().daemon_socket), "/devices") or {}
            return sorted(one for one, how in found.items() if isinstance(how, dict) and how.get("state") == "running")
        return []

    def _line(self, line: str) -> None:
        self._say(line)
        lines = [*self._progress["log"], *(one[:LINE_MOST] for one in line.splitlines())]
        self._note(log=lines[-LINES_MOST:])

    def _step(self, name: str) -> None:
        # A newer version may have steps this one doesn't know
        if name in STEPS:
            self._note(step=name)

    def _note(self, **changes: Any) -> None:
        self._progress |= changes
        self._save()

    def _save(self) -> None:
        # A full disk: how it goes can't be told, and it goes on all the same
        with contextlib.suppress(OSError):
            self._write(PROGRESS, self._progress)

    def _write(self, name: str, what: Mapping[str, Any]) -> None:
        # The folder can only be opened by root and the mycodo user
        write_whole(self._folder / name, json.dumps(what), 0o644)


def _shown(about: Mapping[str, Any]) -> dict[str, Any]:
    return {key: about.get(key) for key in ("version", "commit", "committed")}


def cut_off(system: System, went_back: bool, reason: str) -> None:
    """Write down that the update that was being done was cut off. Nothing when none was."""
    file = system.path(UPDATE_STATE) / PROGRESS
    found, release = _read(file), switch.current(system)
    if found is not None and found.get("state") == "running":
        found |= _ended(found, "" if release is None else release.name, went_back, reason) | {"ended": _now()}
        with contextlib.suppress(OSError):
            write_whole(file, json.dumps(found), 0o644)


@contextlib.contextmanager
def one_update(system: System) -> Iterator[None]:
    import fcntl

    file = system.path(UPDATE_LOCK)
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("w") as opened:
        try:
            fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise AdminError("An update is being done already") from None
        yield


# The service


class _Stopped(Exception):
    pass


class Service:
    """Answers the web interface's requests, one after the other. An update is done meanwhile, in a thread."""

    def __init__(self, updates: Updates, listener: socket.socket, idle: float = IDLE) -> None:
        self._updates, self._listener, self._idle = updates, listener, idle
        self._work: threading.Thread | None = None

    def run(self) -> None:
        """Answer until nobody has asked anything for a while. Its socket goes on listening, and starts it again."""
        self._after_a_cut()
        until = time.monotonic() + self._idle
        while self.busy or time.monotonic() < until:
            if not select.select([self._listener], [], [], 1.0)[0]:
                continue
            connection, _ = self._listener.accept()
            with connection:
                self._answer(connection)
            until = time.monotonic() + self._idle

    @property
    def busy(self) -> bool:
        return self._work is not None and self._work.is_alive()

    def stop(self) -> None:
        """End what's being done. It puts the version before back first, when it was that far."""
        while self.busy:
            assert self._work is not None
            self._updates.system.stop_following()
            self._work.join(1.0)

    def _after_a_cut(self) -> None:
        """Clean up after this service itself was killed in the middle of an update."""
        system = self._updates.system
        try:
            with one_update(system), install.one_at_a_time(system):
                went_back = switch.undo_a_cut(system, logger.warning)
                install.remove_unfinished(system, logger.info)
                cut_off(system, went_back, "It was ended in the middle of it")
        except AdminError as error:
            logger.warning("%s", error)

    def _answer(self, connection: socket.socket) -> None:
        connection.settimeout(REQUEST_TIMEOUT)
        try:
            asked = self._request(connection)
            answer = self._asked(asked) if isinstance(asked, dict) else {"error": "That isn't a request"}
        except AdminError as error:
            answer = {"error": str(error)}
        except (OSError, ValueError, RecursionError):
            # RecursionError: a thousand brackets
            answer = {"error": "That isn't a request"}
        with contextlib.suppress(OSError):
            connection.sendall(json.dumps(answer).encode() + b"\n")

    @staticmethod
    def _request(connection: socket.socket) -> Any:
        got = b""
        until = time.monotonic() + REQUEST_TIMEOUT
        while b"\n" not in got and len(got) <= REQUEST_MOST and time.monotonic() < until:
            part = connection.recv(REQUEST_MOST)
            if not part:
                break
            got += part
        return json.loads(got[:REQUEST_MOST])

    def _asked(self, asked: dict[str, Any]) -> dict[str, Any]:
        if asked == {"ask": "look"}:
            if self.busy:
                raise AdminError("An update is being done")
            logger.info("Looking for a newer version")
            return {"looked": self._updates.look()}
        if asked == {"ask": "back"}:
            return self._begin("Going back to the version before", self._updates.back)
        if set(asked) == {"ask", "commit"} and asked["ask"] == "update":
            commit = asked["commit"]
            if isinstance(commit, str) and COMMIT.fullmatch(commit):
                return self._begin(f"Updating to commit {commit}", lambda: self._updates.update(commit))
        raise ValueError

    def _begin(self, what: str, work: Any) -> dict[str, Any]:
        if self.busy:
            raise AdminError("An update is being done already")
        logger.info("%s", what)
        # The page that asked shows how it goes from the next moment on: not how the last one went
        file = self._updates.system.path(UPDATE_STATE) / PROGRESS
        with one_update(self._updates.system):
            file.unlink(missing_ok=True)
        self._work = threading.Thread(target=self._do, args=(work,), name="update")
        self._work.start()
        until = time.monotonic() + REQUEST_TIMEOUT
        while self.busy and not file.exists() and time.monotonic() < until:
            time.sleep(0.02)
        return {"begun": True}

    def _do(self, work: Any) -> None:
        try:
            how = work()
        except AdminError as error:
            # Another one is being done, from the command line
            logger.error("%s", error)
        except Exception:
            logger.exception("The update ended in an error of Mycodo's own")
        else:
            if how["state"] == "done":
                logger.info("Done")
            else:
                logger.error("%s", how["reason"])


def serve(system: System) -> int:
    """What the mycodo-update service runs: systemd hands it the socket."""
    if not system.is_root():
        raise AdminError("This is what the mycodo-update service runs, as root")
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise AdminError("This is what the mycodo-update service runs. By hand: sudo mycodo-admin update")
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    def told_to_stop(number: int, frame: object) -> None:
        raise _Stopped

    listener = socket.socket(fileno=3)
    service = Service(Updates(system, say=logger.info), listener)
    signal.signal(signal.SIGTERM, told_to_stop)
    try:
        service.run()
    except _Stopped:
        # A second one changes nothing: it's already ending
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        service.stop()
    return 0


async def ask(
    request: Mapping[str, Any], socket_path: Path = Path(UPDATE_SOCKET), timeout: float = 150.0
) -> dict[str, Any]:
    """Ask the service, for the web interface. Raises AdminError with what it says when it can't. Cancelled, it ends
    at once: a web server that's told to stop doesn't wait for GitHub."""
    writer = None
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_unix_connection(str(socket_path))
            writer.write(json.dumps(request).encode() + b"\n")
            await writer.drain()
            answer = json.loads(await reader.read())
    except TimeoutError:
        raise AdminError("The service that updates Mycodo doesn't answer") from None
    except (OSError, ValueError, AttributeError) as error:
        # AttributeError: a system without Unix sockets
        raise AdminError(f"The service that updates Mycodo doesn't answer: {error}") from None
    finally:
        if writer is not None:
            writer.close()
    if not isinstance(answer, dict) or "error" in answer:
        raise AdminError(str(answer["error"]) if isinstance(answer, dict) else "It answered with something else")
    return answer


# The command line


def update(system: System, yes: bool, say: switch.Say = say_aloud) -> int:
    """Look for a newer version and install it, after asking."""
    if not system.is_root():
        raise AdminError("Updating needs root: run it with sudo")
    updates = Updates(system, say=say)
    say("Asking GitHub for the newest version that passed its tests")
    found = updates.look()
    if "error" in found:
        raise AdminError(found["error"])
    if found["state"] != "update":
        say(f"Mycodo {__version__} is up to date: there's no newer commit that passed its tests")
        _say_beyond(found, say)
        return 0
    say(f"There's a newer version: commit {found['commit'][:9]} of {found['committed']}. New in it:")
    for number, title in found["titles"][:TITLES_SHOWN]:
        say(f"  {title} (#{number})")
    if len(found["titles"]) > TITLES_SHOWN or found["cut"]:
        say(f"  and more: https://github.com/{REPOSITORY}/compare/{found['runs']}...{found['commit']}")
    if not found["titles"]:
        say(
            f"  {found['commits']} changes" if found["compared"] else "  (the version that runs isn't one GitHub knows)"
        )
    _say_beyond(found, say)
    if not found["compared"]:
        say("If somebody changed Mycodo's own code here: those changes aren't in it.")
    say(
        "Measuring and Functions stop while it's changed, usually for 10 to 40 seconds. Each output goes to what's set "
        'under "When Mycodo stops", and then to its "Default state". One that\'s held off stays off.'
    )
    if found["settings"] != "no":
        say(
            f"The settings {'are' if found['settings'] == 'yes' else 'may be'} changed for it. A copy of them is made "
            "first."
        )
    if not yes:
        answer = system.ask("Install it? [y/N]")
        if answer is None:
            raise AdminError("There's nobody to ask. To install it without being asked: mycodo-admin update --yes")
        if answer.lower() not in ("y", "yes"):
            say("Nothing was changed")
            return 0
    return _told(updates.update(found["commit"]), say)


def _say_beyond(found: Mapping[str, Any], say: switch.Say) -> None:
    """How far master is beyond what's offered, and why that isn't."""
    beyond = found.get("beyond")
    if not beyond:
        return
    reasons = {"running": "are still running", "failed": "failed"}
    say(
        f"Master is further than {'this update' if found['state'] == 'update' else 'the version that runs here'}: "
        f"the tests of its newest commit, {beyond[0][0][:9]}, "
        f"{reasons.get(beyond[0][3], 'stopped before they were done')}. Not in this version:"
    )
    for _, number, title, _ in beyond:
        say(f"  {title}{f' (#{number})' if number else ''}")
    if found.get("beyond_more"):
        say("  and maybe more")


def back(system: System, yes: bool, say: switch.Say = say_aloud) -> int:
    """Have the version before run again, after asking."""
    if not system.is_root():
        raise AdminError("Going back needs root: run it with sudo")
    found = switch.before(system)
    if found is None:
        raise AdminError("There's no version to go back to: only the one before the last update is kept")
    if not yes:
        answer = system.ask(
            f"Go back to release {found.release}, which ran until {found.at}?\nIf the settings were changed for the "
            "one that runs now, they're again as they were then, and what you changed since is lost. [y/N]"
        )
        if answer is None:
            raise AdminError("There's nobody to ask. To go back without being asked: mycodo-admin update --back --yes")
        if answer.lower() not in ("y", "yes"):
            say("Nothing was changed")
            return 0
    return _told(Updates(system, say=say).back(), say)


def _told(how: Mapping[str, Any], say: switch.Say) -> int:
    if how["state"] == "failed":
        raise AdminError(
            how["reason"] + ("\nThe version before runs again." if how["went_back"] else "\nNothing was changed.")
        )
    if how.get("remark"):
        raise AdminError(f"The new version runs. {how['remark']}")
    return 0
