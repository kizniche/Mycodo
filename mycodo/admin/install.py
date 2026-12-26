"""mycodo-admin install and uninstall.

An installation is laid out so that nothing of the user's is ever inside Mycodo's code:

- ``/opt/mycodo/releases/<name>/venv``: one release, Mycodo and its pinned dependencies, owned
  by root and read-only to the service. ``/opt/mycodo/current`` links to the one that runs.
- ``/var/lib/mycodo``: the settings database and everything else the user makes.
- ``/etc/mycodo/mycodo.toml``: this installation's settings, with the InfluxDB token.
- ``mycodo-daemon.service`` and ``mycodo-web.service``: the daemon and the web server, as the
  mycodo user. nginx is in front of the web server, on ``mycodo-web.socket`` (see mycodo.admin.web).

Installing again builds a new release beside the running one and switches to it. If the daemon
or the web server doesn't come up healthy on the new one, or anything else goes wrong once they're stopped,
the release before is put back as it was.
"""

import contextlib
import json
import os
import shutil
import signal
import time
import tomllib
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mycodo import config
from mycodo.admin import influxdb, web
from mycodo.admin import modules as modules_service
from mycodo.admin.status import daemon_status, web_ready
from mycodo.admin.system import (
    ADMIN_CACHE,
    ADMIN_LINK,
    CACHE,
    CONFIG,
    CURRENT,
    DAEMON_UNIT,
    DATA,
    ETC,
    LOCK,
    MODULES_IDS,
    MODULES_SOCKET_UNIT,
    MODULES_STATE,
    MODULES_UNIT,
    MODULES_USER,
    MYCODO_8,
    OPERATOR_TOKEN,
    OPT,
    RELEASES,
    RUN,
    UNITS,
    USER,
    WEB_RUN,
    WEB_SOCKET_UNIT,
    WEB_UNIT,
    AdminError,
    System,
)
from mycodo.admin.system import say as say_aloud

# The groups that reach hardware on Raspberry Pi OS and Debian. The user joins the ones that exist.
HARDWARE_GROUPS = ("gpio", "i2c", "spi", "dialout", "video", "bluetooth", "plugdev")
# Groups Mycodo 8 put its mycodo user in, which let a module read more of the system than it needs
BROAD_GROUPS = ("root", "adm", "kmem", "sudo")
PYTHON = "/usr/bin/python3"
# Bytes a release needs free, with room to spare
SPACE_NEEDED = 300 * 1024 * 1024
# Seconds the daemon gets to answer after it's started
HEALTH_TIMEOUT = 90.0
# In the order they're started: the web server asks the daemon
SERVICES = (DAEMON_UNIT, WEB_UNIT)
# Every unit of Mycodo's that's there from when the system starts. The web server's socket is one of its own (see
# mycodo.admin.web). The service that runs users' modules (see mycodo.admin.modules) is started through its
# socket, when the daemon first needs it.
ALL_UNITS = (MODULES_SOCKET_UNIT, DAEMON_UNIT, WEB_SOCKET_UNIT, WEB_UNIT)

