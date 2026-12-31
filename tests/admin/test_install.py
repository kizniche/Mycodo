"""mycodo-admin install, uninstall, status and service, on a stand-in system."""

import dataclasses
import os
import re
import stat
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from mycodo.admin import install, status, switch
from mycodo.admin.cli import main
from mycodo.admin.system import AdminError, Result
from tests.admin.conftest import COMMIT, DAEMON, linux

HERE = Path(__file__).parents[2]
STOP, START = "systemctl stop mycodo-daemon.service", "systemctl start mycodo-daemon.service"
# The web server is stopped with its socket: a request on that would start it again
STOP_WEB, START_WEB = "systemctl stop mycodo-web.socket mycodo-web.service", "systemctl start mycodo-web.service"
# On the way back, the web server and its socket are started as they were
WEB_BACK = "systemctl start mycodo-web.socket mycodo-web.service"
UNITS = (
    "mycodo-modules.socket mycodo-daemon.service mycodo-web.socket mycodo-web.service mycodo-recover.service "
    "mycodo-update.socket"
)
# The one that undoes a cut is enabled before the others
ENABLE = f"systemctl enable --quiet {UNITS.replace(' mycodo-recover.service', '')}"
# After the daemon, which stops the users' Outputs through it: the service that runs users' modules
STOP_MODULES = "systemctl stop mycodo-modules.socket mycodo-modules.service"
MODULES_USER = (
    "useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin mycodo-modules"
)


def releases(system):
    return sorted(folder.name for folder in system.path("/opt/mycodo/releases").iterdir())


def current(system):
    return os.readlink(system.path("/opt/mycodo/current")).removeprefix("releases/")


def settings(system):
    return tomllib.loads(system.path("/etc/mycodo/mycodo.toml").read_text(encoding="utf-8"))


def quiet(line):
    pass


@linux
def test_a_first_install_lays_out_the_installation(system, ready, influx):
    said = []
    install.install(system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url), said.append)

    # The mycodo user, in the groups that reach hardware and exist here
    assert system.ran("useradd") == [
        "useradd --system --user-group --home-dir /var/lib/mycodo --no-create-home --shell /usr/sbin/nologin mycodo",
        # And the one that users' modules are run by: in no group, so it reaches no hardware by itself
        MODULES_USER,
    ]
    assert system.users["mycodo"] == {"mycodo", "gpio", "i2c", "spi", "dialout", "video"}
    assert system.users["mycodo-modules"] == {"mycodo-modules"}

    # One release, built from the lock file with the system's Python, and current points at it
    (release,) = releases(system)
    assert release.startswith("dev-") and release.endswith("-616174814")
    sync = system.commands.index(next(words for words in system.commands if words[1:2] == ["sync"]))
    assert system.commands[sync][1:] == [
        "sync", "--locked", "--no-dev", "--no-editable", "--compile-bytecode", "--python", "/usr/bin/python3",
        # Without this uv installs the build it kept from the last install: the code from before
        "--reinstall-package", "mycodo",
        # And hatchling, which builds it, comes from the lock file too
        "--group", "build", "--no-build-isolation-package", "mycodo",
        "--project", str(ready.source),
    ]  # fmt: skip
    venv = system.path(f"/opt/mycodo/releases/{release}/venv")
    assert system.environments[sync]["UV_PROJECT_ENVIRONMENT"] == str(venv)
    assert system.environments[sync]["UV_PYTHON_DOWNLOADS"] == "never"
    # And uv itself is in the release, for the libraries of users' modules
    assert stat.S_IMODE((venv.parent / "uv").stat().st_mode) == 0o755 or sys.platform == "win32"
    assert system.environments[sync]["UV_CACHE_DIR"] == str(system.path("/var/cache/mycodo-admin"))
    assert current(system) == release
    assert os.readlink(system.path("/usr/local/bin/mycodo-admin")) == "/opt/mycodo/current/venv/bin/mycodo-admin"
    # Nothing in the release can be written by anyone but root, and the downloads it's built from are root's own
    assert (venv / ".lock").stat().st_mode & 0o022 == 0
    assert system.path("/var/cache/mycodo-admin").stat().st_mode & 0o077 == 0

    # InfluxDB was new: Mycodo set it up, and the daemon's token reaches its bucket only
    saved = settings(system)["influxdb"]
    assert (saved["url"], saved["org"], saved["bucket"]) == (influx.url, "mycodo", "mycodo")
    token = influx.tokens[saved["token"]]
    assert not token.get("operator")
    assert [(p["action"], p["resource"]["id"]) for p in token["permissions"]] == [
        ("read", influx.buckets["mycodo"]["id"]),
        ("write", influx.buckets["mycodo"]["id"]),
    ]
    operator = system.path("/etc/mycodo/influxdb-operator-token").read_text(encoding="utf-8").strip()
    assert influx.tokens[operator]["operator"]
    # Who may read what holds a token
    assert system.owned["etc/mycodo"] == ("root", "mycodo", 0o750)
    assert system.owned["etc/mycodo/mycodo.toml"] == ("root", "mycodo", 0o640)
    assert system.owned["etc/mycodo/influxdb-operator-token"] == ("root", "root", 0o600)

    # The service: as the mycodo user, enabled and started
    unit = system.path("/etc/systemd/system/mycodo-daemon.service").read_text(encoding="utf-8")
    assert "User=mycodo\n" in unit and "ExecStart=/opt/mycodo/current/venv/bin/mycodo-daemon\n" in unit
    assert "Type=notify\n" in unit and "WatchdogSec=30\n" in unit and "StateDirectory=mycodo\n" in unit
    # /var/log/mycodo is Mycodo 8's: the service isn't given it
    assert "LogsDirectory" not in unit
    assert system.ran("systemctl")[-17:] == [
        "systemctl is-active --quiet mycodo-modules.socket",
        "systemctl is-active --quiet mycodo-daemon.service",
        "systemctl is-active --quiet mycodo-web.socket",
        "systemctl is-active --quiet mycodo-web.service",
        # What undoes a cut comes first, before there's anything to undo
        "systemctl daemon-reload",
        "systemctl enable --quiet mycodo-recover.service",
        "systemctl daemon-reload",
        ENABLE,
        # The web server asks the daemon: it's stopped first and started last
        STOP_WEB,
        STOP,
        STOP_MODULES,
        START,
        START_WEB,
        "systemctl start mycodo-update.socket",
        "systemctl is-active --quiet nginx",
        "systemctl is-enabled --quiet nginx",
        "systemctl reload nginx",
    ]
    assert said[-3:] == [
        "Mycodo sends anonymous statistics once a day. You can turn this off on its System page.",
        f"Mycodo {release} is installed and running. See: mycodo-admin status",
        "The web interface: https://growbox/",
    ]
    # Nothing that was said holds a token
    assert saved["token"] not in "\n".join(said) and operator not in "\n".join(said)


@linux
def test_installing_again_switches_to_a_new_release_and_keeps_the_one_before(system, ready, influx):
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url)
    install.install(system, options, quiet)
    first, token = releases(system)[0], settings(system)["influxdb"]["token"]
    asked = len(influx.requests)
    system.answers["git -C"] = Result(0, "aaaaaaaaa\n", "")
    said = []
    install.install(system, options, said.append)
    second = current(system)
    assert second != first and releases(system) == sorted([first, second])
    # The daemon was stopped for the switch, and the settings and the token are the ones from before
    assert "Stopping the daemon and the web server" in said and "Writing /etc/mycodo/mycodo.toml" not in said
    assert settings(system)["influxdb"]["token"] == token and len(influx.requests) == asked
    assert len(system.ran("useradd")) == 2
    # Said once, not at each update
    assert not any("anonymous statistics" in line for line in said)
    # A third: the oldest goes
    system.answers["git -C"] = Result(0, "bbbbbbbbb\n", "")
    install.install(system, options, said.append)
    assert releases(system) == sorted([second, current(system)])
    assert f"Removing the old release {first}" in said


def test_the_lock_file_has_what_builds_mycodo():
    with (HERE / "pyproject.toml").open("rb") as opened:
        project = tomllib.load(opened)
    assert [re.match(r"[\w-]+", one).group() for one in project["dependency-groups"]["build"]] == project[
        "build-system"
    ]["requires"]
    with (HERE / "uv.lock").open("rb") as opened:
        locked = {one["name"]: one for one in tomllib.load(opened)["package"]}
    waiting, seen = ["hatchling"], set()
    while waiting:
        name = waiting.pop()
        seen.add(name)
        assert all(wheel["hash"].startswith("sha256:") for wheel in locked[name]["wheels"])
        waiting += [one["name"] for one in locked[name].get("dependencies", ()) if one["name"] not in seen]
    assert "pluggy" in seen


@linux
def test_the_settings_file_is_only_written_when_something_changes(system, ready, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    file = system.path("/etc/mycodo/mycodo.toml")
    # Edited by hand, with a remark, and in an order of its own
    file.write_text("# The one in the shed\n" + file.read_text(encoding="utf-8") + "\n\n", encoding="utf-8")
    text = file.read_text(encoding="utf-8")
    install.install(system, options, quiet)
    assert file.read_text(encoding="utf-8") == text

    # And a disk that's full while it's written doesn't cost what was in it
    def full(*arguments):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space left"):
        install.install(system, dataclasses.replace(options, https_port=9443), quiet)
    monkeypatch.undo()
    assert file.read_text(encoding="utf-8") == text and system.owned["etc/mycodo/mycodo.toml"][2] == 0o640


@linux
def test_what_a_build_fetched_isnt_used_again_after_a_power_cut(system, ready, influx, monkeypatch):
    """uv puts a file under its name when it's written, and not when it's on the disk: a cut leaves it empty."""
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url)
    install.install(system, options, quiet)
    cache = system.path("/var/cache/mycodo-admin")
    mark, fetched = cache / install.BUILDING, cache / "a wheel"
    assert not mark.exists()
    fetched.write_text("half", encoding="utf-8")
    run, marked = system.run, []

    def look(command, **more):
        if "sync" in command[1:2]:
            marked.append((mark.read_text(encoding="ascii"), system.commands[-1], fetched.exists()))
        return run(command, **more)

    monkeypatch.setattr(system, "run", look)
    # Killed in the middle, on a system that went on running: what's there is whole
    mark.write_text(system.boot(), encoding="ascii")
    install.install(system, options, quiet)
    # The mark is on the disk before anything is fetched
    assert marked == [(system.boot(), ["sync"], True)] and not mark.exists()
    mark.write_text("the start before", encoding="ascii")
    said = []
    install.install(system, options, said.append)
    assert marked[1] == (system.boot(), ["sync"], False) and not mark.exists()
    assert any("cut off" in line for line in said)


