"""mycodo-admin install and uninstall.

An installation is laid out so that nothing of the user's is ever inside Mycodo's code:

- ``/opt/mycodo/releases/<name>/venv``: one release, Mycodo and its pinned dependencies, owned
  by root and read-only to the service. ``/opt/mycodo/current`` links to the one that runs.
- ``/var/lib/mycodo``: the settings database and everything else the user makes.
- ``/etc/mycodo/mycodo.toml``: this installation's settings, with the InfluxDB token.
- ``mycodo-daemon.service``: the daemon, as the mycodo user.

Installing again builds a new release beside the running one and switches to it. If the daemon
doesn't come up healthy on the new one, the one before is put back.
"""

import json
import os
import shutil
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mycodo import config
from mycodo.admin import influxdb
from mycodo.admin.status import daemon_status
from mycodo.admin.system import (
    ADMIN_CACHE,
    ADMIN_LINK,
    CACHE,
    CONFIG,
    CURRENT,
    DAEMON_UNIT,
    DATA,
    ETC,
    LOGS,
    OPERATOR_TOKEN,
    OPT,
    RELEASES,
    UNITS,
    USER,
    AdminError,
    System,
)

# The groups that reach hardware on Raspberry Pi OS and Debian. The user joins the ones that exist.
HARDWARE_GROUPS = ("gpio", "i2c", "spi", "dialout", "video", "bluetooth", "plugdev")
PYTHON = "/usr/bin/python3"
# Bytes a release needs free, with room to spare
SPACE_NEEDED = 300 * 1024 * 1024
# Releases kept: the one that runs and the one before it
RELEASES_KEPT = 2
# Seconds the daemon gets to answer after it's started
HEALTH_TIMEOUT = 90.0
MYCODO_8 = "/opt/Mycodo"

DAEMON_SERVICE = f"""\
[Unit]
Description=Mycodo daemon
Documentation=https://kizniche.github.io/Mycodo/
After=network.target influxdb.service

[Service]
Type=notify
User={USER}
Group={USER}
ExecStart={CURRENT}/venv/bin/mycodo-daemon
# What a library keeps for itself goes where the daemon may write
Environment=HOME={DATA} XDG_CACHE_HOME={CACHE}
Restart=on-failure
RestartSec=5
# The daemon tells systemd it's alive every 15 seconds: one that hangs is restarted
WatchdogSec=30
# Made by systemd, owned by the mycodo user
StateDirectory=mycodo
StateDirectoryMode=0750
RuntimeDirectory=mycodo
RuntimeDirectoryMode=0750
# Kept when the daemon stops: the web server's socket is in it too
RuntimeDirectoryPreserve=yes
LogsDirectory=mycodo
CacheDirectory=mycodo
# What the daemon writes is for the mycodo user and group only
UMask=0027
# The daemon runs modules, which are code: it can't become root, and can't write outside its own folders
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
"""


@dataclass(frozen=True)
class Options:
    source: Path
    uv: str | None = None
    # How to get into an InfluxDB that's set up already: with its recovery command, or a token from a file
    influxdb_recover: bool = False
    influxdb_token_file: Path | None = None
    influxdb_url: str | None = None
    no_influxdb: bool = False
    # Start with an empty settings database: the one that's there is moved aside
    new_database: bool = False
    no_start: bool = False


Say = Callable[[str], None]


def install(system: System, options: Options, say: Say = print) -> None:
    """Install Mycodo from a checkout of its source, or install it again over a running one."""
    os.umask(0o022)
    uv = _check(system, options)
    _user(system, say)
    # Before the release is built: what can be wrong here is quick to find and to put right
    settings = _settings(system, options, say)
    release = _build_release(system, options.source, uv, say)
    _unit(system, say)
    previous = _current(system)
    active = system.run(["systemctl", "is-active", "--quiet", DAEMON_UNIT], check=False).ok
    if active:
        say("Stopping the daemon")
        system.run(["systemctl", "stop", DAEMON_UNIT])
    if options.new_database:
        _move_database_aside(system, settings, release.name, say)
    _switch(system, release)
    if options.no_start:
        say(f"Mycodo {release.name} is installed. The daemon isn't started: mycodo-admin service start")
        return
    say("Starting the daemon")
    problem = _start(system, settings)
    if problem is not None:
        if previous is not None and previous != release:
            say(f"The daemon didn't come up on {release.name}: putting {previous.name} back")
            system.run(["systemctl", "stop", DAEMON_UNIT], check=False)
            _switch(system, previous)
            system.run(["systemctl", "start", DAEMON_UNIT], check=False)
            shutil.rmtree(release, ignore_errors=True)
        raise AdminError(f"{problem}\nIts log: journalctl -u {DAEMON_UNIT} -n 50")
    _remove_old_releases(system, release, say)
    say(f"Mycodo {release.name} is installed and its daemon is running. See: mycodo-admin status")
    if system.path(MYCODO_8).exists():
        say("Mycodo 8 is installed here too (/opt/Mycodo) and is left as it is.")