DAEMON_SERVICE = f"""\
[Unit]
Description=Mycodo daemon
Documentation=https://kizniche.github.io/Mycodo/
After=network.target influxdb.service {MODULES_SOCKET_UNIT}
# Where users' modules run: reached when the daemon first has one to run. Only after its socket, not after
# the service: ordered after that, a daemon that's being stopped couldn't have it started to stop Outputs.
Wants={MODULES_SOCKET_UNIT}

[Service]
Type=notify
User={USER}
Group={USER}
ExecStart={CURRENT}/venv/bin/mycodo-daemon
# What a library keeps for itself goes where the daemon may write
Environment=HOME={DATA} XDG_CACHE_HOME={CACHE}
# After the daemon has ended, however it ended: a pin stays as it was last set, so every Output is
# set to what it stops as if the daemon didn't get to it. Nothing is done after a stop as it should be.
# (- : what it can't set is in the log, and isn't the service failing)
ExecStopPost=-{CURRENT}/venv/bin/mycodo-daemon --stop-outputs
Restart=on-failure
RestartSec=5
# The daemon tells systemd it's alive every 15 seconds: one that hangs is restarted
WatchdogSec=30
# Made by systemd, owned by the mycodo user
StateDirectory=mycodo
StateDirectoryMode=0750
RuntimeDirectory=mycodo
RuntimeDirectoryMode=0750
CacheDirectory=mycodo
# What the daemon writes is for the mycodo user and group only
UMask=0027
# The daemon runs modules, which are code: it can't become root, and can't write outside its own folders
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes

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
    # The web interface's ports. None: the ones from before, or the first pair that's free.
    http_port: int | None = None
    https_port: int | None = None
    # Whether Mycodo puts its site into nginx. None: as before, which is yes on a first install.
    nginx_site: bool | None = None
    # The site nginx was installed with, which has port 80: True turns it off, False keeps it,
    # None asks whoever runs the install (and leaves it where there's nobody to ask)
    nginx_default_off: bool | None = None
    # The first of the user IDs that users' modules run as. None: the one from before, or the usual one.
    modules_first_id: int | None = None


Say = Callable[[str], None]


def install(system: System, options: Options, say: Say = say_aloud) -> None:
    """Install Mycodo from a checkout of its source, or install it again over a running one."""
    os.umask(0o022)
    uv = _check(system, options)
    with _one_at_a_time(system):
        _install(system, options, uv, say)


def _install(system: System, options: Options, uv: str, say: Say) -> None:
    _user(system, say)
    _modules_user(system, say)
    # Before the release is built: what can be wrong here is quick to find and to put right
    settings, web_before, default_off = _settings(system, options, say)
    try:
        _install_release(system, options, uv, settings, default_off, say)
    except BaseException:
        # nginx has the site it had: the settings that say where the web interface is go back with it
        _web_settings_back(system, web_before)
        raise


def _install_release(
    system: System, options: Options, uv: str, settings: config.Config, default_off: bool, say: Say
) -> None:
    previous = _current(system)
    release = _build_release(system, options.source, uv, say)
    _units(system, settings, say)
    was_running = [
        unit for unit in ALL_UNITS if system.run(["systemctl", "is-active", "--quiet", unit], check=False).ok
    ]
    moved = None
    problem, starting = None, DAEMON_UNIT
    try:
        if was_running:
            say("Stopping the daemon" + (" and the web server" if WEB_UNIT in was_running else ""))
        # Stopped either way: one that's between two restarts isn't active, and would start in the
        # middle of this. Inside the try: Ctrl-C while they stop mustn't leave them stopped.
        _stop(system)
        if options.new_database:
            moved = _move_database_aside(system, settings, release.name, say)
        elif system.path(settings.database).exists():
            database = system.path(settings.database)
            # Before it's done: cut off right after it, the copy still goes back
            moved = database, _aside(database, release.name)
            _upgrade_database(system, release, moved[1], say)
        _switch(system, release)
        if not options.no_start:
            say("Starting the daemon")
            problem = _start(system, settings)
            if problem is None:
                say("Starting the web server")
                starting = WEB_UNIT
                problem = _start_web(system, settings)
    except BaseException:
        # Whatever it was, also Ctrl-C: the system isn't left with its daemon stopped
        _put_back(system, release, previous, moved, was_running, say)
        raise
    if problem is not None:
        log = _log(system, starting)
        _put_back(system, release, previous, moved, was_running, say)
        raise AdminError(f"{problem}\n{log}")
    try:
        _admin_command(system, say)
        _remove_old_releases(system, release, previous, say)
    except OSError as error:
        # The new release runs: tidying up around it doesn't undo that
        say(f"Not everything could be tidied up after the install: {error}")
    unserved = None
    if settings.web_nginx_site:
        try:
            web.set_up_site(
                system,
                settings.web_http_port,
                settings.web_https_port,
                check=not options.no_start,
                say=say,
                default_off=default_off,
            )
        except (AdminError, OSError) as error:
            # The release runs: what's wrong is between nginx and it, and going back wouldn't help
            unserved = error
    else:
        # A site Mycodo put there on an earlier install isn't left behind
        web.remove_site(system, say)
    if options.no_start:
        say(f"Mycodo {release.name} is installed. It isn't started: mycodo-admin service start")
    else:
        say(f"Mycodo {release.name} is installed and running. See: mycodo-admin status")
    if unserved is not None:
        raise AdminError(f"Its web interface isn't served, though: {unserved}")
    if settings.web_nginx_site:
        say(f"The web interface: {web.address(system, settings.web_https_port)}")
    else:
        say(web.own_proxy_help())
    if system.path(MYCODO_8).exists():
        say("Mycodo 8 is installed here too (/opt/Mycodo) and is left as it is.")


@contextlib.contextmanager
def _one_at_a_time(system: System) -> Iterator[None]:
    """Two installs at once would switch and remove each other's releases."""
    import fcntl

    file = system.path(LOCK)
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("w") as opened:
        try:
            fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise AdminError("Another mycodo-admin install or uninstall is running") from None
        yield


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
        raise AdminError(f"A release needs about {SPACE_NEEDED // 2**20} MB in /opt, and {free // 2**20} MB are free")
    if _wants_site(system, options):
        if system.which("nginx") is None:
            raise AdminError(
                "nginx serves the web interface, and it isn't installed. Install it (sudo apt install nginx), "
                "or put the web interface behind a web server of your own with --no-nginx-site"
            )
        web.site_files(system)
    modules_service.check_ids(system, _first_id(system, options))
    return _find_uv(system, options.uv)