@linux
def test_a_release_that_was_never_finished_is_removed(system, ready, influx):
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url)
    install.install(system, options, quiet)
    unfinished = system.path("/opt/mycodo/releases/dev-cut-off")
    unfinished.mkdir()
    # Nothing says yet which release ran before: it could be this one
    install.remove_unfinished(system, quiet)
    assert unfinished.exists()
    install.install(system, options, quiet)
    install.install(system, options, quiet)
    kept = releases(system)
    unfinished.mkdir(exist_ok=True)
    install.remove_unfinished(system, quiet)
    assert releases(system) == kept and len(kept) == 2 and not unfinished.exists()


def test_a_daemon_that_doesnt_come_up_puts_the_release_before_back(system, ready, influx, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url)
    install.install(system, options, quiet)
    (first,) = releases(system)
    monkeypatch.setattr(switch, "daemon_status", lambda socket: None)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    system.answers["journalctl -u mycodo-daemon.service"] = Result(0, "ERROR The settings database is at 0002\n", "")
    said = []
    with pytest.raises(AdminError, match="didn't answer on /run/mycodo/daemon.sock within 0.2 seconds") as error:
        install.install(system, options, said.append)
    # Why is said with it: the daemon's own last lines
    log = "The last lines of its log (journalctl -u mycodo-daemon.service):\nERROR The settings database is at 0002"
    assert log in str(error.value)
    assert current(system) == first and releases(system) == [first]
    assert said[-1] == f"Putting the release before back: {first}"
    assert system.ran("systemctl")[-2:] == [START, WEB_BACK] and system.runs


@linux
def test_going_back_also_puts_the_settings_back(system, ready, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    (first,) = releases(system)
    database = system.path("/var/lib/mycodo/mycodo.db")
    database.parent.mkdir(parents=True)
    database.write_text("the user's settings", encoding="utf-8")
    # After a daemon that was killed, its last changes are in this second file
    database.with_name("mycodo.db-wal").write_text("the last changes", encoding="utf-8")

    def new_daemon_makes_its_database(words, env):
        if " ".join(words) == START and current(system) != first:
            database.write_text("tables of the new release", encoding="utf-8")
            database.with_name("mycodo.db-wal").write_text("", encoding="utf-8")

    system.effects.append(new_daemon_makes_its_database)
    monkeypatch.setattr(switch, "daemon_status", lambda socket: None)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    with pytest.raises(AdminError, match="didn't answer"):
        install.install(
            system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, new_database=True), quiet
        )
    # The release before runs again with the database it had, not the one the new release made
    assert current(system) == first and system.runs
    assert database.read_text(encoding="utf-8") == "the user's settings"
    assert database.with_name("mycodo.db-wal").read_text(encoding="utf-8") == "the last changes"
    assert sorted(file.name for file in database.parent.iterdir()) == ["mycodo.db", "mycodo.db-wal"]


@linux
def test_an_install_brings_the_database_to_the_new_release(system, ready, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    (first,) = releases(system)
    database = system.path("/var/lib/mycodo/mycodo.db")
    # The first install had none: the daemon makes it
    assert not any("--upgrade-database" in words for words in system.commands)
    database.parent.mkdir(parents=True)
    database.write_text("as before", encoding="utf-8")

    def new_release_upgrades(words, env):
        if "--upgrade-database" in words:
            # By the new release itself, while Mycodo is stopped, before it's the one that runs
            assert not system.active and f"/{current(system)}/" not in words[0]
            Path(words[words.index("--copy-to") + 1]).write_text(database.read_text("utf-8"), encoding="utf-8")
            database.write_text("upgraded", encoding="utf-8")

    system.effects.append(new_release_upgrades)
    # It doesn't come up: the release before has the database it can read
    answers = switch.daemon_status
    monkeypatch.setattr(switch, "daemon_status", lambda socket: None)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    with pytest.raises(AdminError, match="didn't answer"):
        install.install(system, options, quiet)
    assert current(system) == first and system.runs and database.read_text(encoding="utf-8") == "as before"
    assert [file.name for file in database.parent.iterdir()] == ["mycodo.db"]
    # It does: a copy of the database as it was stays
    monkeypatch.setattr(switch, "daemon_status", answers)
    said = []
    install.install(system, options, said.append)
    assert database.read_text(encoding="utf-8") == "upgraded"
    (copy,) = [file for file in database.parent.iterdir() if file != database]
    assert copy.name == f"mycodo.db.before-{current(system)}" and copy.read_text(encoding="utf-8") == "as before"
    assert f"The settings as they were are in {copy.name}" in said
    assert any(words[0] == "as:mycodo" and "--upgrade-database" in words for words in system.commands)
    # The newest three copies are kept, and every file that somebody named
    own = database.with_name("mycodo.db.before-I-moved-it")
    own.write_text("mine", encoding="utf-8")
    for _ in range(4):
        install.install(system, options, said.append)
    copies = sorted(file.name for file in database.parent.iterdir() if file not in (database, own))
    assert len(copies) == 3 and copies[-1] == f"mycodo.db.before-{current(system)}" and own.exists()
    assert f"Removing the old copy of the settings {copy.name}" in said


@linux
def test_a_copy_from_an_install_before_isnt_taken_for_this_ones(system, ready, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    database = system.path("/var/lib/mycodo/mycodo.db")
    database.parent.mkdir(parents=True)
    database.write_text("now", encoding="utf-8")
    build = install._build_release

    def builds(*given):
        release = build(*given)
        database.with_name(f"mycodo.db.before-{release.name}").write_text("long ago", encoding="utf-8")
        return release

    monkeypatch.setattr(install, "_build_release", builds)
    with pytest.raises(AdminError, match="is there already, from an install before"):
        install.install(system, options, quiet)
    assert database.read_text(encoding="utf-8") == "now" and system.runs


@linux
def test_an_interrupted_build_leaves_nothing_behind(system, ready):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    (first,) = releases(system)

    def interrupt(words, env):
        if words[1:2] == ["sync"]:
            (Path(env["UV_PROJECT_ENVIRONMENT"]) / "half").mkdir(parents=True)
            raise KeyboardInterrupt

    system.effects.insert(0, interrupt)
    system.commands.clear()
    with pytest.raises(KeyboardInterrupt):
        install.install(system, options, quiet)
    system.effects.remove(interrupt)
    # No half release, and the daemon went on running on the one it had
    assert releases(system) == [first] and current(system) == first and system.runs
    assert not system.ran("systemctl")
    # The next install keeps the release that ran before it, whichever folder is newest
    system.path("/opt/mycodo/releases/left-by-something-else").mkdir()
    said = []
    install.install(system, options, said.append)
    assert releases(system) == sorted([first, current(system)])
    assert "Removing the old release left-by-something-else" in said


@linux
def test_whatever_goes_wrong_after_the_daemon_is_stopped_it_runs_again(system, ready, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    (first,) = releases(system)
    points_to = switch._point_to

    def fails_once(system, release):
        if release.name != first:
            raise OSError("No space left on device")
        points_to(system, release)

    monkeypatch.setattr(switch, "_point_to", fails_once)
    with pytest.raises(OSError, match="No space left"):
        install.install(system, options, quiet)
    assert current(system) == first and releases(system) == [first]
    assert system.ran("systemctl")[-2:] == [START, WEB_BACK] and system.runs
    monkeypatch.setattr(switch, "_point_to", points_to)

    # Something else where mycodo-admin's link goes doesn't stop an install
    command = system.path("/usr/local/bin/mycodo-admin")
    command.unlink()
    command.write_text("someone's own script", encoding="utf-8")
    said = []
    install.install(system, options, said.append)
    assert system.runs and command.read_text(encoding="utf-8") == "someone's own script"
    assert any(line.startswith("/usr/local/bin/mycodo-admin is something else") for line in said)
    # And uninstalling leaves it too
    install.uninstall(system, say=quiet)
    assert command.exists()


@linux
def test_a_terminal_that_has_gone_away_doesnt_stop_the_way_back(system, ready, monkeypatch):
    from mycodo.admin import system as system_module

    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    (first,) = releases(system)
    monkeypatch.setattr(switch, "daemon_status", lambda socket: None)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)

    def no_terminal(*arguments, **more):
        raise OSError(5, "Input/output error")

    # As after a dropped SSH session: there's nobody to print to any more
    monkeypatch.setattr(system_module, "print", no_terminal, raising=False)
    with pytest.raises(AdminError, match="didn't answer"):
        install.install(system, options)
    assert current(system) == first and releases(system) == [first] and system.runs


@linux
def test_ctrl_c_while_the_daemon_is_being_stopped_doesnt_leave_it_stopped(system, ready):
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    (first,) = releases(system)
    seen = []

    def interrupt_the_first_stop(words, env):
        if " ".join(words) == STOP and not seen:
            seen.append(words)
            # systemd carries on stopping it
            system.active = False
            raise KeyboardInterrupt

    system.effects.append(interrupt_the_first_stop)
    with pytest.raises(KeyboardInterrupt):
        install.install(system, options, quiet)
    assert current(system) == first and releases(system) == [first]
    assert system.ran("systemctl")[-2:] == [START, WEB_BACK] and system.runs


@linux
def test_tidying_up_that_fails_doesnt_undo_an_install_that_worked(system, ready, monkeypatch):
    def read_only(*arguments):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(install, "_admin_command", read_only)
    said = []
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert system.runs and len(releases(system)) == 1
    assert "Not everything could be tidied up after the install: [Errno 30] Read-only file system" in said
    assert said[-2].endswith("is installed and running. See: mycodo-admin status")


@linux
def test_a_first_install_that_doesnt_start_is_left_stopped_with_the_reason(system, ready, monkeypatch):
    system.answers[START] = Result(1, "", "Job for mycodo-daemon.service failed because the control process exited")
    system.answers["journalctl -u mycodo-daemon.service"] = Result(
        0, "ERROR mycodo.daemon: The settings database is at revision 0000 and this version needs 0001\n", ""
    )
    said = []
    with pytest.raises(AdminError, match="The daemon didn't start: Job for mycodo-daemon.service failed") as error:
        install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert "The settings database is at revision 0000" in str(error.value)
    # Not started again every few seconds: stopped, with the release there to look at
    assert system.ran("systemctl")[-4:] == [
        STOP_WEB,
        STOP,
        STOP_MODULES,
        f"systemctl disable --quiet {UNITS}",
    ]
    assert said[-1] == "Mycodo is left stopped"
    assert len(releases(system)) == 1


@linux
def test_an_influxdb_that_is_set_up_already_needs_a_way_in(system, ready, influx, tmp_path):
    operator = influx.set_up_by_someone_else()
    with pytest.raises(AdminError, match="is set up already, so Mycodo needs a way in") as error:
        install.install(system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url))
    assert "--influxdb-token-file" in str(error.value) and "--influxdb-recover" in str(error.value)
    # Found before anything was built or switched
    assert not system.path("/opt/mycodo").exists() and not system.ran("systemctl start")

    token_file = tmp_path / "token"
    token_file.write_text(operator + "\n", encoding="utf-8")
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_token_file=token_file)
    install.install(system, options, quiet)
    # Mycodo 8's bucket is mycodo_db: Mycodo 9's own is beside it
    saved = settings(system)["influxdb"]
    assert saved["bucket"] == "mycodo" and set(influx.buckets) == {"mycodo_db", "mycodo"}
    assert influx.tokens[saved["token"]]["permissions"][0]["resource"]["id"] == influx.buckets["mycodo"]["id"]
    # The token that was given isn't kept
    assert not system.path("/etc/mycodo/influxdb-operator-token").exists()

    # Removed with its settings and installed again: the same bucket, with the measurements from before
    install.uninstall(system, purge=True, say=quiet)
    install.install(system, options, quiet)
    assert settings(system)["influxdb"]["bucket"] == "mycodo" and set(influx.buckets) == {"mycodo_db", "mycodo"}