def _check(system: System, options: Options) -> str:
    """Everything that has to be true before anything is changed. Returns the uv program to use."""
    if not system.is_root():
        raise AdminError("Installing needs root: run it with sudo")
    if system.which("systemctl") is None:
        raise AdminError("Mycodo is installed as a systemd service, and this system has no systemctl")
    source = options.source
    for needed in ("pyproject.toml", "uv.lock", "mycodo/__init__.py"):
        if not (source / needed).is_file():
            raise AdminError(f"{source} isn't a checkout of Mycodo's source: it has no {needed}")
    version = system.run([PYTHON, "-c", "import sys; print(sys.version_info >= (3, 11))"], check=False)
    if not version.ok or version.out.strip() != "True":
        raise AdminError(f"Mycodo needs Python 3.11 or newer at {PYTHON}")
    if options.influxdb_token_file is not None and not options.influxdb_token_file.is_file():
        raise AdminError(f"{options.influxdb_token_file} doesn't exist")
    free = system.free_space(system.path(OPT))
    if free < SPACE_NEEDED:
        raise AdminError(
            f"A release needs about {SPACE_NEEDED // 2**20} MB in /opt, and {free // 2**20} MB are free"
        )
    return _find_uv(system, options.uv)


def _find_uv(system: System, given: str | None) -> str:
    """uv builds the release. It's looked for where sudo's own path doesn't reach, too."""
    if given is not None:
        if not Path(given).is_file():
            raise AdminError(f"{given} doesn't exist")
        return given
    candidates = [system.which("uv")]
    invoker = os.environ.get("SUDO_USER")
    if invoker:
        home = Path(os.path.expanduser(f"~{invoker}"))
        candidates += [str(home / ".local/bin/uv"), str(home / ".cargo/bin/uv")]
    candidates += ["/usr/local/bin/uv", "/root/.local/bin/uv"]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise AdminError(
        "uv builds Mycodo's environment, and it isn't installed. Install it "
        "(https://docs.astral.sh/uv/getting-started/installation/) or say where it is with --uv"
    )


def _user(system: System, say: Say) -> None:
    if not system.user_exists(USER):
        say(f"Creating the {USER} user")
        system.run(
            ["useradd", "--system", "--user-group", "--home-dir", DATA, "--no-create-home",
             "--shell", "/usr/sbin/nologin", USER]
        )  # fmt: skip
    has = system.groups_of(USER)
    wanted = [group for group in HARDWARE_GROUPS if system.group_exists(group) and group not in has]
    if wanted:
        say(f"Adding the {USER} user to the groups that reach hardware: {', '.join(wanted)}")
        system.run(["usermod", "--append", "--groups", ",".join(wanted), USER])


def _build_release(system: System, source: Path, uv: str, say: Say) -> Path:
    name = _release_name(system, source)
    release = system.path(RELEASES) / name
    say(f"Building release {name} (this takes a few minutes the first time)")
    release.mkdir(parents=True)
    cache = system.path(ADMIN_CACHE)
    cache.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o700)
    try:
        system.run(
            [uv, "sync", "--locked", "--no-dev", "--no-editable", "--compile-bytecode", "--python", PYTHON,
             "--project", source],
            env={
                "UV_PROJECT_ENVIRONMENT": str(release / "venv"),
                "UV_CACHE_DIR": str(cache),
                # The release stands on its own: nothing in it is a link into the cache
                "UV_LINK_MODE": "copy",
                # The system's Python, which gets Debian's security updates
                "UV_PYTHON_DOWNLOADS": "never",
            },
        )  # fmt: skip
        system.run([release / "venv/bin/mycodo-daemon", "--version"])
    except AdminError:
        shutil.rmtree(release, ignore_errors=True)
        raise
    return release