def _first_id(system: System, options: Options) -> int:
    """The first user ID for users' modules: as asked, else as the settings have it.

    Raises AdminError for a number that can't be one, before it's written where the daemon reads it, and for
    settings with a mistake in them: the IDs to look at would be a guess.
    """
    asked = options.modules_first_id
    if asked is not None and not config.is_first_id(asked):
        raise AdminError(
            f"--modules-first-id is a user ID from {config.FIRST_ID_LEAST} to {config.FIRST_ID_MOST}, and {asked} isn't"
        )
    first = _saved(system).get("modules", {}).get("first_id", config.Config().modules_first_id)
    return first if asked is None else asked


def _saved(system: System) -> dict[str, dict[str, Any]]:
    """What the settings file has, checked as the daemon checks it. Nothing when there's no file yet."""
    file = system.path(CONFIG)
    if not file.exists():
        return {}
    try:
        # So a mistake in it is said the same way
        config.load(file)
        with file.open("rb") as opened:
            return tomllib.load(opened)
    except config.ConfigError as error:
        raise AdminError(str(error).replace(str(file), CONFIG)) from None
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise AdminError(f"{CONFIG} can't be read: {error}") from None


def _wants_site(system: System, options: Options) -> bool:
    """Whether this install puts Mycodo's site into nginx: as asked, else as the settings have it."""
    if options.nginx_site is not None:
        return options.nginx_site
    try:
        with system.path(CONFIG).open("rb") as opened:
            return tomllib.load(opened).get("web", {}).get("nginx_site") is not False
    except (OSError, tomllib.TOMLDecodeError, AttributeError):
        # No settings yet. A file with a mistake in it is said by the step that reads it.
        return True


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


def _say_new_ids(system: System, first: int, say: Say) -> None:
    """Say which user IDs users' modules run as from now on, and that a device which has one keeps it."""
    say(f"Users' modules run as the user IDs {first} to {first + MODULES_IDS - 1} from now on")
    try:
        have = len(json.loads((system.path(MODULES_STATE) / "ids.json").read_text(encoding="ascii")))
    except (OSError, ValueError, TypeError):
        have = 0
    if have:
        say(
            f"Note: {have} of the devices that run users' modules have a user ID from before, and keep it: what "
            "they wrote belongs to it. Such a device is refused, and says so, once a user of the system has its ID."
        )