def recovery(system, influx, newest_first=False):
    """A system whose InfluxDB can be recovered. Returns the tokens the recovery command made."""
    bolt = system.path("/var/lib/influxdb/influxd.bolt")
    bolt.parent.mkdir(parents=True)
    bolt.write_text("", encoding="utf-8")
    system.answers["/usr/bin/influxd recovery user list"] = Result(0, "ID\t\t\tName\n00000000000000aa\tsomeone\n", "")
    system.answers["/usr/bin/influxd recovery org list"] = Result(0, "ID\t\t\tName\n00000000000000bb\tmycodo\n", "")
    system.answers["/usr/bin/influxd recovery auth list"] = Result(0, influx.recovery_table(newest_first), "")
    made = []

    def create(words, env):
        if words[1:4] == ["recovery", "auth", "create-operator"]:
            made.append(influx.add_operator("someone's Recovery Token"))
            system.answers["/usr/bin/influxd recovery auth create-operator"] = Result(
                0, influx.recovery_table(newest_first), ""
            )

    system.effects.append(create)
    return made


@linux
def test_influxdbs_recovery_makes_a_token_and_takes_it_away_again(system, ready, influx):
    # 127.0.0.1 is this system: the recovery works on its own InfluxDB only
    theirs = influx.set_up_by_someone_else()
    made = recovery(system, influx)
    said = []
    install.install(
        system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_recover=True),
        said.append,
    )  # fmt: skip
    assert "InfluxDB is set up already: stopping it for a moment to make a token for Mycodo" in said
    # InfluxDB was stopped for the recovery commands, which ran as its own user, and started again
    start = system.commands.index(["systemctl", "stop", "influxdb"])
    assert [words[:5] for words in system.commands[start : start + 6]] == [
        ["systemctl", "stop", "influxdb"],
        ["as:influxdb", "/usr/bin/influxd", "recovery", "user", "list"],
        ["as:influxdb", "/usr/bin/influxd", "recovery", "org", "list"],
        ["as:influxdb", "/usr/bin/influxd", "recovery", "auth", "list"],
        ["as:influxdb", "/usr/bin/influxd", "recovery", "auth", "create-operator"],
        ["systemctl", "start", "influxdb"],
    ]
    assert system.commands[start + 4][-4:] == ["--org", "mycodo", "--username", "someone"]
    # The recovery token is gone again, the daemon's own token is there, and theirs was never touched
    ((token_id, recovered),) = made
    assert recovered not in influx.tokens and theirs in influx.tokens
    assert settings(system)["influxdb"]["token"] in influx.tokens
    assert recovered not in "\n".join(said)


@linux
def test_the_recovery_token_is_the_one_that_wasnt_there_before(system, ready, influx):
    # On a system whose clock once ran ahead, an older token is listed last. Taking the last
    # one would use someone's own token, and delete it afterwards.
    theirs = influx.set_up_by_someone_else()
    made = recovery(system, influx, newest_first=True)
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_recover=True)
    install.install(system, options, quiet)
    ((token_id, recovered),) = made
    assert theirs in influx.tokens and recovered not in influx.tokens


@linux
def test_a_recovery_token_that_cant_be_deleted_doesnt_cost_the_access(system, ready, influx):
    influx.set_up_by_someone_else()
    made = recovery(system, influx)
    influx.refuse_deleting = True
    said = []
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_recover=True)
    install.install(system, options, said.append)
    ((token_id, recovered),) = made
    assert settings(system)["influxdb"]["token"] in influx.tokens and system.active
    # Said with its ID, so it can be deleted by hand, and without the token itself
    (line,) = [line for line in said if "is still in InfluxDB" in line]
    assert f"(its ID there: {token_id})" in line and recovered not in line


@linux
def test_influxdb_is_started_again_when_its_recovery_fails(system, ready, influx, monkeypatch):
    influx.set_up_by_someone_else()
    recovery(system, influx)
    system.answers["/usr/bin/influxd recovery user list"] = Result(1, "", "unable to open boltdb file")
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_recover=True)
    with pytest.raises(AdminError, match="unable to open boltdb file") as error:
        install.install(system, options)
    # The command is named, not the program that ran it as another user
    assert str(error.value).startswith("/usr/bin/influxd recovery user list (as influxdb) failed")
    assert system.ran("systemctl st") == ["systemctl stop influxdb", "systemctl start influxdb"]

    # An InfluxDB on another machine can't be recovered from here: the local one isn't stopped for it
    system.commands.clear()
    monkeypatch.setattr(install.influxdb, "reachable", lambda url: True)
    monkeypatch.setattr(install.influxdb, "never_set_up", lambda url: False)
    elsewhere = install.Options(
        source=ready.source, uv=ready.uv, influxdb_url="http://192.0.2.10:8086", influxdb_recover=True
    )
    with pytest.raises(AdminError, match="--influxdb-recover works on the InfluxDB of this system"):
        install.install(system, elsewhere)
    assert not system.ran("systemctl")


@linux
def test_an_influxdb_1_is_said_to_be_one(system, ready, influx):
    influx.version_1 = True
    with pytest.raises(AdminError, match="isn't InfluxDB 2, which Mycodo 9 needs"):
        install.install(system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url))


@linux
def test_influxdb_can_be_left_for_later_and_the_settings_started_over(system, ready):
    said = []
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert "influxdb" not in settings(system)
    assert any("measurements aren't stored until [influxdb]" in line for line in said)
    # With settings from before, moved aside when asked
    database = system.path("/var/lib/mycodo/mycodo.db")
    database.parent.mkdir(parents=True)
    database.write_text("settings", encoding="utf-8")
    install.install(
        system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, new_database=True), said.append
    )
    (aside,) = [file.name for file in database.parent.iterdir()]
    # By another name than a copy's: nothing removes it by itself
    assert aside.startswith("mycodo.db.aside-dev-") and not database.exists()
    # It was moved while Mycodo was stopped
    assert system.ran("systemctl st")[-6:-1] == [STOP_WEB, STOP, STOP_MODULES, START, START_WEB]
    # Without starting: Mycodo is stopped, and that's said. Its site is in nginx for when it's started.
    install.install(
        system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, no_start=True), said.append
    )
    assert not system.active and "mycodo-web.service" not in system.running
    assert said[-2].endswith("is installed. It isn't started: mycodo-admin service start")
    assert said[-1] == "The web interface: https://growbox/"
    assert len(releases(system)) == 2


@linux
def test_what_has_to_be_true_before_anything_is_changed(system, ready, tmp_path):
    def refused(options=ready):
        with pytest.raises(AdminError) as error:
            install.install(system, options)
        assert not system.path("/opt/mycodo").exists() and not system.ran("useradd")
        return str(error.value)

    system.root_user = False
    assert refused() == "Installing needs root: run it with sudo"
    system.root_user = True
    assert "isn't a checkout of Mycodo's source: it has no pyproject.toml" in refused(install.Options(source=tmp_path))
    system.answers["/usr/bin/python3 -c"] = Result(0, "False\n", "")
    assert refused() == "Mycodo needs Python 3.11 or newer at /usr/bin/python3"
    system.answers["/usr/bin/python3 -c"] = Result(0, "True\n", "")
    assert refused(install.Options(source=ready.source, uv=str(tmp_path / "no-uv"))).endswith("no-uv doesn't exist")
    system.free_space = lambda path: 100 * 2**20
    assert refused() == "A release needs about 300 MB in /opt, and 100 MB are free"


@linux
def test_one_install_at_a_time(system, ready):
    import fcntl

    lock = system.path("/run/mycodo-admin.lock")
    lock.parent.mkdir(parents=True)
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(AdminError, match="Another mycodo-admin install or uninstall is running"):
            install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True))
        with pytest.raises(AdminError, match="Another mycodo-admin install or uninstall is running"):
            install.uninstall(system)
    assert not system.path("/opt/mycodo").exists()
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)


