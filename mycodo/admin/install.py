"""mycodo-admin install and uninstall.

An installation is laid out so that nothing of the user's is ever inside Mycodo's code:

- ``/opt/mycodo/releases/<name>/venv``: one release, Mycodo and its pinned dependencies, owned
  by root and read-only to the service. ``/opt/mycodo/current`` links to the one that runs.
- ``/var/lib/mycodo``: the settings database and everything else the user makes.
- ``/etc/mycodo/mycodo.toml``: this installation's settings, with the InfluxDB token.
- ``mycodo-daemon.service`` and ``mycodo-web.service``: the daemon and the web server, as the
  mycodo user. nginx is in front of the web server, on ``mycodo-web.socket`` (see mycodo.admin.web).

Installing again builds a new release beside the running one and switches to it (see mycodo.admin.switch). If the
daemon or the web server doesn't come up healthy on the new one, or anything else goes wrong once they're stopped,
the release before is put back as it was.
"""

import contextlib
import copy
import json
import os
import shutil
import tomllib
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mycodo import __version__, config
from mycodo.admin import influxdb, switch, web
from mycodo.admin import modules as modules_service
from mycodo.admin.services import UNITS_TEXTS
from mycodo.admin.switch import Step, no_step
from mycodo.admin.system import (
    ADMIN_CACHE,
    ADMIN_LINK,
    CACHE,
    CONFIG,
    CURRENT,
    DAEMON_UNIT,
    DATA,
    ETC,
    INFO,
    LOCK,
    MODULES_IDS,
    MODULES_SOCKET_UNIT,
    MODULES_STATE,
    MODULES_UNIT,
    MODULES_USER,
    MYCODO_8,
    OPERATOR_TOKEN,
    OPT,
    RECOVER_UNIT,
    RELEASES,
    RUN,
    SOURCE_INFO,
    UNITS,
    UPDATE_LOCK,
    UPDATE_SOCKET_UNIT,
    UPDATE_STATE,
    UPDATE_UNIT,
    USER,
    WEB_RUN,
    WEB_SOCKET_UNIT,
    WEB_UNIT,
    AdminError,
    System,
    write_whole,
)
from mycodo.admin.system import say as say_aloud

# The groups that reach hardware on Raspberry Pi OS and Debian. The user joins the ones that exist.
HARDWARE_GROUPS = ("gpio", "i2c", "spi", "dialout", "video", "bluetooth", "plugdev")
# Groups Mycodo 8 put its mycodo user in, which let a module read more of the system than it needs
BROAD_GROUPS = ("root", "adm", "kmem", "sudo")
PYTHON = "/usr/bin/python3"
# Bytes a release needs free, with room to spare
SPACE_NEEDED = 300 * 1024 * 1024
# Bytes free for the settings, on top of a copy of them
SPACE_FOR_DATA = 50 * 1024 * 1024
# The programs Mycodo needs that Debian may not have installed, each with its package. nginx and openssl aren't
# here: they're only needed where Mycodo's site goes into nginx, or where there's no certificate yet.
NEEDED_PROGRAMS: dict[str, str] = {}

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
    # Told which step begins, for whoever shows how far it is
    step: Step = no_step


Say = Callable[[str], None]


def install(system: System, options: Options, say: Say = say_aloud) -> None:
    """Install Mycodo from a checkout of its source, or install it again over a running one."""
    os.umask(0o022)
    uv = _check(system, options)
    with one_at_a_time(system):
        # One that was cut off, on a system that went on running: this one starts from a whole Mycodo
        switch.undo_a_cut(system, say)
        remove_unfinished(system, say)
        _install(system, options, uv, say)


def _install(system: System, options: Options, uv: str, say: Say) -> None:
    _user(system, say)
    _modules_user(system, say)
    _update_folder(system)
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
    previous = switch.current(system)
    options.step("building")
    release = _build_release(system, options.source, uv, say)
    database = system.path(settings.database)
    if options.new_database:
        # A name of its own: these settings are kept until somebody removes them
        aside = switch.aside_for(database, release.name, "aside")
    else:
        aside = switch.aside_for(database, release.name)

    def change_database(database: Path, aside: Path) -> None:
        if not database.exists():
            return
        if options.new_database:
            say(f"Moving the settings database aside, to {aside.name}")
            switch.move_database(database, aside)
        else:
            _upgrade_database(system, release, aside, say)

    units = {
        DAEMON_UNIT: DAEMON_SERVICE,
        **web.units(system),
        **modules_service.units(settings.modules_first_id),
        **UNITS_TEXTS,
    }
    switch.switch(
        system,
        settings,
        release,
        units,
        change_database,
        aside=aside,
        built=True,
        start=not options.no_start,
        say=say,
        step=options.step,
    )
    try:
        _admin_command(system, say)
        _remove_old_releases(system, release, previous, say)
        switch.remove_old_copies(system, database, say)
    except OSError as error:
        # The new release runs: tidying up around it doesn't undo that
        say(f"Not everything could be tidied up after the install: {error}")
    if not options.no_start and not system.run(["systemctl", "start", UPDATE_SOCKET_UNIT], check=False).ok:
        # It isn't started while its service still runs, which is so for a minute after going back to a release
        # without it. Unless that one is doing something: it may be what runs this install.
        if not _is_updating(system):
            system.run(["systemctl", "stop", UPDATE_UNIT], check=False)
        if not system.run(["systemctl", "start", UPDATE_SOCKET_UNIT], check=False).ok:
            say(f"Updating from the web interface doesn't work: {UPDATE_SOCKET_UNIT} didn't start")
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
    if previous is None:
        say("Mycodo sends anonymous statistics once a day. You can turn this off on its System page.")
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
def one_at_a_time(system: System) -> Iterator[None]:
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