def _modules_user(system: System, say: Say) -> None:
    """The user of the service that runs users' modules: in no group but its own. Nothing is its own but the
    folder its modules keep things in, each in a folder only its own user ID can open."""
    if not system.user_exists(MODULES_USER):
        say(f"Creating the {MODULES_USER} user")
        system.run(
            ["useradd", "--system", "--user-group", "--home-dir", "/nonexistent", "--no-create-home",
             "--shell", "/usr/sbin/nologin", MODULES_USER]
        )  # fmt: skip
    # Not systemd's StateDirectory=: see the unit. Others can go through it, and can't list it.
    folder = system.path(MODULES_STATE)
    folder.mkdir(parents=True, exist_ok=True)
    system.own(folder, MODULES_USER, MODULES_USER, 0o711)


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
    broad = [group for group in BROAD_GROUPS if group in has]
    if broad and system.path(MYCODO_8).exists():
        # Mycodo 8 made the user this way and runs as it: left as it is while Mycodo 8 is here
        say(
            f"Note: the {USER} user is also in the groups {', '.join(broad)}, as Mycodo 8 set it up and may need. "
            "Modules can read more of the system through them than they need. They're taken away when Mycodo "
            "is installed where Mycodo 8 isn't."
        )
    elif broad:
        # Left from a Mycodo 8 that's gone: the user has what it needs to reach hardware, and no more
        say(f"Taking the {USER} user out of groups it doesn't need: {', '.join(broad)}")
        for group in broad:
            system.run(["gpasswd", "--delete", USER, group])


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
             # Mycodo itself is built again every time: uv would take the build it kept from the
             # last install, which is the code from before unless pyproject.toml changed
             "--reinstall-package", "mycodo",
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
        # It installs the libraries of users' modules later, in the service for them, which can't reach
        # anyone's home. With the release, so each release goes on with the uv it was built with.
        shutil.copyfile(uv, release / "uv")
        (release / "uv").chmod(0o755)
        _read_only(release)
    except BaseException:
        # Also when it's interrupted: half a release isn't left to be taken for a whole one
        shutil.rmtree(release, ignore_errors=True)
        raise
    return release


def _read_only(release: Path) -> None:
    """Nothing in a release can be written by anyone but root (uv leaves a lock file that can)."""
    for folder, _, files in os.walk(release):
        for name in files:
            file = Path(folder) / name
            if not file.is_symlink() and file.stat().st_mode & 0o022:
                file.chmod(file.stat().st_mode & ~0o022)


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


def _settings(system: System, options: Options, say: Say) -> tuple[config.Config, dict[str, Any] | None, bool]:
    """The installation's settings file, written once. What's in it already is kept.

    Returns the settings, the [web] section as it was before (None when there was none), and whether
    the site nginx was installed with is to be turned off.
    """
    folder, file = system.path(ETC), system.path(CONFIG)
    folder.mkdir(parents=True, exist_ok=True)
    system.own(folder, "root", USER, 0o750)
    saved = _saved(system)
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
    web_before = dict(saved["web"]) if "web" in saved else None
    served = dict(saved.get("web", {}))
    if _wants_site(system, options):
        http, https = web.choose_ports(
            system,
            (options.http_port, options.https_port),
            (served.get("http_port"), served.get("https_port")),
            say,
        )
        served.update(http_port=http, https_port=https)
        served.pop("nginx_site", None)
        default_off = _default_site_off(system, options, http, served, say)
    else:
        served["nginx_site"] = False
        default_off = False
    saved["web"] = served
    if options.modules_first_id is not None:
        usual = config.Config().modules_first_id
        before = saved.get("modules", {}).get("first_id", usual)
        if options.modules_first_id == usual:
            saved.pop("modules", None)
        else:
            saved["modules"] = {"first_id": options.modules_first_id}
        if options.modules_first_id != before:
            _say_new_ids(system, options.modules_first_id, say)
    text = _toml(saved)
    if not file.exists() or file.read_text(encoding="utf-8") != text:
        say(f"Writing {CONFIG}")
        _write_private(file, text)
    system.own(file, "root", USER, 0o640)
    if "nginx_site" not in served:
        # Before the release is built: a system without openssl is told now
        web.certificate(system, say)
    if options.no_influxdb and not database.get("token"):
        say(f"InfluxDB isn't set up: measurements aren't stored until [influxdb] in {CONFIG} has a token")
    try:
        return config.load(file), web_before, default_off
    except config.ConfigError as error:
        raise AdminError(str(error)) from None


