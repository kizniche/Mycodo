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
            program = Path(env["UV_PROJECT_ENVIRONMENT"]) / "bin/mycodo-daemon"
            program.parent.mkdir(parents=True)
            program.write_text("", encoding="utf-8")

    system.effects.append(build)
    system.answers["/usr/bin/python3 -c"] = Result(0, "True\n", "")
    system.answers["git -C"] = Result(0, "616174814\n", "")
    monkeypatch.setattr(install, "daemon_status", lambda socket: DAEMON if system.active else None)
    monkeypatch.setattr(status, "daemon_status", lambda socket: DAEMON if system.active else None)
    monkeypatch.delenv("SUDO_USER", raising=False)
    return install.Options(source=source, uv=str(uv))


def releases(system):
    return sorted(folder.name for folder in system.path("/opt/mycodo/releases").iterdir())


def settings(system):
    return tomllib.loads(system.path("/etc/mycodo/mycodo.toml").read_text(encoding="utf-8"))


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
        "--project", str(ready.source),
    ]  # fmt: skip
    assert system.environments[sync]["UV_PROJECT_ENVIRONMENT"] == str(
        system.path(f"/opt/mycodo/releases/{release}/venv")
    )
    assert system.environments[sync]["UV_PYTHON_DOWNLOADS"] == "never"
    assert os.readlink(system.path("/opt/mycodo/current")) == f"releases/{release}"
    assert os.readlink(system.path("/usr/local/bin/mycodo-admin")) == "/opt/mycodo/current/venv/bin/mycodo-admin"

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
    assert system.ran("systemctl")[-4:] == [
        "systemctl daemon-reload",
        "systemctl enable --quiet mycodo-daemon.service",
        "systemctl is-active --quiet mycodo-daemon.service",
        "systemctl start mycodo-daemon.service",
    ]
    assert said[-1] == f"Mycodo {release} is installed and its daemon is running. See: mycodo-admin status"
    # Nothing that was said holds a token
    assert saved["token"] not in "\n".join(said) and operator not in "\n".join(said)


@linux
def test_installing_again_switches_to_a_new_release_and_keeps_the_one_before(system, ready, influx):
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url)
    install.install(system, options, lambda line: None)
    first, token = releases(system)[0], settings(system)["influxdb"]["token"]
    asked = len(influx.requests)
    system.answers["git -C"] = Result(0, "aaaaaaaaa\n", "")
    said = []
    install.install(system, options, said.append)
    second = next(name for name in releases(system) if name != first)
    assert os.readlink(system.path("/opt/mycodo/current")) == f"releases/{second}"
    assert releases(system) == sorted([first, second])
    # The daemon was stopped for the switch, and the settings and the token are the ones from before
    assert "Stopping the daemon" in said and "Writing /etc/mycodo/mycodo.toml" not in said
    assert settings(system)["influxdb"]["token"] == token and len(influx.requests) == asked
    assert system.ran("useradd") == system.ran("useradd")[:1]
    # A third: the oldest goes
    system.answers["git -C"] = Result(0, "bbbbbbbbb\n", "")
    install.install(system, options, said.append)
    assert first not in releases(system) and len(releases(system)) == 2
    assert f"Removing the old release {first}" in said


@linux
def test_a_daemon_that_doesnt_come_up_puts_the_release_before_back(system, ready, influx, monkeypatch):
    options = install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url)
    install.install(system, options, lambda line: None)
    (first,) = releases(system)
    monkeypatch.setattr(install, "daemon_status", lambda socket: None)
    monkeypatch.setattr(install, "HEALTH_TIMEOUT", 0.2)
    said = []
    with pytest.raises(AdminError, match="didn't answer on /run/mycodo/daemon.sock within 0.2 seconds") as error:
        install.install(system, options, said.append)
    assert "journalctl -u mycodo-daemon.service" in str(error.value)
    assert os.readlink(system.path("/opt/mycodo/current")) == f"releases/{first}"
    assert releases(system) == [first]
    assert system.ran("systemctl")[-1] == "systemctl start mycodo-daemon.service" and system.active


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
    install.install(
        system,
        install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_token_file=token_file),
        lambda line: None,
    )
    # A bucket called mycodo was someone else's (Mycodo 8's): Mycodo 9 gets its own
    saved = settings(system)["influxdb"]
    assert saved["bucket"] == "mycodo9" and set(influx.buckets) == {"mycodo", "mycodo9"}
    assert influx.tokens[saved["token"]]["permissions"][0]["resource"]["id"] == influx.buckets["mycodo9"]["id"]
    # The token that was given isn't kept
    assert not system.path("/etc/mycodo/influxdb-operator-token").exists()


