"""mycodo-admin install, uninstall, status and service, on a stand-in system."""

import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from mycodo.admin import install, status
from mycodo.admin.cli import main
from mycodo.admin.system import AdminError, Result

linux = pytest.mark.skipif(sys.platform == "win32", reason="An installation is made of links and Unix sockets")

DAEMON = {
    "version": "9.0.0.dev0",
    "started_at": "2026-12-19T16:00:00+00:00",
    "devices": {"running": 2},
    "measurements": {"waiting": 0, "store_reachable": True},
}
STOP, START = "systemctl stop mycodo-daemon.service", "systemctl start mycodo-daemon.service"


@pytest.fixture
def source(tmp_path):
    """A folder that looks like a checkout of Mycodo."""
    folder = tmp_path / "checkout"
    (folder / "mycodo").mkdir(parents=True)
    for name in ("pyproject.toml", "uv.lock", "mycodo/__init__.py"):
        (folder / name).write_text("", encoding="utf-8")
    return folder


@pytest.fixture
def ready(system, source, tmp_path, monkeypatch):
    """A system an install works on: uv builds a release, Python is new enough, and the daemon answers."""
    uv = tmp_path / "uv"
    uv.write_text("", encoding="utf-8")

    def build(words, env):
        if words[:2] == [str(uv), "sync"]:
            venv = Path(env["UV_PROJECT_ENVIRONMENT"])
            (venv / "bin").mkdir(parents=True)
            (venv / "bin/mycodo-daemon").write_text("", encoding="utf-8")
            # uv leaves a lock file anyone can write
            (venv / ".lock").write_text("", encoding="utf-8")
            (venv / ".lock").chmod(0o666)

    system.effects.append(build)
    system.answers["/usr/bin/python3 -c"] = Result(0, "True\n", "")
    system.answers["git -C"] = Result(0, "616174814\n", "")
    monkeypatch.setattr(install, "daemon_status", lambda socket: DAEMON if system.active else None)
    monkeypatch.setattr(status, "daemon_status", lambda socket: DAEMON if system.active else None)
    monkeypatch.delenv("SUDO_USER", raising=False)
    return install.Options(source=source, uv=str(uv))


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
        "useradd --system --user-group --home-dir /var/lib/mycodo --no-create-home --shell /usr/sbin/nologin mycodo"
    ]
    assert system.users["mycodo"] == {"mycodo", "gpio", "i2c", "spi", "dialout", "video"}

    # One release, built from the lock file with the system's Python, and current points at it
    (release,) = releases(system)
    assert release.startswith("dev-") and release.endswith("-616174814")
    sync = system.commands.index(next(words for words in system.commands if words[1:2] == ["sync"]))
    assert system.commands[sync][1:] == [
        "sync", "--locked", "--no-dev", "--no-editable", "--compile-bytecode", "--python", "/usr/bin/python3",
        # Without this uv installs the build it kept from the last install: the code from before
        "--reinstall-package", "mycodo",
        "--project", str(ready.source),
    ]  # fmt: skip
    venv = system.path(f"/opt/mycodo/releases/{release}/venv")
    assert system.environments[sync]["UV_PROJECT_ENVIRONMENT"] == str(venv)
    assert system.environments[sync]["UV_PYTHON_DOWNLOADS"] == "never"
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
    assert system.ran("systemctl")[-5:] == [
        "systemctl daemon-reload",
        "systemctl enable --quiet mycodo-daemon.service",
        "systemctl is-active --quiet mycodo-daemon.service",
        STOP,
        START,
    ]
    assert said[-1] == f"Mycodo {release} is installed and its daemon is running. See: mycodo-admin status"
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
    assert "Stopping the daemon" in said and "Writing /etc/mycodo/mycodo.toml" not in said
    assert settings(system)["influxdb"]["token"] == token and len(influx.requests) == asked
    assert system.ran("useradd") == system.ran("useradd")[:1]
    # A third: the oldest goes
    system.answers["git -C"] = Result(0, "bbbbbbbbb\n", "")
    install.install(system, options, said.append)
    assert releases(system) == sorted([second, current(system)])
    assert f"Removing the old release {first}" in said