def _is_updating(system: System) -> bool:
    """Whether an update is being done (see mycodo.admin.update), which runs an install."""
    import fcntl

    try:
        with system.path(UPDATE_LOCK).open("r") as opened:
            fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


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
    check_space(system)
    check_programs(system)
    if _wants_site(system, options):
        if system.which("nginx") is None:
            raise AdminError(
                "nginx serves the web interface, and it isn't installed. Install it (sudo apt install nginx), "
                "or put the web interface behind a web server of your own with --no-nginx-site"
            )
        web.site_files(system)
    modules_service.check_ids(system, _first_id(system, options))
    return _find_uv(system, options.uv)


def check_space(system: System) -> None:
    """Raises AdminError when a release, or a copy of the settings, wouldn't fit."""
    free = system.free_space(system.path(OPT))
    if free < SPACE_NEEDED:
        raise AdminError(f"A release needs about {SPACE_NEEDED // 2**20} MB in /opt, and {free // 2**20} MB are free")
    data = system.path(_saved(system).get("paths", {}).get("data", DATA))
    database = data / "mycodo.db"
    # A copy, and what the new version makes of the settings meanwhile
    needed = SPACE_FOR_DATA + (2 * database.stat().st_size if database.exists() else 0)
    free = system.free_space(data)
    if free < needed:
        raise AdminError(
            f"The settings are copied before they're changed, which needs about {needed // 2**20} MB in {DATA}, "
            f"and {free // 2**20} MB are free"
        )


def check_programs(system: System) -> None:
    """Raises AdminError, with the command that installs them, when something Mycodo needs from Debian isn't there."""
    missing = {program: package for program, package in NEEDED_PROGRAMS.items() if system.which(program) is None}
    if missing:
        raise AdminError(
            f"Mycodo needs {' and '.join(missing)}, which isn't installed. Nothing was changed. Install it first: "
            f"sudo apt install {' '.join(sorted(set(missing.values())))}"
        )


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


def _update_folder(system: System) -> None:
    """Where an update says how it goes, for the web interface to read: nobody but root can write there."""
    folder = system.path(UPDATE_STATE)
    folder.mkdir(parents=True, exist_ok=True)
    system.own(folder, "root", USER, 0o750)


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


# In uv's cache while a release is built, with what this start of the system is called
BUILDING = "mycodo-builds"