@linux
def test_influxdbs_recovery_makes_a_token_and_takes_it_away_again(system, ready, influx):
    influx.set_up_by_someone_else()
    bolt = system.path("/var/lib/influxdb/influxd.bolt")
    bolt.parent.mkdir(parents=True)
    bolt.write_text("", encoding="utf-8")
    system.answers["/usr/bin/influxd recovery user list"] = Result(0, "ID\t\t\tName\n00000000000000aa\tsomeone\n", "")
    system.answers["/usr/bin/influxd recovery org list"] = Result(0, "ID\t\t\tName\n00000000000000bb\tmycodo\n", "")
    made = []

    def recovery(words, env):
        if words[1:4] == ["recovery", "auth", "create-operator"]:
            made.append(influx.add_operator("someone's Recovery Token"))
            system.answers["/usr/bin/influxd recovery auth create-operator"] = Result(0, influx.recovery_table(), "")

    system.effects.append(recovery)
    said = []
    install.install(
        system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_recover=True),
        said.append,
    )  # fmt: skip
    assert "InfluxDB is set up already: stopping it for a moment to make a token for Mycodo" in said
    # InfluxDB was stopped for the recovery commands, which ran as its own user, and started again
    start = system.commands.index(["systemctl", "stop", "influxdb"])
    assert [words[:5] for words in system.commands[start : start + 5]] == [
        ["systemctl", "stop", "influxdb"],
        ["as:influxdb", "/usr/bin/influxd", "recovery", "user", "list"],
        ["as:influxdb", "/usr/bin/influxd", "recovery", "org", "list"],
        ["as:influxdb", "/usr/bin/influxd", "recovery", "auth", "create-operator"],
        ["systemctl", "start", "influxdb"],
    ]
    assert system.commands[start + 3][-4:] == ["--org", "mycodo", "--username", "someone"]
    # The recovery token is gone again, and the daemon's own token is there
    (token_id, recovered), = made
    assert recovered not in influx.tokens
    assert settings(system)["influxdb"]["token"] in influx.tokens
    assert recovered not in "\n".join(said)


@linux
def test_influxdb_is_started_again_when_its_recovery_fails(system, ready, influx):
    influx.set_up_by_someone_else()
    bolt = system.path("/var/lib/influxdb/influxd.bolt")
    bolt.parent.mkdir(parents=True)
    bolt.write_text("", encoding="utf-8")
    system.answers["/usr/bin/influxd recovery user list"] = Result(1, "", "unable to open boltdb file")
    with pytest.raises(AdminError, match="unable to open boltdb file"):
        install.install(
            system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url, influxdb_recover=True)
        )
    assert system.ran("systemctl st") == ["systemctl stop influxdb", "systemctl start influxdb"]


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
    assert system.ran("systemctl st")[-2:] == [
        "systemctl stop mycodo-daemon.service",
        "systemctl start mycodo-daemon.service",
    ]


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
def test_uninstalling_keeps_what_the_user_made_unless_told(system, ready):
    install.install(system, install.Options(source=ready.source, uv=ready.uv, no_influxdb=True), lambda line: None)
    system.path("/var/lib/mycodo").mkdir(parents=True)
    said = []
    install.uninstall(system, say=said.append)
    assert not system.path("/opt/mycodo").exists()
    assert not system.path("/etc/systemd/system/mycodo-daemon.service").exists()
    assert not system.path("/usr/local/bin/mycodo-admin").is_symlink()
    assert "systemctl disable --now --quiet mycodo-daemon.service" in system.ran("systemctl disable")
    assert system.path("/var/lib/mycodo").exists() and system.path("/etc/mycodo/mycodo.toml").exists()
    assert said[-1] == "Kept: /var/lib/mycodo and /etc/mycodo. To remove them too: mycodo-admin uninstall --purge"
    # Mycodo 8 keeps its logs in /var/log/mycodo too: they stay while it's installed
    for folder in ("/var/log/mycodo", "/opt/Mycodo"):
        system.path(folder).mkdir(parents=True)
    install.uninstall(system, purge=True, say=said.append)
    assert not system.path("/var/lib/mycodo").exists() and not system.path("/etc/mycodo").exists()
    assert system.path("/var/log/mycodo").exists()
    system.path("/opt/Mycodo").rmdir()
    install.uninstall(system, purge=True, say=said.append)
    assert not system.path("/var/log/mycodo").exists()


@linux
def test_status_says_how_the_installation_is_doing(system, ready, influx, monkeypatch):
    said = []
    assert status.status(system, said.append) == 1
    assert said == ["Mycodo isn't installed here (there's no /opt/mycodo/current)."]
    install.install(
        system, install.Options(source=ready.source, uv=ready.uv, influxdb_url=influx.url), lambda line: None
    )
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