def _release_name(system: System, source: Path) -> str:
    """dev-<when>-<commit>: a new one every time, so the running release is never changed under the daemon."""
    name = "dev-" + datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    # As the user who owns the checkout: git refuses to read someone else's as root
    asked = system.run(
        ["git", "-C", source, "rev-parse", "--short=9", "HEAD"], user=os.environ.get("SUDO_USER"), check=False
    )
    commit = asked.out.strip()
    if asked.ok and commit.isalnum():
        name = f"{name}-{commit}"
    releases, number = system.path(RELEASES), 2
    unique = name
    while (releases / unique).exists():
        unique, number = f"{name}.{number}", number + 1
    return unique


def _settings(system: System, options: Options, say: Say) -> config.Config:
    """The installation's settings file, written once. What's in it already is kept."""
    folder, file = system.path(ETC), system.path(CONFIG)
    folder.mkdir(parents=True, exist_ok=True)
    system.own(folder, "root", USER, 0o750)
    saved: dict[str, dict[str, str]] = {}
    if file.exists():
        try:
            with file.open("rb") as opened:
                saved = tomllib.load(opened)
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise AdminError(f"{CONFIG} can't be read: {error}") from None
    database = dict(saved.get("influxdb", {}))
    if options.influxdb_url:
        database["url"] = options.influxdb_url
    if not database.get("token") and not options.no_influxdb:
        access = _influxdb_access(system, options, database.get("url", config.Config().influxdb_url), say)
        database.update(url=access.url, org=access.org, bucket=access.bucket, token=access.token)
        if access.operator_token is not None:
            kept = system.path(OPERATOR_TOKEN)
            _write_private(kept, access.operator_token + "\n")
            system.own(kept, "root", "root", 0o600)
    if database:
        saved["influxdb"] = database
    text = _toml(saved)
    if not file.exists() or file.read_text(encoding="utf-8") != text:
        say(f"Writing {CONFIG}")
        _write_private(file, text)
    system.own(file, "root", USER, 0o640)
    if options.no_influxdb and not database.get("token"):
        say(f"InfluxDB isn't set up: measurements aren't stored until [influxdb] in {CONFIG} has a token")
    try:
        return config.load(file)
    except config.ConfigError as error:
        raise AdminError(str(error)) from None


def _influxdb_access(system: System, options: Options, url: str, say: Say) -> influxdb.Access:
    if not influxdb.reachable(url):
        raise AdminError(
            f"InfluxDB doesn't answer at {url}. Install InfluxDB 2 and start it, say where it is with "
            "--influxdb-url, or leave it for later with --no-influxdb"
        )
    if influxdb.never_set_up(url):
        say(f"Setting up InfluxDB at {url}")
        return influxdb.first_setup(url)
    if options.influxdb_token_file is not None:
        say(f"Making Mycodo's bucket and token in InfluxDB at {url}")
        try:
            operator = options.influxdb_token_file.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise AdminError(f"{options.influxdb_token_file} can't be read: {error}") from None
        return influxdb.access_with(url, operator)
    if options.influxdb_recover:
        say("InfluxDB is set up already: stopping it for a moment to make a token for Mycodo")
        token_id, operator = influxdb.recover(system, url)
        try:
            return influxdb.access_with(url, operator)
        finally:
            # It was only for this
            influxdb.delete_token(url, operator, token_id)
    raise AdminError(
        f"InfluxDB at {url} is set up already, so Mycodo needs a way in. One of:\n"
        "  --influxdb-token-file FILE  a file with a token that may create buckets and tokens\n"
        "  --influxdb-recover          make one with InfluxDB's recovery command (stops InfluxDB for a moment)\n"
        "  --no-influxdb               leave it for later"
    )