def _default_site_off(system: System, options: Options, http: int, served: dict[str, Any], say: Say) -> bool:
    """Whether the site nginx was installed with is turned off for Mycodo's.

    It has port 80 for every name, so it would answer there in place of Mycodo. It's the user's nginx,
    so it's their choice: given with the install, remembered from an earlier one, or asked for now.
    Where there's nobody to ask it's left on, and said.
    """
    if http != 80 or web.stock_default_site(system) is None:
        return False
    choice = options.nginx_default_off
    if choice is None and served.get("keep_nginx_default"):
        choice = False
    if choice is None:
        choice = _ask_about_default_site(system)
    if choice is None:
        say(
            'The site nginx was installed with (its "Welcome to nginx" page) is on port 80, and answers there '
            "in place of Mycodo, which is on https. To turn it off, install again with --disable-nginx-default"
        )
        return False
    if choice:
        served.pop("keep_nginx_default", None)
    else:
        # Not asked again at the next install
        served["keep_nginx_default"] = True
    return choice


def _ask_about_default_site(system: System) -> bool | None:
    """Ask whoever runs the install. None when there's nobody to ask, or no answer that can be read."""
    question = (
        'nginx has the site it was installed with (its "Welcome to nginx" page) on port 80, where it would '
        "answer in place of Mycodo.\n"
        "Turn it off? Its file stays, and uninstalling Mycodo turns it on again. [Y/n]"
    )
    for _ in range(3):
        answer = system.ask(question)
        if answer is None:
            return None
        if answer.lower() in ("", "y", "yes"):
            return True
        if answer.lower() in ("n", "no"):
            return False
        question = "Answer y or n. Turn it off? [Y/n]"
    return None


def _web_settings_back(system: System, before: dict[str, Any] | None) -> None:
    """Put the [web] section of the settings back as it was. The rest stays: an InfluxDB token
    that was made by this install is still the way in."""
    file = system.path(CONFIG)
    with contextlib.suppress(OSError, tomllib.TOMLDecodeError), _uninterrupted():
        with file.open("rb") as opened:
            saved = tomllib.load(opened)
        if saved.get("web") == before:
            return
        if before is None:
            saved.pop("web", None)
        else:
            saved["web"] = before
        _write_private(file, _toml(saved))
        system.own(file, "root", USER, 0o640)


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
        if urllib.parse.urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise AdminError(
                f"--influxdb-recover works on the InfluxDB of this system, and {url} is another one. "
                "Give a token with --influxdb-token-file"
            )
        say("InfluxDB is set up already: stopping it for a moment to make a token for Mycodo")
        token_id, operator = influxdb.recover(system, url)
        try:
            return influxdb.access_with(url, operator)
        finally:
            # It was only for this. If it can't be deleted, the access that was made isn't lost with it.
            try:
                influxdb.delete_token(url, operator, token_id)
            except AdminError as error:
                say(f"The token made for the setup is still in InfluxDB (its ID there: {token_id}): {error}")
    raise AdminError(
        f"InfluxDB at {url} is set up already, so Mycodo needs a way in. One of:\n"
        "  --influxdb-token-file FILE  a file with a token that may create buckets and tokens\n"
        "  --influxdb-recover          make one with InfluxDB's recovery command (stops InfluxDB for a moment)\n"
        "  --no-influxdb               leave it for later"
    )


def _toml(values: dict[str, dict[str, Any]]) -> str:
    lines = ["# Mycodo's settings for this installation. Its services read it when they start.", ""]
    for section, settings in values.items():
        lines.append(f"[{section}]")
        # A JSON string, number or true/false is a TOML one
        lines += [f"{key} = {json.dumps(value)}" for key, value in settings.items()]
        lines.append("")
    return "\n".join(lines)


def _write_private(file: Path, text: str) -> None:
    """Write a file that holds a token: nobody else can read it at any moment."""
    descriptor = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as opened:
        opened.write(text)


def _units(system: System, settings: config.Config, say: Say) -> None:
    changed = False
    texts = {DAEMON_UNIT: DAEMON_SERVICE, **web.units(system), **modules_service.units(settings.modules_first_id)}
    for name, text in texts.items():
        unit = system.path(UNITS) / name
        if not unit.exists() or unit.read_text(encoding="utf-8") != text:
            say(f"Writing {UNITS}/{name}")
            unit.parent.mkdir(parents=True, exist_ok=True)
            unit.write_text(text, encoding="utf-8")
            changed = True
    if changed:
        system.run(["systemctl", "daemon-reload"])
    system.run(["systemctl", "enable", "--quiet", *ALL_UNITS])


