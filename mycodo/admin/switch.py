"""Going from one release to another, and back again.

A switch stops Mycodo, changes its unit files, its settings database and the link to the release that runs, and
starts it. Until the new release answers, the one before can be put back as it was: also after the power was cut in
the middle. For that there's a note on the disk of what's under way, written before the first change and removed
after the last. While it's there, ``mycodo-recover.service`` undoes the switch at the next start of the system,
before Mycodo starts, and the next install does it where the system went on running. So that service is there before
the note is, and until after it, also when one of the two releases doesn't have it. The same goes for the one that
updates Mycodo, which may be what's doing the switch.

What can be put back:

- the unit files: those of the release that's left are kept beside it, in its ``units`` folder;
- the settings database: a copy is made before each switch;
- the release itself: the one that's left stays, for as long as it's the one before.
"""

import contextlib
import json
import os
import re
import shutil
import signal
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar

from mycodo import config
from mycodo.admin.status import daemon_status, web_ready
from mycodo.admin.system import (
    CURRENT,
    DAEMON_UNIT,
    MODULES_SOCKET_UNIT,
    MODULES_UNIT,
    NOTE,
    OPT,
    RECOVER_UNIT,
    RELEASES,
    UNDOER,
    UNITS,
    UPDATE_SOCKET_UNIT,
    UPDATE_UNIT,
    USER,
    WEB_SOCKET_UNIT,
    WEB_UNIT,
    AdminError,
    System,
    unfinished,
    write_whole,
)

T = TypeVar("T")
Say = Callable[[str], None]
# Told which step begins: "stopping", "settings", "starting"
Step = Callable[[str], None]

# What the last switch left, for going back to it
BEFORE = f"{OPT}/before.json"
# Seconds the daemon gets to answer after it's started
HEALTH_TIMEOUT = 90.0
# The units that run Mycodo, all there from when the system starts. The web server's socket is one of its own (see
# mycodo.admin.web). The service that runs users' modules (see mycodo.admin.modules) is started through its
# socket, when the daemon first needs it.
ALL_UNITS = (MODULES_SOCKET_UNIT, DAEMON_UNIT, WEB_SOCKET_UNIT, WEB_UNIT)
# These too, and a switch doesn't stop them: it may be the update service that's doing it
AT_BOOT = (*ALL_UNITS, RECOVER_UNIT, UPDATE_SOCKET_UNIT)
# Every unit file Mycodo has
UNIT_FILES = (*AT_BOOT, MODULES_UNIT, UPDATE_UNIT)
_ALL_BUT_RECOVER = tuple(name for name in UNIT_FILES if name != RECOVER_UNIT)
_AFTER_RECOVER = tuple(name for name in AT_BOOT if name != RECOVER_UNIT)
# What a release may not have, and is only taken away for it once the switch is over. A socket that's listening loses
# that for good when its unit file goes, also if it comes back; and it can't be started while its service runs.
_LEFT_FOR_LAST = (RECOVER_UNIT, UPDATE_SOCKET_UNIT, UPDATE_UNIT)
# How many copies of the settings database are kept
COPIES = 3
# The copies made here, by the name of the release each was made for. Any other file is somebody's own.
_COPY = re.compile(r"\.before-dev-\d{8}-\d{6}(-[0-9a-z]+)?(\.\d+)?")
# What a copy is called while it's made (see mycodo.db.migrate), and what SQLite may have beside it
_HALF_COPY = re.compile(_COPY.pattern + r"\.unfinished(-journal)?")


def no_step(name: str) -> None:
    """For a switch whose steps nobody follows."""


@dataclass(frozen=True)
class UnderWay:
    """A switch that has begun: what's needed to undo it."""

    release: str
    # None on a first install: there's nothing to go back to
    previous: str | None
    # Whether the release was built for this switch, so it's no use when the switch is undone
    built: bool
    database: str
    # Where the settings database is copied or moved to. Whether it's there yet says how far the switch came.
    aside: str
    running: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Before:
    """What the last switch left: the release that can be gone back to."""

    # The release it's the one before of: an older note, or one of a switch that was undone, doesn't count
    of: str
    release: str
    # The settings database as it was then, by its file name. None when there was none.
    copy: str | None
    at: str