@linux
def test_a_mistake_in_the_settings_file_is_said_in_a_line(system, ready):
    file = system.path("/etc/mycodo/mycodo.toml")
    file.parent.mkdir(parents=True)
    for text, problem in (
        ('name = "x"\n', "/etc/mycodo/mycodo.toml: unknown section [name]"),
        ('influxdb = "http://127.0.0.1:8086"\n', "influxdb is a section"),
        ("[influxdb\n", "/etc/mycodo/mycodo.toml can't be read"),
    ):
        file.write_text(text, encoding="utf-8")
        with pytest.raises(AdminError) as error:
            install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True))
        assert problem in str(error.value)
        assert not system.path("/opt/mycodo/releases").exists()


@linux
def test_a_user_mycodo_8_made_is_used_and_has_only_the_groups_it_needs(system, ready):
    system.users["mycodo"] = {"mycodo", "root", "adm", "kmem", "dialout", "video", "i2c", "gpio"}
    # Beside Mycodo 8, which runs as this user and may need them: left, and said
    system.path("/opt/Mycodo").mkdir(parents=True)
    said = []
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert system.ran("useradd") == [MODULES_USER] and system.ran("usermod") == ["usermod --append --groups spi mycodo"]
    assert any(
        line.startswith("Note: the mycodo user is also in the groups root, adm, kmem, as Mycodo 8 set it up")
        for line in said
    )
    assert {"root", "adm", "kmem"} <= system.users["mycodo"] and not system.ran("gpasswd")
    # Mycodo 8 is gone: the user keeps what reaches hardware, and loses the rest
    system.path("/opt/Mycodo").rmdir()
    said.clear()
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert "Taking the mycodo user out of groups it doesn't need: root, adm, kmem" in said
    assert system.ran("gpasswd") == [f"gpasswd --delete mycodo {group}" for group in ("root", "adm", "kmem")]
    assert system.users["mycodo"] == {"mycodo", "dialout", "video", "i2c", "gpio", "spi"}
    # And the next install has nothing to take away
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert len(system.ran("gpasswd")) == 3


@linux
def test_uninstalling_keeps_what_the_user_made_unless_told(system, ready, influx):
    install.install(system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url), quiet)
    assert system.path("/etc/nginx/sites-enabled/mycodo").is_symlink()
    for folder in ("/var/lib/mycodo", "/var/cache/mycodo", "/var/log/mycodo", "/opt/Mycodo"):
        system.path(folder).mkdir(parents=True)
    said = []
    install.uninstall(system, say=said.append)
    assert not system.path("/opt/mycodo").exists() and not system.path("/var/cache/mycodo-admin").exists()
    assert not system.path("/etc/systemd/system/mycodo-daemon.service").exists()
    assert not system.path("/usr/local/bin/mycodo-admin").is_symlink()
    # A socket in one command with its service: stopped alone, a request on the socket would start the service
    # again, which then runs on without its unit file. The daemon before the service it stops the users' Outputs
    # through.
    assert system.ran("systemctl disable --now") == [
        "systemctl disable --now --quiet mycodo-update.socket mycodo-update.service",
        "systemctl disable --now --quiet mycodo-web.service mycodo-web.socket",
        "systemctl disable --now --quiet mycodo-daemon.service",
        "systemctl disable --now --quiet mycodo-modules.socket mycodo-modules.service",
        "systemctl disable --now --quiet mycodo-recover.service",
    ]
    assert not system.path("/var/lib/mycodo-update").exists()
    assert not list(system.path("/etc/systemd/system").iterdir())
    # Its site is out of nginx, which is told so. The folders of sites are nginx's own and stay.
    assert sorted(file.name for file in system.path("/etc/nginx").rglob("*")) == ["sites-available", "sites-enabled"]
    assert system.ran("systemctl")[-1] == "systemctl reload nginx" and "nginx" in system.running
    assert system.path("/var/lib/mycodo").exists() and system.path("/etc/mycodo/mycodo.toml").exists()
    # What users' modules kept for themselves is the user's too
    kept = "Kept: /var/lib/mycodo, /var/lib/mycodo-modules and /etc/mycodo."
    assert said[-1] == f"{kept} To remove them too: mycodo-admin uninstall --purge"
    system.path("/var/lib/mycodo-modules/a-device").mkdir()
    install.uninstall(system, say=said.append)
    assert said[-1].startswith(kept) and system.path("/var/lib/mycodo-modules/a-device").exists()
    # With Mycodo 8 installed too, what it shares with it stays. Its logs are never Mycodo 9's to remove.
    install.uninstall(system, purge=True, say=said.append)
    assert not system.path("/var/lib/mycodo").exists() and not system.path("/etc/mycodo").exists()
    assert not system.path("/var/lib/mycodo-modules").exists()
    assert "Left as they are: the users mycodo and mycodo-modules" in said[-2]
    assert system.path("/var/cache/mycodo").exists() and system.path("/var/log/mycodo").exists()
    # The token that set InfluxDB up went with the settings, and that's said
    assert said[-1].endswith("Installing again needs a way in: --influxdb-recover or --influxdb-token-file")
    system.path("/opt/Mycodo").rmdir()
    install.uninstall(system, purge=True, say=said.append)
    assert not system.path("/var/cache/mycodo").exists() and system.path("/var/log/mycodo").exists()


@linux
def test_status_says_how_the_installation_is_doing(system, ready, influx, monkeypatch):
    said = []
    assert status.status(system, said.append) == 1
    assert said == ["Mycodo isn't installed here (there's no /opt/mycodo/current)."]
    install.install(system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url), quiet)
    system.answers["systemctl is-enabled"] = Result(0, "enabled\n", "")
    said.clear()
    assert status.status(system, said.append) == 0
    (release,) = releases(system)
    assert said[:8] == [
        f"Release: {release}",
        f"Commit: {COMMIT} of 2026-12-29T20:14:12Z",
        "Daemon service: active, enabled at boot",
        "Web service: active, enabled at boot",
        # Started when the daemon first has a module of a user's to run
        "Service for users' modules: ready, none is running",
        "Daemon: Mycodo 9.0.0.dev0, running since 2026-12-19T16:00:00+00:00",
        "Devices: 2 running",
        "Measurements: stored as they come (0 waiting to be written)",
    ]
    system.running.add("mycodo-modules.service")
    again = []
    assert status.status(system, again.append) == 0 and "Service for users' modules: running" in again
    system.running -= {"mycodo-modules.service", "mycodo-modules.socket"}
    assert status.status(system, again.append) == 1
    assert "Service for users' modules: its socket is inactive, so users' own modules can't run" in again
    system.running.add("mycodo-modules.socket")
    assert said[8:10] == [f"InfluxDB: answers at {influx.url}, bucket mycodo", "Web interface: https://growbox/"]
    assert settings(system)["influxdb"]["token"] not in "\n".join(said)

    # What needs looking at makes it fail: a device in error, InfluxDB down, the daemon stopped
    broken = DAEMON | {"devices": {"running": 1, "error": 1}, "measurements": {"waiting": 40, "store_reachable": False}}
    monkeypatch.setattr(status, "daemon_status", lambda socket: broken if system.active else None)
    influx.up = False
    said.clear()
    assert status.status(system, said.append) == 1
    assert "Devices: 1 running, 1 error" in said
    assert "Measurements: InfluxDB can't be written to, 40 are waiting" in said
    assert f"InfluxDB: doesn't answer at {influx.url}" in said
    # A web interface that isn't the one answering on its port
    system.served = False
    said.clear()
    assert status.status(system, said.append) == 1
    assert "Web interface: doesn't answer through nginx at https://127.0.0.1:443/" in said
    status.service(system, "stop", said.append)
    assert system.ran("systemctl")[-1] == "systemctl stop mycodo-web.socket mycodo-web.service mycodo-daemon.service"
    assert said[-1] == "Mycodo is stopped" and not system.active and not system.runs
    said.clear()
    assert status.status(system, said.append) == 1
    assert said[2:4] == ["Daemon service: inactive, enabled at boot", "Web service: inactive, enabled at boot"]
    assert "Daemon: doesn't answer on /run/mycodo/daemon.sock" in said
    # Starting waits until both answer, and says which doesn't
    status.service(system, "start", said.append)
    assert system.ran("systemctl")[-1] == "systemctl start mycodo-daemon.service mycodo-web.service"
    assert said[-1] == "Mycodo is started" and system.runs
    monkeypatch.setattr(status, "START_TIMEOUT", 0.2)
    monkeypatch.setattr(status, "web_ready", lambda socket: False)
    unanswered = "Mycodo is restarted, but its web server doesn't answer. Its log: journalctl -u mycodo-web.service"
    with pytest.raises(AdminError, match=unanswered):
        status.service(system, "restart", said.append)
    system.root_user = False
    with pytest.raises(AdminError, match="To restart Mycodo, run this with sudo"):
        status.service(system, "restart")
    # Someone who may not read the settings is told so, not shown another installation's defaults
    monkeypatch.setattr(status.os, "access", lambda path, mode: False)
    said.clear()
    assert status.status(system, said.append) == 1
    assert said[-1].endswith("mycodo.toml can only be read by root and the mycodo group: run this with sudo")


@linux
def test_the_daemon_is_asked_on_its_socket(tmp_path):
    import json
    import socketserver
    import threading
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *arguments):
            pass

        def address_string(self):
            return "socket"

        def do_GET(self):
            data = json.dumps(DAEMON if self.path == "/status" else {"error": "no"}).encode()
            self.send_response(200 if self.path == "/status" else 404)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    path = tmp_path / "daemon.sock"
    assert status.daemon_status(path) is None
    with socketserver.UnixStreamServer(str(path), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        assert status.daemon_status(path) == DAEMON
        server.shutdown()
    assert status.daemon_status(path) is None


def options(ready, **more):
    return install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, **more)


def site(system):
    return system.path("/etc/nginx/sites-available/mycodo")


def web_settings(system):
    return settings(system).get("web")