def _stop(system: System) -> None:
    """Stop Mycodo: the web server, which asks the daemon, first. With its socket: a request that
    arrives on that would start the web server again."""
    system.run(["systemctl", "stop", WEB_SOCKET_UNIT, WEB_UNIT], check=False)
    system.run(["systemctl", "stop", DAEMON_UNIT], check=False)
    # After the daemon, which has the users' Outputs set to what they stop as through it. Its socket too: the
    # next daemon starts it as its unit file is now, and with the release that runs then.
    system.run(["systemctl", "stop", MODULES_SOCKET_UNIT, MODULES_UNIT], check=False)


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


def _admin_command(system: System, say: Say) -> None:
    """mycodo-admin on everyone's path, as a link to the release that runs."""
    command, target = system.path(ADMIN_LINK), f"{CURRENT}/venv/bin/mycodo-admin"
    if command.is_symlink() and os.readlink(command) == target:
        return
    if command.exists() or command.is_symlink():
        say(f"{ADMIN_LINK} is something else and is left as it is. Mycodo's own is {target}")
        return
    command.parent.mkdir(parents=True, exist_ok=True)
    command.symlink_to(target)


def _aside(database: Path, release: str) -> Path:
    """Where a database goes, or is copied to, before a release changes it. It isn't there yet: going
    back takes what's there for the database as it was."""
    aside = database.with_name(f"{database.name}.before-{release}")
    if aside.exists():
        raise AdminError(f"{aside} is there already, from an install before. Move it somewhere else first")
    return aside


def _upgrade_database(system: System, release: Path, copy: Path, say: Say) -> None:
    """Bring the settings database to the new release's version, by the new release itself. There's a
    copy of it afterwards when something was changed."""
    system.run([release / "venv/bin/mycodo-daemon", "--upgrade-database", "--copy-to", copy], user=USER)
    if copy.exists():
        say(f"The settings database was upgraded. As it was before: {copy.name}")


def _move_database_aside(system: System, settings: config.Config, release: str, say: Say) -> tuple[Path, Path] | None:
    """Returns the database and where it went, when there was one."""
    database = system.path(settings.database)
    if not database.exists():
        return None
    aside = _aside(database, release)
    say(f"Moving the settings database aside, to {aside.name}")
    _move_database(database, aside)
    return database, aside


# A database is up to three files: after a daemon that was killed, its last changes are in the second
_DATABASE_FILES = ("", "-wal", "-shm")


def _move_database(database: Path, to: Path) -> None:
    for extra in _DATABASE_FILES:
        file = database.with_name(database.name + extra)
        if file.exists():
            file.rename(to.with_name(to.name + extra))


def _remove_database(database: Path) -> None:
    for extra in _DATABASE_FILES:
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


def _put_back(
    system: System,
    release: Path,
    previous: Path | None,
    moved: tuple[Path, Path] | None,
    was_running: list[str],
    say: Say,
) -> None:
    """Undo a switch that didn't work: the release before runs again, with the settings it had."""
    # A second Ctrl-C would stop this halfway, which is the worst place to stop
    with _uninterrupted():
        _stop(system)
        if moved is not None and moved[1].exists():
            database, aside = moved
            # What the new release made of it is no use to the one before
            _remove_database(database)
            _move_database(aside, database)
        if previous is None:
            # A first install: there's nothing to go back to. Mycodo is left stopped and isn't
            # started at the next boot either, and the release stays to be looked at.
            system.run(["systemctl", "disable", "--quiet", *ALL_UNITS], check=False)
            say("Mycodo is left stopped")
            return
        say(f"Putting the release before back: {previous.name}")
        _switch(system, previous)
        shutil.rmtree(release, ignore_errors=True)
        if not (previous / "venv/bin/mycodo-web").exists():
            # A release from before the web interface: its service has nothing to run
            system.run(["systemctl", "disable", "--quiet", WEB_SOCKET_UNIT, WEB_UNIT], check=False)
            was_running = [unit for unit in was_running if unit in (DAEMON_UNIT, MODULES_SOCKET_UNIT)]
        if not (previous / "venv/bin/mycodo-modules").exists():
            # And one from before users' modules ran apart. Its unit files go: the daemon's unit wants the socket,
            # so only disabled it would listen again, for a service that has nothing to run.
            system.run(["systemctl", "disable", "--quiet", MODULES_SOCKET_UNIT], check=False)
            for unit in (MODULES_SOCKET_UNIT, MODULES_UNIT):
                (system.path(UNITS) / unit).unlink(missing_ok=True)
            system.run(["systemctl", "daemon-reload"], check=False)
            was_running = [unit for unit in was_running if unit != MODULES_SOCKET_UNIT]
        # The socket of the users' modules, the daemon, then the web server with its socket: each as it
        # was. A socket that listened while its service was stopped listens again.
        web_units = [unit for unit in (WEB_SOCKET_UNIT, WEB_UNIT) if unit in was_running]
        for units in (
            [MODULES_SOCKET_UNIT] if MODULES_SOCKET_UNIT in was_running else [],
            [DAEMON_UNIT] if DAEMON_UNIT in was_running else [],
            web_units,
        ):
            if units and not system.run(["systemctl", "start", *units], check=False).ok:
                say(f"{units[-1]} didn't start either. Its log: journalctl -u {units[-1]} -n 50")