def _build_release(system: System, source: Path, uv: str, say: Say) -> Path:
    about = _about_source(system, source)
    name = _release_name(system, about["commit"])
    release = system.path(RELEASES) / name
    say(f"Building release {name} (this takes a few minutes the first time)")
    release.mkdir(parents=True)
    cache = system.path(ADMIN_CACHE)
    building = cache / BUILDING
    if building.exists() and building.read_text(encoding="ascii", errors="replace") != system.boot():
        # The power was cut in the middle of a build: what uv kept of it can be half written, and it would be
        # taken for whole
        say("The last build was cut off: what was fetched for it is fetched again")
        shutil.rmtree(cache)
    cache.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o700)
    building.write_text(system.boot(), encoding="ascii")
    system.sync()
    try:
        system.run(
            [uv, "sync", "--locked", "--no-dev", "--no-editable", "--compile-bytecode", "--python", PYTHON,
             # Mycodo itself is built again every time: uv would take the build it kept from the
             # last install, which is the code from before unless pyproject.toml changed
             "--reinstall-package", "mycodo",
             # With what's in uv.lock, by its hash: by itself uv takes the newest hatchling there is
             "--group", "build", "--no-build-isolation-package", "mycodo",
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
        written = {"version": __version__, **about, "installed": datetime.now(UTC).isoformat(timespec="seconds")}
        (release / INFO).write_text(json.dumps(written) + "\n", encoding="utf-8")
        _read_only(release)
    except BaseException:
        # Also when it's interrupted: half a release isn't left to be taken for a whole one
        shutil.rmtree(release, ignore_errors=True)
        raise
    finally:
        # What's in the cache is on the disk before it's said to be whole
        system.sync()
        building.unlink(missing_ok=True)
    return release


def _read_only(release: Path) -> None:
    """Nothing in a release can be written by anyone but root (uv leaves a lock file that can)."""
    for folder, _, files in os.walk(release):
        for name in files:
            file = Path(folder) / name
            if not file.is_symlink() and file.stat().st_mode & 0o022:
                file.chmod(file.stat().st_mode & ~0o022)


def _about_source(system: System, source: Path) -> dict[str, str | None]:
    """Which commit of Mycodo's a source is, and its date. None for each where nothing says so."""
    try:
        # Fetched by an update (see mycodo.admin.update)
        fetched = json.loads((source / SOURCE_INFO).read_text(encoding="utf-8"))
        return {"commit": str(fetched["commit"]), "committed": str(fetched["committed"])}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # As the user who owns the checkout: git refuses to read someone else's as root
    asked = system.run(
        ["git", "-C", source, "log", "-1", "--format=%H %cI"], user=os.environ.get("SUDO_USER"), check=False
    )
    commit, _, committed = asked.out.strip().partition(" ")
    if not asked.ok or not commit.isalnum():
        return {"commit": None, "committed": None}
    return {"commit": commit, "committed": committed or None}


def _release_name(system: System, commit: str | None) -> str:
    """dev-<when>-<commit>: a new one every time, so the running release is never changed under the daemon."""
    name = "dev-" + datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    if commit is not None:
        name = f"{name}-{commit[:9]}"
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
    as_it_was = copy.deepcopy(saved)
    database = dict(saved.get("influxdb", {}))
    if options.influxdb_url:
        database["url"] = options.influxdb_url
    if not database.get("token") and not options.no_influxdb:
        access = _influxdb_access(system, options, database.get("url", config.Config().influxdb_url), say)
        database.update(url=access.url, org=access.org, bucket=access.bucket, token=access.token)
        if access.operator_token is not None:
            kept = system.path(OPERATOR_TOKEN)
            write_whole(kept, access.operator_token + "\n", 0o600, lambda new: system.own(new, "root", "root", 0o600))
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
    # Not when it says the same already: what somebody wrote beside the settings by hand stays
    if not file.exists() or saved != as_it_was:
        say(f"Writing {CONFIG}")
        _write_config(system, saved)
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
    with contextlib.suppress(OSError, tomllib.TOMLDecodeError), switch.uninterrupted():
        with file.open("rb") as opened:
            saved = tomllib.load(opened)
        if saved.get("web") == before:
            return
        if before is None:
            saved.pop("web", None)
        else:
            saved["web"] = before
        _write_config(system, saved)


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


def _write_config(system: System, values: dict[str, dict[str, Any]]) -> None:
    """Write the settings file. It holds a token: nobody else can read it at any moment, and it's never half a file."""
    write_whole(system.path(CONFIG), _toml(values), 0o600, lambda new: system.own(new, "root", USER, 0o640))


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


def _upgrade_database(system: System, release: Path, copy: Path, say: Say) -> None:
    """Bring the settings database to the new release's version, by the new release itself. There's a
    copy of it as it was afterwards."""
    system.run([release / "venv/bin/mycodo-daemon", "--upgrade-database", "--copy-to", copy], user=USER)
    if copy.exists():
        say(f"The settings as they were are in {copy.name}")


def _remove_old_releases(system: System, current: Path, previous: Path | None, say: Say) -> None:
    """Kept: the release that runs and the one that ran before it. By name, not by which folder is newest."""
    kept = {current.name} | ({previous.name} if previous is not None else set())
    for folder in sorted(system.path(RELEASES).iterdir()):
        if folder.is_dir() and folder.name not in kept:
            say(f"Removing the old release {folder.name}")
            shutil.rmtree(folder, ignore_errors=True)


def remove_unfinished(system: System, say: Say = say_aloud) -> None:
    """Remove what an install left that was cut off while it built its release: more than 100 MB each time."""
    current, before = switch.current(system), switch.before(system)
    # Without a note of which one ran before, the folders don't say which of them never ran
    if current is not None and before is not None:
        _remove_old_releases(system, current, switch.release_of(system, before.release), say)


def uninstall(system: System, purge: bool = False, say: Say = say_aloud) -> None:
    """Remove Mycodo. The user's data and settings stay unless ``purge`` is given."""
    if not system.is_root():
        raise AdminError("Uninstalling needs root: run it with sudo")
    with one_at_a_time(system):
        # A socket in one command with its service: stopped alone, the service is started again by what arrives
        # on the socket, and then runs on without its unit file. The daemon before the service that runs users'
        # modules: it stops their Outputs through it.
        together = (
            (UPDATE_SOCKET_UNIT, UPDATE_UNIT),
            (WEB_UNIT, WEB_SOCKET_UNIT),
            (DAEMON_UNIT,),
            (MODULES_SOCKET_UNIT, MODULES_UNIT),
            (RECOVER_UNIT,),
        )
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
        for folder in (RUN, WEB_RUN, ADMIN_CACHE, UPDATE_STATE):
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