@linux
def test_the_web_interface_is_a_service_and_a_site_of_its_own_in_nginx(system, ready):
    default = system.path("/etc/nginx/sites-enabled/default")
    default.write_text("someone's own site", encoding="utf-8")
    said = []
    install.install(system, options(ready), said.append)

    # The web server: as the mycodo user, on a socket in a folder that nginx's group is let into
    unit = system.path("/etc/systemd/system/mycodo-web.service").read_text(encoding="utf-8")
    assert "User=mycodo\n" in unit and "ExecStart=/opt/mycodo/current/venv/bin/mycodo-web\n" in unit
    assert "Requires=mycodo-web.socket\n" in unit and "RuntimeDirectory" not in unit
    # Its socket is made by systemd, for the mycodo user and the group nginx runs in: nobody else connects
    socket = system.path("/etc/systemd/system/mycodo-web.socket").read_text(encoding="utf-8")
    assert "ListenStream=/run/mycodo-web/web.sock\n" in socket
    assert "SocketUser=mycodo\nSocketGroup=www-data\nSocketMode=0660\n" in socket
    assert "NoNewPrivileges=yes\n" in unit and "ProtectSystem=strict\n" in unit
    # Should it ever take too much memory, it's the web server that's stopped, not the daemon or InfluxDB
    assert "MemoryMax=512M\n" in unit
    # The daemon's folder isn't one nginx gets into
    daemon = system.path("/etc/systemd/system/mycodo-daemon.service").read_text(encoding="utf-8")
    assert "www-data" not in daemon and "RuntimeDirectory=mycodo\n" in daemon

    # A certificate of its own, whose key only root reads
    (made,) = system.ran("openssl")
    assert "-subj /CN=growbox " in made and "subjectAltName=DNS:growbox,DNS:growbox.local,DNS:localhost" in made
    assert system.owned["etc/mycodo/ssl/key.pem"] == ("root", "root", 0o600)
    assert system.owned["etc/mycodo/ssl/cert.pem"] == ("root", "root", 0o644)

    # The site: http goes to https, and https goes to the web server's socket
    text = site(system).read_text(encoding="utf-8")
    assert "    listen 80;\n" in text and "    listen 443 ssl;\n" in text
    assert "return 301 https://$host$request_uri;" in text
    assert "proxy_pass http://unix:/run/mycodo-web/web.sock;" in text
    assert "ssl_certificate /etc/mycodo/ssl/cert.pem;" in text
    assert "ssl_certificate_key /etc/mycodo/ssl/key.pem;" in text
    # The address Mycodo sees is the one nginx saw, not one the browser claims
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in text
    # What a browser may send is nginx's own limit (1 MB): no page takes more yet
    assert "client_max_body_size" not in text
    # The script that draws the graphs is over a megabyte
    assert "gzip on;" in text and "gzip_types text/css text/javascript application/json;" in text
    link = system.path("/etc/nginx/sites-enabled/mycodo")
    assert os.readlink(link) == "/etc/nginx/sites-available/mycodo"
    assert default.read_text(encoding="utf-8") == "someone's own site"
    assert system.ran("nginx") == ["nginx -V", "nginx -t"]
    assert system.ran("systemctl reload") == ["systemctl reload nginx"]
    assert web_settings(system) == {"http_port": 80, "https_port": 443}
    assert said[-1] == "The web interface: https://growbox/"

    # Installing again: the same certificate and the same site, and nginx isn't bothered
    said.clear()
    install.install(system, options(ready), said.append)
    assert len(system.ran("openssl")) == 1 and system.ran("systemctl reload") == ["systemctl reload nginx"]
    assert not any("nginx's site" in line or "certificate" in line for line in said)
    # A certificate of the user's own is kept as well
    system.path("/etc/mycodo/ssl/cert.pem").write_text("the user's own", encoding="utf-8")
    install.install(system, options(ready, https_port=8443), quiet)
    assert system.path("/etc/mycodo/ssl/cert.pem").read_text(encoding="utf-8") == "the user's own"


@linux
def test_the_web_interface_gets_other_ports_where_mycodo_8_is_installed(system, ready):
    # Mycodo 8 has 80 and 443, through nginx
    system.path("/opt/Mycodo").mkdir(parents=True)
    system.taken_ports = {80, 443}
    system.port_holders = {80: "nginx", 443: "nginx"}
    said = []
    install.install(system, options(ready), said.append)
    assert (
        "Mycodo 8 is installed here and has ports 80 and 443: the web interface gets 8080 (http) and 8443 (https). "
        "Others: --http-port and --https-port" in said
    )
    assert web_settings(system) == {"http_port": 8080, "https_port": 8443}
    text = site(system).read_text(encoding="utf-8")
    assert "    listen 8080;\n" in text and "    listen 8443 ssl;\n" in text
    assert "return 301 https://$host:8443$request_uri;" in text
    assert said[-2:] == [
        "The web interface: https://growbox:8443/",
        "Mycodo 8 is installed here too (/opt/Mycodo) and is left as it is.",
    ]
    # The next install keeps them: they're taken by Mycodo itself now
    system.taken_ports = {80, 443, 8080, 8443}
    said.clear()
    install.install(system, options(ready), said.append)
    assert web_settings(system) == {"http_port": 8080, "https_port": 8443} and not any("taken" in line for line in said)
    # Ports that are asked for are used and kept, and the site is written again for them
    install.install(system, options(ready, http_port=8000, https_port=9443), said.append)
    assert web_settings(system) == {"http_port": 8000, "https_port": 9443}
    assert "    listen 9443 ssl;\n" in site(system).read_text(encoding="utf-8")
    assert system.ran("systemctl reload") == ["systemctl reload nginx"] * 2
    # One of the two: the other stays
    install.install(system, options(ready, https_port=9444), said.append)
    assert web_settings(system) == {"http_port": 8000, "https_port": 9444}


@linux
def test_the_web_interface_gets_the_webs_own_ports_unless_another_program_has_them(system, ready):
    # A new system with nginx as it's installed: its own first site is on port 80. nginx serves several
    # sites from one port, so Mycodo's is on 80 and 443 all the same.
    system.taken_ports = {80}
    system.port_holders = {80: "nginx"}
    said = []
    install.install(system, options(ready), said.append)
    assert web_settings(system) == {"http_port": 80, "https_port": 443}
    assert said[-1] == "The web interface: https://growbox/" and not any("taken" in line for line in said)
    install.uninstall(system, purge=True, say=quiet)
    # Another web server has them: the other ports, and it's said who
    system.taken_ports = {80, 443}
    system.port_holders = {80: "apache2", 443: "apache2"}
    said.clear()
    install.install(system, options(ready), said.append)
    assert web_settings(system) == {"http_port": 8080, "https_port": 8443}
    assert (
        "Port 80 is taken by apache2 and port 443 is taken by apache2: the web interface gets 8080 (http) and "
        "8443 (https). Others: --http-port and --https-port" in said
    )


STOCK = "server {\n\tlisten 80 default_server;\n\troot /var/www/html;\n\tserver_name _;\n}\n"


def nginx_as_installed(system, text=STOCK):
    """nginx as Debian installs it: its own first site, turned on, and the package's record of that file."""
    import hashlib

    file = system.path("/etc/nginx/sites-available/default")
    file.write_text(STOCK, encoding="utf-8")
    link = system.path("/etc/nginx/sites-enabled/default")
    link.symlink_to("/etc/nginx/sites-available/default")
    recorded = hashlib.md5(STOCK.encode(), usedforsecurity=False).hexdigest()
    system.answers["dpkg-query -W"] = Result(
        1,
        f" /etc/nginx/nginx.conf e5398edc0b51497dba606859fb13a86e\n /etc/nginx/sites-available/default {recorded}\n",
        "dpkg-query: no packages found matching nginx\n",
    )
    file.write_text(text, encoding="utf-8")
    system.taken_ports, system.port_holders = {80}, {80: "nginx"}
    return file, link


@linux
def test_the_site_nginx_was_installed_with_is_turned_off_when_the_user_says_so(system, ready):
    file, link = nginx_as_installed(system)
    # Asked from a terminal: just Enter is yes
    system.typed = [""]
    said = []
    install.install(system, options(ready), said.append)
    (question,) = system.asked
    assert question.startswith("nginx has the site it was installed with") and question.endswith("[Y/n]")
    # It would answer on port 80 in place of Mycodo. Its file stays, and nginx is told.
    assert not link.is_symlink() and file.read_text(encoding="utf-8") == STOCK
    assert any(line.startswith("Turning off the site nginx was installed with") for line in said)
    assert web_settings(system) == {"http_port": 80, "https_port": 443}
    assert system.ran("systemctl reload") == ["systemctl reload nginx"]
    # The next install has nothing to ask or to do there
    said.clear()
    install.install(system, options(ready), said.append)
    assert len(system.asked) == 1 and not any("nginx" in line for line in said)
    assert system.ran("systemctl reload") == ["systemctl reload nginx"]
    # Uninstalling leaves nginx as it was before Mycodo
    install.uninstall(system, say=said.append)
    assert os.readlink(link) == "/etc/nginx/sites-available/default"
    assert "Turning the site nginx was installed with on again" in said
    assert not system.path("/etc/nginx/sites-enabled/mycodo").is_symlink()
    assert not system.path("/etc/mycodo/nginx-default-site-off").exists()


@linux
def test_the_user_can_keep_the_site_nginx_was_installed_with(system, ready):
    file, link = nginx_as_installed(system)
    # An answer that isn't one is asked for again; no is remembered, so the next install doesn't ask
    system.typed = ["maybe", "N"]
    said = []
    install.install(system, options(ready), said.append)
    assert len(system.asked) == 2 and system.asked[1] == "Answer y or n. Turn it off? [Y/n]"
    assert link.is_symlink() and not any(line.startswith("Turning off") for line in said)
    assert web_settings(system) == {"http_port": 80, "https_port": 443, "keep_nginx_default": True}
    system.typed = ["y"]
    install.install(system, options(ready), quiet)
    assert len(system.asked) == 2 and link.is_symlink()
    # Asked for with the install, it's turned off after all, and the earlier answer is forgotten
    install.install(system, options(ready, nginx_default_off=True), quiet)
    assert not link.is_symlink() and web_settings(system) == {"http_port": 80, "https_port": 443}
    assert len(system.asked) == 2