def current(system: System) -> Path | None:
    """The release that runs now, if there is one."""
    link = system.path(CURRENT)
    if not link.is_symlink():
        return None
    release = system.path(RELEASES) / Path(os.readlink(link)).name
    return release if release.is_dir() else None


def before(system: System) -> Before | None:
    """The release that ran before the one that runs now, when it can be gone back to."""
    now = current(system)
    found = _read(system.path(BEFORE), Before)
    if now is None or found is None or found.of != now.name or Path(found.release).name != found.release:
        return None
    return found if (system.path(RELEASES) / found.release / "units").is_dir() else None


def under_way(system: System) -> UnderWay | None:
    """The switch that was cut off, if one was. (Or that's being done now: whoever asks has the lock.)"""
    return _read(system.path(NOTE), UnderWay)


def release_of(system: System, name: str) -> Path:
    """The folder of a release, by its name. Never one outside the releases, whatever the name is."""
    return system.path(RELEASES) / Path(name).name


def _read(file: Path, kind: type[T]) -> T | None:
    try:
        return kind(**json.loads(file.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def _is_json(file: Path) -> bool:
    try:
        return isinstance(json.loads(file.read_text(encoding="utf-8")), dict)
    except (OSError, ValueError):
        return False


def switch(
    system: System,
    settings: config.Config,
    release: Path,
    units: Mapping[str, str],
    change_database: Callable[[Path, Path], None],
    *,
    aside: Path,
    built: bool,
    start: bool,
    say: Say,
    step: Step = no_step,
) -> None:
    """Have another release run. When anything goes wrong, or it doesn't come up healthy, the one that ran before
    runs again as it was, and AdminError says why.

    :param units: the unit files of the release, by name. Mycodo's other ones are taken away.
    :param change_database: called while Mycodo is stopped, with the settings database and the place its copy
        goes. What's at that place afterwards is what goes back.
    :param built: the release was built for this, and isn't one that's gone back to: it's removed again when it
        doesn't come up
    """
    previous = current(system)
    was_running = [
        unit for unit in ALL_UNITS if system.run(["systemctl", "is-active", "--quiet", unit], check=False).ok
    ]
    database = system.path(settings.database)
    if previous is not None:
        _keep_units(system, previous)
    note = UnderWay(
        release=release.name,
        previous=None if previous is None else previous.name,
        built=built,
        database=_absolute(system, database),
        aside=_absolute(system, aside),
        running=was_running,
    )
    undoer = release if built or previous is None else previous
    problem, starting = None, DAEMON_UNIT
    try:
        # Said first: whatever goes wrong from here on, Mycodo is stopped and started for it
        step("stopping")
        if RECOVER_UNIT in units:
            _write_units(system, {RECOVER_UNIT: units[RECOVER_UNIT]}, say, only=(RECOVER_UNIT,))
        _begin(system, note, undoer)
        _write_units(system, units, say, only=_ALL_BUT_RECOVER)
        if was_running:
            say("Stopping the daemon" + (" and the web server" if WEB_UNIT in was_running else ""))
        # Stopped either way: one that's between two restarts isn't active, and would start in the
        # middle of this. Inside the try: Ctrl-C while they stop mustn't leave them stopped.
        stop(system)
        step("settings")
        change_database(database, aside)
        _point_to(system, release)
        if start:
            step("starting")
            say("Starting the daemon")
            problem = _start(system, settings)
            if problem is None:
                say("Starting the web server")
                starting = WEB_UNIT
                problem = _start_web(system, settings)
    except BaseException:
        # Whatever it was, also Ctrl-C: the system isn't left with its daemon stopped
        undo(system, note, say)
        raise
    if problem is not None:
        log = _log(system, starting)
        undo(system, note, say)
        raise AdminError(f"{problem}\n{log}")
    with uninterrupted():
        # Going back leaves nothing to go back to: the newer one isn't "before" the older one
        if previous is not None and built:
            left = Before(
                of=release.name,
                release=previous.name,
                copy=aside.name if aside.exists() else None,
                at=datetime.now(UTC).isoformat(timespec="seconds"),
            )
            write_whole(system.path(BEFORE), json.dumps(asdict(left)), 0o644)
        _done(system)
        _drop_the_last(system, units)


def _absolute(system: System, path: Path) -> str:
    """A path as the system has it, without the folder the tests work in."""
    return "/" + path.relative_to(system.root).as_posix()


def _begin(system: System, note: UnderWay, undoer: Path) -> None:
    """From here on a switch that's cut off is undone."""
    link = system.path(UNDOER)
    link.unlink(missing_ok=True)
    link.symlink_to(Path("releases") / undoer.name)
    # The release that was just built is still on its way to the disk: a power cut would leave empty files
    system.sync()
    write_whole(system.path(NOTE), json.dumps(asdict(note)), 0o600)
    # Its name in the folder too, before anything is changed: /var may be on another partition, whose changes reach
    # the disk in an order of their own
    system.sync()


def _done(system: System) -> None:
    system.sync()
    system.path(NOTE).unlink(missing_ok=True)
    system.sync()
    system.path(UNDOER).unlink(missing_ok=True)


def _drop_the_last(system: System, units: Mapping[str, str], at_boot: bool = False) -> None:
    """Take away the units that look after the installation, once there's nothing to undo, where the release that runs
    now doesn't have them. They do no harm, so they may as well stay when that fails."""
    gone = [name for name in _LEFT_FOR_LAST if name not in units and (system.path(UNITS) / name).exists()]
    if not gone:
        return
    if UPDATE_SOCKET_UNIT in gone:
        # Not its service: that may be what's doing this. It ends by itself. When the system starts, it's only about
        # to listen, once this has ended.
        system.run(["systemctl", "stop", *(["--no-block"] if at_boot else []), UPDATE_SOCKET_UNIT], check=False)
    system.run(["systemctl", "disable", "--quiet", *gone], check=False)
    for name in gone:
        with contextlib.suppress(OSError):
            (system.path(UNITS) / name).unlink()
    system.run(["systemctl", "daemon-reload"], check=False)


def cut_off(system: System) -> bool:
    """Whether there's a note of a switch that isn't over. It may be one that this version can't read."""
    return system.path(NOTE).exists()


def undo_a_cut(system: System, say: Say) -> bool:
    """Have a switch that was cut off undone by the newer one of its two releases, as the service at the start of the
    system does: this one may be the older one, which can't know what the newer one changed. Whoever calls this has
    the lock. Returns whether there was one."""
    if not cut_off(system):
        return False
    undoer = system.path(UNDOER) / "venv/bin/mycodo-admin"
    if undoer.exists():
        with uninterrupted():
            try:
                done = system.run([undoer, "recover", "--for-another"], check=False)
            except AdminError as error:
                say(str(error))
            else:
                for line in (*done.out.splitlines(), *done.err.splitlines()):
                    say(line)
        if not cut_off(system):
            return True
    return recover(system, say)


def recover(system: System, say: Say, at_boot: bool = False) -> bool:
    """Undo a switch that was cut off. Returns whether there was one.

    :param at_boot: the system is only just starting: Mycodo isn't running, and is started after this
    """
    note = under_way(system)
    if note is None:
        if _is_json(system.path(NOTE)):
            # Whoever wrote it knows more than this version does. To take it away would leave Mycodo stopped, with
            # nobody to undo it.
            raise AdminError(
                "An update was cut off, and it takes the version it was to to undo it. That's done when the system "
                "starts: restart it"
            )
        # Written whole or not at all, so one that can't be read isn't a switch
        system.path(NOTE).unlink(missing_ok=True)
        return False
    say(f"Changing to release {note.release} was cut off")
    undo(system, note, say, at_boot=at_boot)
    return True


def undo(system: System, note: UnderWay, say: Say, at_boot: bool = False) -> None:
    """Undo a switch that didn't work: the release before runs again, with the settings it had.

    Every part of it can be done twice: it may itself be cut off, and is done again then.
    """
    release = release_of(system, note.release)
    previous = None if note.previous is None else release_of(system, note.previous)
    # A second Ctrl-C would stop this halfway, which is the worst place to stop
    with uninterrupted():
        if not at_boot:
            stop(system)
        _database_back(system.path(note.database), system.path(note.aside))
        if previous is None:
            # A first install: there's nothing to go back to. Mycodo is left stopped and isn't
            # started at the next boot either, and the release stays to be looked at.
            system.run(["systemctl", "disable", "--quiet", *AT_BOOT], check=False)
            say("Mycodo is left stopped")
            _done(system)
            return
        say(f"Putting the release before back: {previous.name}")
        units = kept_units(previous)
        try:
            _write_units(system, units, lambda line: None, only=_ALL_BUT_RECOVER)
        except (AdminError, OSError) as error:
            # It may well run with the ones that are there
            say(f"Its unit files couldn't all be put back: {error}")
        _point_to(system, previous)
        _done(system)
        if RECOVER_UNIT in units:
            # Not needed any more as the newer release has it
            with contextlib.suppress(AdminError, OSError):
                _write_units(system, units, lambda line: None, only=(RECOVER_UNIT,))
        _drop_the_last(system, units, at_boot)
        if note.built and release != previous:
            shutil.rmtree(release, ignore_errors=True)
        if at_boot:
            # What starts now was settled before this ran: a unit that was only put back here isn't among it. Without
            # waiting for them, since they wait for this.
            system.run(
                ["systemctl", "start", "--no-block", *(name for name in _AFTER_RECOVER if name in units)], check=False
            )
            return
        # The socket of the users' modules, the daemon, then the web server with its socket: each as it
        # was. A socket that listened while its service was stopped listens again.
        web_units = [unit for unit in (WEB_SOCKET_UNIT, WEB_UNIT) if unit in note.running]
        for started in (
            [MODULES_SOCKET_UNIT] if MODULES_SOCKET_UNIT in note.running else [],
            [DAEMON_UNIT] if DAEMON_UNIT in note.running else [],
            web_units,
        ):
            if started and not system.run(["systemctl", "start", *started], check=False).ok:
                say(f"{started[-1]} didn't start either. Its log: journalctl -u {started[-1]} -n 50")


def _keep_units(system: System, release: Path) -> None:
    """Keep the unit files as they are now beside the release that runs with them."""
    new, kept = release / "units.new", release / "units"
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir()
    for name in UNIT_FILES:
        file = system.path(UNITS) / name
        if file.is_file():
            shutil.copyfile(file, new / name)
    shutil.rmtree(kept, ignore_errors=True)
    new.rename(kept)


def kept_units(release: Path) -> dict[str, str]:
    """The unit files that a release ran with, by name."""
    folder = release / "units"
    return {name: (folder / name).read_text(encoding="utf-8") for name in UNIT_FILES if (folder / name).is_file()}


def _write_units(system: System, texts: Mapping[str, str], say: Say, only: Sequence[str]) -> None:
    """Have the unit files as a release has them, and take away the ones it doesn't have (but see _LEFT_FOR_LAST).

    :param only: the ones that are looked at
    """
    changed = False
    for name in only:
        unit = system.path(UNITS) / name
        unfinished(unit).unlink(missing_ok=True)
        if name not in texts:
            if unit.exists() and name not in _LEFT_FOR_LAST:
                # Its link too, while systemctl still knows from the file where that is
                system.run(["systemctl", "disable", "--quiet", name], check=False)
                unit.unlink()
                changed = True
        elif not unit.exists() or unit.read_text(encoding="utf-8") != texts[name]:
            say(f"Writing {UNITS}/{name}")
            unit.parent.mkdir(parents=True, exist_ok=True)
            write_whole(unit, texts[name], 0o644)
            changed = True
    if changed:
        system.run(["systemctl", "daemon-reload"])
    if at_boot := [name for name in AT_BOOT if name in texts and name in only]:
        system.run(["systemctl", "enable", "--quiet", *at_boot])


def stop(system: System) -> None:
    """Stop Mycodo: the web server, which asks the daemon, first. With its socket: a request that
    arrives on that would start the web server again."""
    system.run(["systemctl", "stop", WEB_SOCKET_UNIT, WEB_UNIT], check=False)
    system.run(["systemctl", "stop", DAEMON_UNIT], check=False)
    # After the daemon, which has the users' Outputs set to what they stop as through it. Its socket too: the
    # next daemon starts it as its unit file is now, and with the release that runs then.
    system.run(["systemctl", "stop", MODULES_SOCKET_UNIT, MODULES_UNIT], check=False)


def _point_to(system: System, release: Path) -> None:
    """Point ``current`` at a release, in one step: there's never a moment without one."""
    link = system.path(CURRENT)
    new = link.with_name("current.new")
    new.unlink(missing_ok=True)
    new.symlink_to(Path("releases") / release.name)
    new.replace(link)


# The settings database. Its folder is the mycodo user's, and this runs as root: files in it are only renamed and
# removed here, which never follows a link someone put there. What has to be written is written by the user itself.

# A database is up to three files: after a daemon that was killed, its last changes are in the second.
# In the order they're moved: once the database itself is at the new place, all of it is.
_DATABASE_FILES = ("-shm", "-wal", "")


def aside_for(database: Path, release: str, word: str = "before") -> Path:
    """Where a database goes, or is copied to, before a release changes it. It isn't there yet: going
    back takes what's there for the database as it was."""
    aside = database.with_name(f"{database.name}.{word}-{release}")
    if aside.exists():
        raise AdminError(f"{aside} is there already, from an install before. Move it somewhere else first")
    return aside


def move_database(database: Path, to: Path) -> None:
    for extra in _DATABASE_FILES:
        file = database.with_name(database.name + extra)
        if file.exists():
            file.rename(to.with_name(to.name + extra))


def _database_back(database: Path, aside: Path) -> None:
    """Have the database as it was before the switch, as far as the switch came."""
    for extra in (".unfinished", ".unfinished-journal"):
        # A copy that was cut off, as large as the settings
        aside.with_name(aside.name + extra).unlink(missing_ok=True)
    if aside.exists():
        # What the new release made of it is no use to the one before
        for extra in ("-shm", "-wal"):
            database.with_name(database.name + extra).unlink(missing_ok=True)
        # In one step, and before its last changes: cut off here, those are still beside the place it went to
        aside.replace(database)
    for extra in ("-shm", "-wal"):
        file = aside.with_name(aside.name + extra)
        if file.exists():
            file.replace(database.with_name(database.name + extra))


def remove_old_copies(system: System, database: Path, say: Say) -> None:
    """Keep the newest copies of the settings database that were made here, and every one that somebody named."""
    if not database.parent.is_dir():
        return
    copies = []
    for file in sorted(database.parent.iterdir()):
        word = file.name.removeprefix(database.name)
        if word == file.name:
            continue
        if _HALF_COPY.fullmatch(word):
            file.unlink(missing_ok=True)
        elif _COPY.fullmatch(word):
            copies.append(file)
    for copy in copies[:-COPIES]:
        say(f"Removing the old copy of the settings {copy.name}")
        for extra in _DATABASE_FILES:
            copy.with_name(copy.name + extra).unlink(missing_ok=True)


def _start(system: System, settings: config.Config) -> str | None:
    """Start the daemon and wait until it answers. Returns what's wrong when it doesn't."""
    started = system.run(["systemctl", "start", DAEMON_UNIT], check=False)
    if not started.ok:
        return f"The daemon didn't start: {started.err.strip() or started.out.strip()}"
    socket = system.path(settings.daemon_socket)
    until = time.monotonic() + HEALTH_TIMEOUT
    while time.monotonic() < until:
        if daemon_status(socket) is not None:
            return None
        if not system.run(["systemctl", "is-active", "--quiet", DAEMON_UNIT], check=False).ok:
            return "The daemon stopped right after it was started"
        time.sleep(0.5)
    return f"The daemon didn't answer on {settings.daemon_socket} within {HEALTH_TIMEOUT:g} seconds"


def _start_web(system: System, settings: config.Config) -> str | None:
    """Start the web server and wait until it answers on its socket. Returns what's wrong when it doesn't."""
    started = system.run(["systemctl", "start", WEB_UNIT], check=False)
    if not started.ok:
        return f"The web server didn't start: {started.err.strip() or started.out.strip()}"
    socket = system.path(settings.web_socket)
    until = time.monotonic() + HEALTH_TIMEOUT
    while time.monotonic() < until:
        if web_ready(socket):
            return None
        if not system.run(["systemctl", "is-active", "--quiet", WEB_UNIT], check=False).ok:
            return "The web server stopped right after it was started"
        time.sleep(0.5)
    return f"The web server didn't answer on {settings.web_socket} within {HEALTH_TIMEOUT:g} seconds"


def _log(system: System, unit: str) -> str:
    """A service's last lines, which say why it didn't start."""
    asked = system.run(["journalctl", "-u", unit, "-n", "12", "--no-pager", "-o", "cat"], check=False)
    lines = asked.out.strip()
    if not asked.ok or not lines:
        return f"Its log: journalctl -u {unit} -n 50"
    return f"The last lines of its log (journalctl -u {unit}):\n{lines}"


@contextlib.contextmanager
def uninterrupted() -> Iterator[None]:
    """Ctrl-C, a hangup and a kill wait until this is done."""
    held = {}
    for name in ("SIGINT", "SIGHUP", "SIGTERM"):
        number = getattr(signal, name, None)
        if number is not None:
            with contextlib.suppress(ValueError, OSError):
                # ValueError: not the main thread, where signals don't arrive anyway
                held[number] = signal.signal(number, signal.SIG_IGN)
    try:
        yield
    finally:
        for number, handler in held.items():
            signal.signal(number, handler)


# Going back when a release came up, and its user wants the one before after all


def settings_changed(system: System, copy: Path) -> bool:
    """Whether the settings were changed for the release that runs, since the copy was made: the one before
    can't use them then. Asked of the release that runs, as the user the settings are."""
    now = current(system)
    assert now is not None
    asked = system.run([now / "venv/bin/mycodo-daemon", "--settings-changed-since", copy], user=USER)
    return asked.out.strip() != "no"


def go_back(system: System, settings: config.Config, say: Say, step: Step = no_step) -> None:
    """Have the release before run again. When the settings were changed for the one that runs now, they're again
    as they were when it was installed: what was changed since is kept only in a copy."""
    now, found = current(system), before(system)
    if now is None or found is None:
        raise AdminError("There's no version to go back to: only the one before the last update is kept")
    release = system.path(RELEASES) / found.release
    database = system.path(settings.database)
    copy = None if found.copy is None else database.with_name(Path(found.copy).name)
    if copy is not None and not copy.exists():
        raise AdminError(f"{copy.name}, the copy of the settings from before the last update, isn't there any more")
    changed = copy is not None and database.exists() and settings_changed(system, copy)
    # By the time and the release: the same two may be changed between more than once
    aside = aside_for(database, datetime.now(UTC).strftime("dev-%Y%m%d-%H%M%S"))

    def change_database(database: Path, aside: Path) -> None:
        if not database.exists():
            return
        copier: list[str | Path] = [now / "venv/bin/mycodo-daemon", "--copy-database"]
        system.run([*copier, database, "--copy-to", aside], user=USER)
        if changed and copy is not None:
            say(f"The settings are again as they were on {found.at}. As they were until now: {aside.name}")
            for extra in _DATABASE_FILES:
                database.with_name(database.name + extra).unlink(missing_ok=True)
            system.run([*copier, copy, "--copy-to", database], user=USER)

    say(f"Going back to release {release.name}")
    switch(
        system,
        settings,
        release,
        kept_units(release),
        change_database,
        aside=aside,
        built=False,
        start=True,
        say=say,
        step=step,
    )
    try:
        # It says what was before the newer one, which an update brings again
        system.path(BEFORE).unlink(missing_ok=True)
        remove_old_copies(system, database, say)
    except OSError as error:
        # The one before runs: tidying up around it doesn't undo that
        say(f"Not everything could be tidied up after going back: {error}")
    say(f"Mycodo {release.name} runs again")