def _toml(values: dict[str, dict[str, str]]) -> str:
    lines = ["# Mycodo's settings for this installation. The mycodo-daemon service reads it when it starts.", ""]
    for section, settings in values.items():
        lines.append(f"[{section}]")
        # A JSON string is a TOML string
        lines += [f"{key} = {json.dumps(value)}" for key, value in settings.items()]
        lines.append("")
    return "\n".join(lines)


def _write_private(file: Path, text: str) -> None:
    """Write a file that holds a token: nobody else can read it at any moment."""
    descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as opened:
        opened.write(text)


def _unit(system: System, say: Say) -> None:
    unit = system.path(UNITS) / DAEMON_UNIT
    if not unit.exists() or unit.read_text(encoding="utf-8") != DAEMON_SERVICE:
        say(f"Writing {UNITS}/{DAEMON_UNIT}")
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(DAEMON_SERVICE, encoding="utf-8")
        system.run(["systemctl", "daemon-reload"])
    system.run(["systemctl", "enable", "--quiet", DAEMON_UNIT])


def _current(system: System) -> Path | None:
    """The release that runs now, if there is one."""
    link = system.path(CURRENT)
    if not link.is_symlink():
        return None
    release = system.path(RELEASES) / Path(os.readlink(link)).name
    return release if release.is_dir() else None


def _switch(system: System, release: Path) -> None:
    """Point ``current`` at a release, in one step: there's never a moment without one."""
    link = system.path(CURRENT)
    new = link.with_name("current.new")
    new.unlink(missing_ok=True)
    new.symlink_to(Path("releases") / release.name)
    new.replace(link)
    command = system.path(ADMIN_LINK)
    if not command.is_symlink():
        command.parent.mkdir(parents=True, exist_ok=True)
        command.symlink_to(f"{CURRENT}/venv/bin/mycodo-admin")


def _move_database_aside(system: System, settings: config.Config, release: str, say: Say) -> None:
    database = system.path(settings.database)
    if database.exists():
        aside = database.with_name(f"{database.name}.before-{release}")
        say(f"Moving the settings database aside, to {aside.name}")
        database.rename(aside)
        for extra in ("-wal", "-shm"):
            database.with_name(database.name + extra).unlink(missing_ok=True)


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


def _remove_old_releases(system: System, current: Path, say: Say) -> None:
    releases = sorted(
        (folder for folder in system.path(RELEASES).iterdir() if folder.is_dir()),
        key=lambda folder: folder.stat().st_mtime,
        reverse=True,
    )
    kept = [current, *[folder for folder in releases if folder != current]][:RELEASES_KEPT]
    for folder in releases:
        if folder not in kept:
            say(f"Removing the old release {folder.name}")
            shutil.rmtree(folder, ignore_errors=True)


def uninstall(system: System, purge: bool = False, say: Say = print) -> None:
    """Remove Mycodo. The user's data and settings stay unless ``purge`` is given."""
    if not system.is_root():
        raise AdminError("Uninstalling needs root: run it with sudo")
    unit = system.path(UNITS) / DAEMON_UNIT
    if unit.exists():
        say("Stopping and removing the daemon's service")
        system.run(["systemctl", "disable", "--now", "--quiet", DAEMON_UNIT], check=False)
        unit.unlink()
        system.run(["systemctl", "daemon-reload"])
    command = system.path(ADMIN_LINK)
    if command.is_symlink():
        command.unlink()
    say("Removing /opt/mycodo")
    shutil.rmtree(system.path(OPT), ignore_errors=True)
    for folder in ("/run/mycodo", ADMIN_CACHE):
        shutil.rmtree(system.path(folder), ignore_errors=True)
    if purge:
        say("Removing the settings and the data")
        for folder in (ETC, DATA):
            shutil.rmtree(system.path(folder), ignore_errors=True)
        if system.path(MYCODO_8).exists():
            # Mycodo 8 keeps its logs in the same folder
            say(f"Left as they are, because Mycodo 8 is installed here and uses them too: {LOGS} and {CACHE}")
        else:
            for folder in (LOGS, CACHE):
                shutil.rmtree(system.path(folder), ignore_errors=True)
        say(f"Left as they are: the {USER} user, and the measurements in InfluxDB")
    else:
        say(f"Kept: {DATA} and {ETC}. To remove them too: mycodo-admin uninstall --purge")