@linux
def test_with_nobody_to_ask_the_site_nginx_was_installed_with_is_left_and_said(system, ready):
    file, link = nginx_as_installed(system)
    # Run by a script: there's no terminal to ask at
    said = []
    install.install(system, options(ready), said.append)
    assert link.is_symlink() and system.asked == []
    assert any(line.endswith("To turn it off, install again with --disable-nginx-default") for line in said)
    # Not remembered as a choice: the next install from a terminal asks
    assert web_settings(system) == {"http_port": 80, "https_port": 443}
    system.typed = ["yes"]
    install.install(system, options(ready), quiet)
    assert len(system.asked) == 1 and not link.is_symlink()
    install.uninstall(system, purge=True, say=quiet)
    # Kept without a question, by the install saying so
    system.typed = ["y"]
    system.asked.clear()
    install.install(system, options(ready, nginx_default_off=False), quiet)
    assert link.is_symlink() and system.asked == [] and web_settings(system)["keep_nginx_default"] is True


@linux
def test_the_site_nginx_was_installed_with_is_on_again_when_mycodo_leaves_port_80(system, ready):
    file, link = nginx_as_installed(system)
    install.install(system, options(ready, nginx_default_off=True), quiet)
    assert not link.is_symlink()
    # Mycodo's http site moves to another port: nothing of Mycodo is on 80, so nginx's own site is back there
    said = []
    install.install(system, options(ready, http_port=8080), said.append)
    assert os.readlink(link) == "/etc/nginx/sites-available/default"
    assert "Turning the site nginx was installed with on again: Mycodo isn't on port 80" in said
    assert not system.path("/etc/mycodo/nginx-default-site-off").exists()
    assert "    listen 8080;\n" in site(system).read_text(encoding="utf-8")
    # And nginx is told, with the site as it is now
    assert system.ran("systemctl reload") == ["systemctl reload nginx"] * 2


@linux
def test_a_default_site_that_isnt_nginxs_own_is_left(system, ready):
    # Changed since it was installed: it's someone's own now. Nothing is asked, whatever the install says.
    file, link = nginx_as_installed(system, text=STOCK + "# my own site\n")
    system.typed = ["y"]
    said = []
    install.install(system, options(ready, nginx_default_off=True), said.append)
    assert link.is_symlink() and any("isn't the one it was installed with" in line for line in said)
    assert system.asked == [] and not system.path("/etc/mycodo/nginx-default-site-off").exists()
    install.uninstall(system, purge=True, say=quiet)
    assert link.is_symlink()
    # A link to another file, as Mycodo 8 makes it, and a system that can't say what was installed
    file.write_text(STOCK, encoding="utf-8")
    link.unlink()
    link.symlink_to("/opt/Mycodo/install/mycodoflask_nginx.conf")
    install.install(system, options(ready), quiet)
    assert os.readlink(link) == "/opt/Mycodo/install/mycodoflask_nginx.conf"
    install.uninstall(system, purge=True, say=quiet)
    link.unlink()
    link.symlink_to("/etc/nginx/sites-available/default")
    system.programs.discard("dpkg-query")
    install.install(system, options(ready), quiet)
    assert link.is_symlink()
    install.uninstall(system, purge=True, say=quiet)
    # On other ports it isn't in Mycodo's way
    system.programs.add("dpkg-query")
    install.install(system, options(ready, http_port=8080, https_port=8443), quiet)
    assert link.is_symlink() and system.asked == []


@linux
def test_the_site_nginx_was_installed_with_is_on_again_when_mycodos_is_refused(system, ready):
    file, link = nginx_as_installed(system)
    system.answers["nginx -t"] = Result(1, "", "nginx: [emerg] something else is wrong\n")
    with pytest.raises(AdminError, match="nginx refuses its settings"):
        install.install(system, options(ready, nginx_default_off=True), quiet)
    assert os.readlink(link) == "/etc/nginx/sites-available/default"
    assert not system.path("/etc/mycodo/nginx-default-site-off").exists() and not site(system).exists()


@linux
def test_ports_that_cant_be_used_are_said_before_anything_is_built(system, ready):
    system.taken_ports = {80, 443, 8080}
    with pytest.raises(AdminError, match="The ports 80/443 and 8080/8443 are taken on this system. Say which"):
        install.install(system, options(ready), quiet)
    # The same where Mycodo 8 is and something has the other ports too
    system.path("/opt/Mycodo").mkdir(parents=True)
    system.taken_ports = {8443}
    with pytest.raises(AdminError, match="The ports 80/443 and 8080/8443 are taken on this system. Say which"):
        install.install(system, options(ready), quiet)
    system.path("/opt/Mycodo").rmdir()
    with pytest.raises(AdminError, match="70000 isn't a port"):
        install.install(system, options(ready, https_port=70000), quiet)
    with pytest.raises(AdminError, match="http and https can't both be on port 8000"):
        install.install(system, options(ready, http_port=8000, https_port=8000), quiet)
    assert not system.path("/opt/mycodo/releases").exists() and not system.ran("systemctl")
    # With one given, the other is the usual one, or the other one when another program has that
    system.taken_ports = {80}
    install.install(system, options(ready, https_port=9443), quiet)
    assert web_settings(system) == {"http_port": 8080, "https_port": 9443}


@linux
def test_a_site_nginx_refuses_is_taken_out_again(system, ready, monkeypatch):
    refusal = 'nginx: [emerg] unknown directive "sll" in /etc/nginx/conf.d/own.conf:3\n'
    system.answers["nginx -t"] = Result(1, "", refusal)
    said = []
    with pytest.raises(AdminError, match="Its web interface isn't served, though: nginx refuses its settings") as error:
        install.install(system, options(ready), said.append)
    assert 'unknown directive "sll"' in str(error.value)
    # Mycodo itself is installed and runs: it's nginx that needs looking at, and it serves what it served before
    assert system.runs and len(releases(system)) == 1
    assert said[-1].endswith("is installed and running. See: mycodo-admin status")
    assert not site(system).exists() and not system.path("/etc/nginx/sites-enabled/mycodo").is_symlink()
    assert not system.ran("systemctl reload")

    # A site that's written and isn't answered by Mycodo: something else has the port
    del system.answers["nginx -t"]
    install.install(system, options(ready), quiet)
    before = site(system).read_text(encoding="utf-8")
    monkeypatch.setattr(install.web, "SITE_TIMEOUT", 0.2)
    system.served = False
    with pytest.raises(AdminError, match="https://127.0.0.1:9443/ isn't answered by Mycodo") as error:
        install.install(system, options(ready, https_port=9443), quiet)
    assert "Something else may hold port 9443" in str(error.value) and "/var/log/nginx/error.log" in str(error.value)
    # The site from before is back, and nginx is told
    assert site(system).read_text(encoding="utf-8") == before
    assert system.ran("systemctl reload")[-1] == "systemctl reload nginx" and len(system.ran("systemctl reload")) == 3


@linux
def test_nginx_that_isnt_running_is_started(system, ready, monkeypatch):
    system.running.discard("nginx")
    said = []
    install.install(system, options(ready), said.append)
    assert "nginx wasn't running: starting it, now and at every boot" in said
    assert system.ran("systemctl enable --now") == ["systemctl enable --now --quiet nginx"]
    assert not system.ran("systemctl reload") and "nginx" in system.running
    # Started for a site that then isn't answered by Mycodo: stopped again, and at boot as it was
    install.uninstall(system, say=quiet)
    system.running.discard("nginx")
    system.answers["systemctl is-enabled --quiet nginx"] = Result(1, "disabled\n", "")
    system.served = False
    monkeypatch.setattr(install.web, "SITE_TIMEOUT", 0.2)
    with pytest.raises(AdminError, match="isn't answered by Mycodo"):
        install.install(system, options(ready), quiet)
    assert system.ran("systemctl")[-2:] == ["systemctl stop nginx", "systemctl disable --quiet nginx"]
    assert "nginx" not in system.running and not site(system).exists()
    system.served = True
    del system.answers["systemctl is-enabled --quiet nginx"]
    system.running.add("nginx")
    # An nginx without Debian's two folders of sites has one for every site
    install.uninstall(system, say=quiet)
    for folder in ("sites-available", "sites-enabled"):
        system.path(f"/etc/nginx/{folder}").rmdir()
    with pytest.raises(AdminError, match="no sites-enabled and no conf.d folder"):
        install.install(system, options(ready), quiet)
    system.path("/etc/nginx/conf.d").mkdir()
    install.install(system, options(ready), quiet)
    assert "proxy_pass" in system.path("/etc/nginx/conf.d/mycodo.conf").read_text(encoding="utf-8")
    install.uninstall(system, say=quiet)
    assert not system.path("/etc/nginx/conf.d/mycodo.conf").exists()


@linux
def test_behind_a_web_server_of_the_users_own_nginx_is_left_alone(system, ready):
    said = []
    install.install(system, options(ready, nginx_site=False), said.append)
    assert not system.ran("nginx") and not system.ran("openssl") and not system.ran("systemctl reload")
    assert not site(system).exists() and web_settings(system) == {"nginx_site": False}
    # What to put into their own site is printed
    assert said[-1].startswith("The web interface isn't put into nginx.")
    assert "proxy_pass http://unix:/run/mycodo-web/web.sock;" in said[-1]
    assert system.runs
    # It stays that way on the next install, until it's asked for
    install.install(system, options(ready), quiet)
    assert not site(system).exists() and web_settings(system) == {"nginx_site": False}
    install.install(system, options(ready, nginx_site=True), quiet)
    assert site(system).exists() and web_settings(system) == {"http_port": 80, "https_port": 443}
    # Turned off again, the site Mycodo put there goes, and the ports are remembered for when it comes back
    said.clear()
    install.install(system, options(ready, nginx_site=False), said.append)
    assert not site(system).exists() and not system.path("/etc/nginx/sites-enabled/mycodo").is_symlink()
    assert "Removing nginx's site for the web interface" in said
    assert web_settings(system) == {"http_port": 80, "https_port": 443, "nginx_site": False}