@linux
def test_a_daemon_that_doesnt_come_up_puts_the_release_before_back(system, ready, influx, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url)
    install.install(system, options, quiet)
    (first,) = releases(system)
    monkeypatch.setattr(install, "daemon_status", lambda socket: None)
    monkeypatch.setattr(install, "HEALTH_TIMEOUT", 0.2)
    system.answers["journalctl -u mycodo-daemon.service"] = Result(0, "ERROR The settings database is at 0002\n", "")
    said = []
    with pytest.raises(AdminError, match="didn't answer on /run/mycodo/daemon.sock within 0.2 seconds") as error:
        install.install(system, options, said.append)
    # Why is said with it: the daemon's own last lines
    log = "The last lines of its log (journalctl -u mycodo-daemon.service):\nERROR The settings database is at 0002"
    assert log in str(error.value)
    assert current(system) == first and releases(system) == [first]
    assert said[-1] == f"Putting the release before back: {first}"
    assert system.ran("systemctl")[-1] == START and system.active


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
    monkeypatch.setattr(install, "daemon_status", lambda socket: None)
    monkeypatch.setattr(install, "HEALTH_TIMEOUT", 0.2)
    with pytest.raises(AdminError, match="didn't answer"):
        install.install(
            system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, new_database=True), quiet
        )
    # The release before runs again with the database it had, not the one the new release made
    assert current(system) == first and system.active
    assert database.read_text(encoding="utf-8") == "the user's settings"
    assert database.with_name("mycodo.db-wal").read_text(encoding="utf-8") == "the last changes"
    assert sorted(file.name for file in database.parent.iterdir()) == ["mycodo.db", "mycodo.db-wal"]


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
    assert releases(system) == [first] and current(system) == first and system.active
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
    switch = install._switch

    def fails_once(system, release):
        if release.name != first:
            raise OSError("No space left on device")
        switch(system, release)

    monkeypatch.setattr(install, "_switch", fails_once)
    with pytest.raises(OSError, match="No space left"):
        install.install(system, options, quiet)
    assert current(system) == first and releases(system) == [first]
    assert system.ran("systemctl")[-1] == START and system.active
    monkeypatch.setattr(install, "_switch", switch)

    # Something else where mycodo-admin's link goes doesn't stop an install
    command = system.path("/usr/local/bin/mycodo-admin")
    command.unlink()
    command.write_text("someone's own script", encoding="utf-8")
    said = []
    install.install(system, options, said.append)
    assert system.active and command.read_text(encoding="utf-8") == "someone's own script"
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
    monkeypatch.setattr(install, "daemon_status", lambda socket: None)
    monkeypatch.setattr(install, "HEALTH_TIMEOUT", 0.2)

    def no_terminal(*arguments, **more):
        raise OSError(5, "Input/output error")

    # As after a dropped SSH session: there's nobody to print to any more
    monkeypatch.setattr(system_module, "print", no_terminal, raising=False)
    with pytest.raises(AdminError, match="didn't answer"):
        install.install(system, options)
    assert current(system) == first and releases(system) == [first] and system.active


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
    assert system.ran("systemctl")[-1] == START and system.active


@linux
def test_tidying_up_that_fails_doesnt_undo_an_install_that_worked(system, ready, monkeypatch):
    def read_only(*arguments):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(install, "_admin_command", read_only)
    said = []
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert system.active and len(releases(system)) == 1
    assert said[-2] == "Not everything could be tidied up after the install: [Errno 30] Read-only file system"
    assert said[-1].endswith("is installed and its daemon is running. See: mycodo-admin status")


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
    assert system.ran("systemctl")[-2:] == [STOP, "systemctl disable --quiet mycodo-daemon.service"]
    assert said[-1] == "The daemon is left stopped"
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
    options = install.Options(
        source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_token_file=token_file
    )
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
    assert aside.startswith("mycodo.db.before-dev-") and not database.exists()
    # It was moved while the daemon was stopped
    assert system.ran("systemctl st")[-2:] == [STOP, START]
    # Without starting: the daemon is stopped, and that's said
    install.install(
        system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True, no_start=True), said.append
    )
    assert not system.active and said[-1].endswith("The daemon is stopped: mycodo-admin service start")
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
def test_a_user_mycodo_8_made_is_used_and_what_it_can_reach_is_said(system, ready):
    system.users["mycodo"] = {"mycodo", "root", "adm", "kmem", "dialout", "video", "i2c", "gpio"}
    said = []
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), said.append)
    assert not system.ran("useradd") and system.ran("usermod") == ["usermod --append --groups spi mycodo"]
    assert (
        "Note: the mycodo user is also in the groups root, adm, kmem, as Mycodo 8 set it up. "
        "Modules can read more of the system through them than they need." in said
    )


@linux
def test_uninstalling_keeps_what_the_user_made_unless_told(system, ready, influx):
    install.install(system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url), quiet)
    for folder in ("/var/lib/mycodo", "/var/cache/mycodo", "/var/log/mycodo", "/opt/Mycodo"):
        system.path(folder).mkdir(parents=True)
    said = []
    install.uninstall(system, say=said.append)
    assert not system.path("/opt/mycodo").exists() and not system.path("/var/cache/mycodo-admin").exists()
    assert not system.path("/etc/systemd/system/mycodo-daemon.service").exists()
    assert not system.path("/usr/local/bin/mycodo-admin").is_symlink()
    assert "systemctl disable --now --quiet mycodo-daemon.service" in system.ran("systemctl disable")
    assert system.path("/var/lib/mycodo").exists() and system.path("/etc/mycodo/mycodo.toml").exists()
    assert said[-1] == "Kept: /var/lib/mycodo and /etc/mycodo. To remove them too: mycodo-admin uninstall --purge"
    # With Mycodo 8 installed too, what it shares with it stays. Its logs are never Mycodo 9's to remove.
    install.uninstall(system, purge=True, say=said.append)
    assert not system.path("/var/lib/mycodo").exists() and not system.path("/etc/mycodo").exists()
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
    assert said[:5] == [
        f"Release: {release}",
        "Daemon service: active, enabled at boot",
        "Daemon: Mycodo 9.0.0.dev0, running since 2026-12-19T16:00:00+00:00",
        "Devices: 2 running",
        "Measurements: stored as they come (0 waiting to be written)",
    ]
    assert said[5] == f"InfluxDB: answers at {influx.url}, bucket mycodo"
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
    status.service(system, "stop", said.append)
    assert said[-1] == "The daemon is stopped" and not system.active
    said.clear()
    assert status.status(system, said.append) == 1
    assert said[1] == "Daemon service: inactive, enabled at boot"
    assert "Daemon: doesn't answer on /run/mycodo/daemon.sock" in said
    system.root_user = False
    with pytest.raises(AdminError, match="To restart the daemon, run this with sudo"):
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