@contextlib.contextmanager
def _uninterrupted() -> Iterator[None]:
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
        for number, before in held.items():
            signal.signal(number, before)


def _remove_old_releases(system: System, current: Path, previous: Path | None, say: Say) -> None:
    """Kept: the release that runs and the one that ran before it. By name, not by which folder is newest."""
    kept = {current.name} | ({previous.name} if previous is not None else set())
    for folder in sorted(system.path(RELEASES).iterdir()):
        if folder.is_dir() and folder.name not in kept:
            say(f"Removing the old release {folder.name}")
            shutil.rmtree(folder, ignore_errors=True)


def uninstall(system: System, purge: bool = False, say: Say = say_aloud) -> None:
    """Remove Mycodo. The user's data and settings stay unless ``purge`` is given."""
    if not system.is_root():
        raise AdminError("Uninstalling needs root: run it with sudo")
    with _one_at_a_time(system):
        # A socket in one command with its service: stopped alone, the service is started again by what arrives
        # on the socket, and then runs on without its unit file. The daemon before the service that runs users'
        # modules: it stops their Outputs through it.
        together = ((WEB_UNIT, WEB_SOCKET_UNIT), (DAEMON_UNIT,), (MODULES_SOCKET_UNIT, MODULES_UNIT))
        groups = [[unit for unit in group if (system.path(UNITS) / unit).exists()] for group in together]
        if any(groups):
            say("Stopping and removing Mycodo's services")
            for units in filter(None, groups):
                system.run(["systemctl", "disable", "--now", "--quiet", *units], check=False)
            for units in groups:
                for unit in units:
                    (system.path(UNITS) / unit).unlink()
            system.run(["systemctl", "daemon-reload"])
        web.remove_site(system, say)
        command = system.path(ADMIN_LINK)
        if command.is_symlink() and os.readlink(command) == f"{CURRENT}/venv/bin/mycodo-admin":
            command.unlink()
        say("Removing /opt/mycodo")
        shutil.rmtree(system.path(OPT), ignore_errors=True)
        for folder in (RUN, WEB_RUN, ADMIN_CACHE):
            shutil.rmtree(system.path(folder), ignore_errors=True)
        if not purge:
            # With what users' modules kept for themselves, where there is any
            kept = f"{DATA}, {MODULES_STATE} and {ETC}" if system.path(MODULES_STATE).exists() else f"{DATA} and {ETC}"
            say(f"Kept: {kept}. To remove them too: mycodo-admin uninstall --purge")
            return
        had_operator_token = system.path(OPERATOR_TOKEN).exists()
        say("Removing the settings and the data")
        # With what users' modules kept for themselves
        for folder in (ETC, DATA, MODULES_STATE):
            shutil.rmtree(system.path(folder), ignore_errors=True)
        if not system.path(MYCODO_8).exists():
            shutil.rmtree(system.path(CACHE), ignore_errors=True)
        say(f"Left as they are: the users {USER} and {MODULES_USER}, and Mycodo's bucket and measurements in InfluxDB")
        if had_operator_token:
            say(
                "The token that could do everything in InfluxDB went with the settings. Installing again "
                "needs a way in: --influxdb-recover or --influxdb-token-file"
            )