@linux
def test_a_system_without_nginx_is_told_before_anything_is_changed(system, ready):
    system.programs.discard("nginx")
    with pytest.raises(AdminError, match=r"nginx serves the web interface, and it isn't installed. Install it"):
        install.install(system, options(ready), quiet)
    assert not system.commands[1:] and "mycodo" not in system.users
    # Without it, and without its group, only the mycodo user may open the web server's socket
    system.groups.discard("www-data")
    install.install(system, options(ready, nginx_site=False), quiet)
    socket = system.path("/etc/systemd/system/mycodo-web.socket").read_text(encoding="utf-8")
    assert "SocketUser=mycodo\nSocketGroup=mycodo\nSocketMode=0660\n" in socket
    # An nginx that runs as someone else: the group its settings name
    own = "# Ours\nuser  nginx web;\nworker_processes auto;\n"
    system.path("/etc/nginx/nginx.conf").write_text(own, encoding="utf-8")
    system.groups.add("web")
    install.install(system, options(ready, nginx_site=False), quiet)
    socket = system.path("/etc/systemd/system/mycodo-web.socket").read_text(encoding="utf-8")
    assert "SocketGroup=web\n" in socket


@linux
def test_a_system_without_openssl_is_told_before_the_release_is_built(system, ready):
    system.programs.discard("openssl")
    with pytest.raises(AdminError, match="openssl makes the web interface's certificate, and it isn't installed"):
        install.install(system, options(ready), quiet)
    assert not system.path("/opt/mycodo/releases").exists()
    # With a certificate that's there already, it isn't needed
    for name in ("cert.pem", "key.pem"):
        system.path("/etc/mycodo/ssl").mkdir(parents=True, exist_ok=True)
        system.path(f"/etc/mycodo/ssl/{name}").write_text("the user's own", encoding="utf-8")
    install.install(system, options(ready), quiet)
    assert system.runs and site(system).exists()


@linux
def test_a_web_server_that_doesnt_come_up_puts_the_release_before_back(system, ready, monkeypatch):
    install.install(system, options(ready), quiet)
    (first,) = releases(system)
    monkeypatch.setattr(switch, "web_ready", lambda socket: False)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    log = "ERROR mycodo.web: The web server couldn't start\n"
    system.answers["journalctl -u mycodo-web.service"] = Result(0, log, "")
    said = []
    with pytest.raises(AdminError, match="The web server didn't answer on /run/mycodo-web/web.sock within") as error:
        install.install(system, options(ready), said.append)
    assert "(journalctl -u mycodo-web.service):\nERROR mycodo.web: The web server couldn't start" in str(error.value)
    assert current(system) == first and releases(system) == [first]
    assert system.ran("systemctl")[-2:] == [START, WEB_BACK] and system.runs


@linux
def test_going_back_to_a_release_from_before_the_web_interface(system, ready, monkeypatch):
    install.install(system, options(ready), quiet)
    (first,) = releases(system)
    # As a release from before this one: no web server in it, and only the daemon ran
    system.path(f"/opt/mycodo/releases/{first}/venv/bin/mycodo-web").unlink()
    units = system.path("/etc/systemd/system")
    for unit in ("mycodo-web.service", "mycodo-web.socket"):
        system.running.discard(unit)
        (units / unit).unlink()
    monkeypatch.setattr(switch, "daemon_status", lambda socket: None)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    with pytest.raises(AdminError, match="didn't answer"):
        install.install(system, options(ready), quiet)
    # The daemon runs again. The web service has nothing to run there, so its unit files are gone again.
    assert not (units / "mycodo-web.service").exists() and not (units / "mycodo-web.socket").exists()
    assert "systemctl disable --quiet mycodo-web.socket" in system.ran("systemctl disable")
    assert system.ran("systemctl")[-2:] == [
        # The socket of the users' modules listened before, and does again
        "systemctl start mycodo-modules.socket",
        START,
    ]
    assert system.active and not system.runs and current(system) == first


@linux
def test_an_install_that_doesnt_finish_leaves_the_web_settings_as_they_were(system, ready):
    install.install(system, options(ready), quiet)
    before = site(system).read_text(encoding="utf-8")

    def fails(words, env):
        if words[1:2] == ["sync"]:
            raise AdminError("uv sync failed")

    # Other ports, and the build fails: nginx still has the site on 443, and the settings still say 443
    system.effects.insert(0, fails)
    with pytest.raises(AdminError, match="uv sync failed"):
        install.install(system, options(ready, http_port=8000, https_port=9443), quiet)
    assert web_settings(system) == {"http_port": 80, "https_port": 443}
    assert site(system).read_text(encoding="utf-8") == before
    said = []
    status.status(system, said.append)
    assert "Web interface: https://growbox/" in said
    # The same for leaving nginx alone: the site is still there, and the settings still say so
    with pytest.raises(AdminError, match="uv sync failed"):
        install.install(system, options(ready, nginx_site=False), quiet)
    assert web_settings(system) == {"http_port": 80, "https_port": 443} and site(system).exists()
    # And for a site that Mycodo doesn't answer on, which is taken out again
    system.effects.remove(fails)
    system.served = False
    with pytest.raises(AdminError, match="isn't answered by Mycodo"):
        install.install(system, options(ready, https_port=9443), quiet)
    assert web_settings(system) == {"http_port": 80, "https_port": 443}
    assert site(system).read_text(encoding="utf-8") == before
    # The rest of the file is kept: the settings a first install made stay when its build fails
    system.served = True
    install.uninstall(system, purge=True, say=quiet)
    system.effects.insert(0, fails)
    with pytest.raises(AdminError, match="uv sync failed"):
        install.install(system, options(ready), quiet)
    assert "web" not in settings(system) and system.path("/etc/mycodo/mycodo.toml").exists()


@linux
def test_a_socket_that_listened_while_the_web_server_was_stopped_listens_again(system, ready, monkeypatch):
    install.install(system, options(ready), quiet)
    # The web server isn't running at this moment (stopped by hand, or between two restarts): a
    # request on its socket would start it
    system.running.discard("mycodo-web.service")
    monkeypatch.setattr(switch, "daemon_status", lambda socket: None)
    monkeypatch.setattr(switch, "HEALTH_TIMEOUT", 0.2)
    with pytest.raises(AdminError, match="didn't answer"):
        install.install(system, options(ready), quiet)
    assert system.ran("systemctl")[-2:] == [START, "systemctl start mycodo-web.socket"]
    assert {"mycodo-daemon.service", "mycodo-web.socket"} <= system.running
    assert "mycodo-web.service" not in system.running


@linux
@pytest.mark.parametrize(
    "said, listen, directive",
    [
        # Debian 12's: HTTP/2 goes on the listen line
        (
            "nginx version: nginx/1.22.1\nconfigure arguments: --with-http_ssl_module --with-http_v2_module",
            " http2",
            False,
        ),
        # Debian 13's and newer: a line of its own, and the old way is warned about
        ("nginx version: nginx/1.26.3\nconfigure arguments: --with-http_v2_module --with-http_v3_module", "", True),
        ("nginx version: nginx/1.25.1\nconfigure arguments: --with-http_v2_module", "", True),
        # Built without it, or not saying: the site is written without
        ("nginx version: nginx/1.26.3\nconfigure arguments: --with-http_ssl_module", "", False),
        ("", "", False),
    ],
)
def test_the_site_has_http2_where_nginx_can(system, ready, said, listen, directive):
    # A page that shows live values keeps a connection open, and over HTTP/1.1 a browser allows a site six
    system.answers["nginx -V"] = Result(0, "", said)
    install.install(system, options(ready), quiet)
    text = site(system).read_text(encoding="utf-8")
    assert f"    listen 443 ssl{listen};\n" in text
    assert ("    http2 on;\n" in text) is directive
    # Only for https: the http side just sends the browser on
    assert "    listen 80;\n" in text


@linux
def test_whether_a_port_is_free_and_whether_mycodo_answers_on_one():
    import socket

    from mycodo.admin.system import System

    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        assert not System().port_free(port)
        # Something listens there, and it isn't Mycodo's web interface
        assert not System().web_answers(port, timeout=0.5)
    assert System().port_free(port)
    assert not System().web_answers(port, timeout=0.5)


def test_the_command_says_what_is_wrong_in_a_line(capsys, tmp_path):
    # Not root, or not Linux: either way a line, not a traceback
    assert main(["install", "--from-source", str(tmp_path)]) == 1
    assert capsys.readouterr().err.startswith("mycodo-admin: ")
    with pytest.raises(SystemExit):
        main(["install", "--from-source", str(tmp_path), "--no-influxdb", "--influxdb-recover"])
    assert "not allowed with argument" in capsys.readouterr().err


def test_installing_needs_nothing_but_pythons_own_library():
    # The first install runs with the system's Python, before Mycodo's environment and its packages exist
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import mycodo.admin.install, mycodo.admin.status, mycodo.admin.influxdb; "
        "from mycodo.admin.cli import main; sys.exit(main(['version']))"
    )
    root = Path(__file__).resolve().parents[2]
    # -S: without the packages installed next to Python
    done = subprocess.run([sys.executable, "-S", "-c", code, str(root)], capture_output=True, text=True, check=False)
    assert (done.returncode, done.stderr) == (0, "") and done.stdout.startswith("9.")


@linux
def test_a_command_that_fails_is_named_with_what_it_said():
    from mycodo.admin.system import System

    with pytest.raises(AdminError, match=r"^sh -c echo no such bus >&2; exit 3 failed:\nno such bus$"):
        System().run(["sh", "-c", "echo no such bus >&2; exit 3"])
    # What a command that handles tokens printed is left out
    with pytest.raises(AdminError, match=r"^sh -c echo the-token; exit 1 failed$"):
        System().run(["sh", "-c", "echo the-token; exit 1"], secret=True)
    with pytest.raises(AdminError, match="no-such-program-here couldn't be run"):
        System().run(["no-such-program-here"])
    assert System().run(["sh", "-c", "exit 3"], check=False).code == 3


@linux
def test_the_service_that_runs_users_modules_is_set_up(system, ready):
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    units = system.path("/etc/systemd/system")
    service = (units / "mycodo-modules.service").read_text(encoding="utf-8")
    socket = (units / "mycodo-modules.socket").read_text(encoding="utf-8")
    assert "User=mycodo-modules\n" in service and "ExecStart=/opt/mycodo/current/venv/bin/mycodo-modules\n" in service
    # Nothing of Mycodo's can be read by a module
    assert "InaccessiblePaths=-/etc/mycodo -/var/lib/mycodo -/run/mycodo -/var/cache/mycodo" in service
    # Only the daemon connects
    assert "ListenSequentialPacket=/run/mycodo-modules.sock\n" in socket
    assert "SocketUser=mycodo\n" in socket and "SocketMode=0600\n" in socket
    # A shutdown of the system doesn't end them before the daemon has stopped the users' Outputs through them
    assert "DefaultDependencies=no\n" in service and "DefaultDependencies=no\n" in socket
    # And the service can be started while the system shuts down, for a daemon that ended without stopping them:
    # systemd starts nothing before what it's ordered after has stopped. StateDirectory= orders after a unit that
    # stops last (systemd-remount-fs.service), so the installer makes the folder.
    assert not [line for line in service.splitlines() if line.startswith(("After=", "StateDirectory"))]
    assert "Environment=STATE_DIRECTORY=/var/lib/mycodo-modules\n" in service
    assert "ReadWritePaths=/var/lib/mycodo-modules\n" in service
    assert system.path("/var/lib/mycodo-modules").is_dir()
    assert system.owned["var/lib/mycodo-modules"] == ("mycodo-modules", "mycodo-modules", 0o711)
    # The daemon is started after the socket, and not after the service: see the unit
    daemon = (units / "mycodo-daemon.service").read_text(encoding="utf-8")
    assert "After=network.target influxdb.service mycodo-modules.socket\n" in daemon
    assert "Wants=mycodo-modules.socket\n" in daemon and "mycodo-modules.service" not in daemon
    # The usual IDs: nothing about them in the unit or the settings
    assert system.looked_for_ids == (70000, 6000)
    assert "MYCODO_FIRST_ID" not in service and "modules" not in settings(system)
    assert "mycodo-modules.socket" in system.running


@linux
def test_user_ids_that_are_in_use_are_said_before_anything_is_changed(system, ready):
    system.taken_ids = ["the user backup-agent (70010)", "the group lab (70500)", "a's range", "b's range"]
    with pytest.raises(AdminError) as refused:
        install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    assert "the user IDs 70000 to 75999, each as its own" in str(refused.value)
    assert "the user backup-agent (70010), the group lab (70500), a's range, and 1 more" in str(refused.value)
    assert "--modules-first-id" in str(refused.value)
    assert not system.ran("useradd") and not system.path("/opt/mycodo").exists()
    # Another range, which is kept for the installs after it
    system.taken_ids = []
    chosen = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, modules_first_id=200000)
    install.install(system, chosen, quiet)
    assert system.looked_for_ids == (200000, 6000) and settings(system)["modules"] == {"first_id": 200000}
    service = system.path("/etc/systemd/system/mycodo-modules.service").read_text(encoding="utf-8")
    assert "Environment=MYCODO_FIRST_ID=200000\n" in service
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    assert system.looked_for_ids == (200000, 6000) and settings(system)["modules"] == {"first_id": 200000}
    # In use by now: said at the next install, also for the range that was chosen
    system.taken_ids = ["the user late (200001)"]
    with pytest.raises(AdminError, match="200000 to 205999"):
        install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    # Back to the usual ones
    system.taken_ids = []
    usual = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, modules_first_id=70000)
    install.install(system, usual, quiet)
    assert "modules" not in settings(system)
    assert "MYCODO_FIRST_ID" not in system.path("/etc/systemd/system/mycodo-modules.service").read_text()
    # Nobody's ID is never a module's
    nobody = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, modules_first_id=60000)
    with pytest.raises(AdminError, match="65534 is nobody's"):
        install.install(system, nobody, quiet)


def test_the_ids_of_the_service_and_the_installer_are_the_same():
    """The installer looks whether the IDs are free that the service then uses."""
    from mycodo.admin import system as admin
    from mycodo.config import Config

    assert Config().modules_first_id == admin.MODULES_FIRST_ID == 70000
    assert admin.MODULES_IDS == admin.MODULES_DEVICE_IDS + admin.MODULES_SHORT_IDS == 6000


@linux
def test_going_back_has_the_socket_of_the_users_modules_listen_again(system, ready, monkeypatch):
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    system.answers["git -C"] = Result(0, "aaaaaaaaa\n", "")
    system.answers[START] = Result(1, "", "Job for mycodo-daemon.service failed")
    with pytest.raises(AdminError, match="The daemon didn't start"):
        install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    assert "systemctl start mycodo-modules.socket" in system.ran("systemctl start")
    assert "mycodo-modules.socket" in system.running


@linux
@pytest.mark.parametrize("first", [3_000_000_000, 2**32, 2_000_000_001, 999, 0, -5])
def test_a_first_id_that_cant_be_one_is_refused_before_its_written(system, ready, first):
    """Written into the settings, it would keep the daemon from starting, and every install after it."""
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    wrong = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, modules_first_id=first)
    with pytest.raises(AdminError, match=f"--modules-first-id is a user ID from 1000 to 2000000000, and {first} isn't"):
        install.install(system, wrong, quiet)
    assert not system.ran("useradd") and not system.path("/etc/mycodo").exists()
    # On an installation that runs: the settings stay as they were, and the next install works
    install.install(system, options, quiet)
    before = system.path("/etc/mycodo/mycodo.toml").read_text(encoding="utf-8")
    with pytest.raises(AdminError, match="--modules-first-id is a user ID"):
        install.install(system, wrong, quiet)
    assert system.path("/etc/mycodo/mycodo.toml").read_text(encoding="utf-8") == before
    install.install(system, options, quiet)


@linux
def test_a_mistake_in_the_settings_is_said_and_not_something_about_ids(system, ready):
    """The IDs to look at are in that file: with the usual ones looked at instead, the advice would be about them."""
    chosen = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, modules_first_id=200000)
    install.install(system, chosen, quiet)
    file = system.path("/etc/mycodo/mycodo.toml")
    right = file.read_text(encoding="utf-8")
    # The usual range is in use here, and the chosen one isn't
    system.taken_ids = ["the user backup-agent (70010)"]
    system.ids_taken = lambda first, count: system.taken_ids if first == 70000 else []
    options = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True)
    install.install(system, options, quiet)
    for mistake, said in (
        ("[modules\n", "/etc/mycodo/mycodo.toml can't be read"),
        (right + "[nothing]\n", "/etc/mycodo/mycodo.toml: unknown section [nothing]"),
        (right.replace("first_id = 200000", 'first_id = "200000"'), "first_id in [modules] is a user ID from 1000"),
    ):
        file.write_text(mistake, encoding="utf-8")
        ran = len(system.commands)
        with pytest.raises(AdminError) as refused:
            install.install(system, options, quiet)
        assert said in str(refused.value) and "--modules-first-id" not in str(refused.value)
        # Before anything is built or stopped
        assert not [words for words in system.commands[ran:] if words[0] == "systemctl" or words[1:2] == ["sync"]]


@linux
def test_every_line_of_the_ranges_given_out_is_read(system):
    """One line that can't be read doesn't hide the ranges after it: the install is refused, and names the line."""
    from mycodo.admin.system import System

    def taken(first, count):
        return [one for one in System.ids_taken(system, first, count) if "range in" in one]

    etc = system.path("/etc")
    etc.mkdir(parents=True, exist_ok=True)
    (etc / "subuid").write_text("# who has what\n\nkiz:100000:65536\nlab:3000500:2000\n", encoding="utf-8")
    assert taken(3_000_000, 6000) == ["lab's range in /etc/subuid (3000500 to 3002499)"]
    assert taken(3_002_500, 6000) == [] and taken(2_994_501, 6000) == [
        "lab's range in /etc/subuid (3000500 to 3002499)"
    ]
    (etc / "subgid").write_text("lab:3000500:2000\n", encoding="utf-8")
    assert len(taken(3_000_000, 6000)) == 2
    for wrong in ("what is this", "lab:3000500:2000:more", "lab:many:2000", "lab:3000500"):
        (etc / "subuid").write_text(f"kiz:100000:65536\n{wrong}\nlab:3000500:2000\n", encoding="utf-8")
        with pytest.raises(AdminError, match="Line 2 of /etc/subuid can't be read"):
            taken(3_000_000, 6000)


@linux
def test_going_back_to_a_release_from_before_users_modules_ran_apart(system, ready, monkeypatch):
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    (first,) = releases(system)
    system.path(f"/opt/mycodo/releases/{first}/venv/bin/mycodo-modules").unlink()
    for unit in ("mycodo-modules.socket", "mycodo-modules.service"):
        system.running.discard(unit)
        (system.path("/etc/systemd/system") / unit).unlink()
    system.answers["git -C"] = Result(0, "aaaaaaaaa\n", "")
    system.answers[START] = Result(1, "", "Job for mycodo-daemon.service failed")
    with pytest.raises(AdminError, match="The daemon didn't start"):
        install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    assert current(system) == first
    # Its socket doesn't listen for a service that has nothing to run. The daemon's unit wants the socket, so the
    # unit files go: a unit that isn't there is wanted in vain.
    units = system.path("/etc/systemd/system")
    assert not (units / "mycodo-modules.socket").exists() and not (units / "mycodo-modules.service").exists()
    assert "systemctl disable --quiet mycodo-modules.socket" in system.ran("systemctl disable")
    assert "systemctl start mycodo-modules.socket" not in system.ran("systemctl start")
    assert "mycodo-modules.socket" not in system.running
    # The next install has them again
    system.answers.pop(START)
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), quiet)
    assert (units / "mycodo-modules.socket").exists() and "mycodo-modules.socket" in system.running


@linux
def test_changing_the_first_id_says_that_devices_keep_theirs(system, ready):
    said = []
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert not [line for line in said if "user IDs" in line]
    system.path("/var/lib/mycodo-modules/ids.json").write_text('{"a": 70000, "b": 70001}', encoding="ascii")
    chosen = install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, modules_first_id=200000)
    install.install(system, chosen, said.append)
    assert "Users' modules run as the user IDs 200000 to 205999 from now on" in said
    (note,) = [line for line in said if line.startswith("Note: 2 of the devices that run users' modules")]
    assert "keep it" in note
    # The same again changes nothing, and says nothing
    said.clear()
    install.install(system, chosen, said.append)
    assert not [line for line in said if "user IDs" in line]
