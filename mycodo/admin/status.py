"""mycodo-admin status and service: how the installation is doing, and starting and stopping it."""

import http.client
import json
import os
import socket
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mycodo import config
from mycodo.admin import influxdb, web
from mycodo.admin.system import (
    CONFIG,
    CURRENT,
    DAEMON_UNIT,
    ETC,
    INFO,
    MODULES_SOCKET_UNIT,
    MODULES_UNIT,
    NOTE,
    RELEASES,
    WEB_SOCKET_UNIT,
    WEB_UNIT,
    AdminError,
    System,
)
from mycodo.admin.system import say as say_aloud

Say = Callable[[str], None]
# Seconds the daemon and the web server get to answer after they're started
START_TIMEOUT = 90.0


class _SocketConnection(http.client.HTTPConnection):
    """HTTP over a Unix socket: how the daemon's control API is reached."""

    def __init__(self, path: Path, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self._path))


def daemon_status(path: Path, timeout: float = 5.0) -> dict[str, Any] | None:
    """What the daemon says about itself on its socket, or None when it doesn't answer."""
    return ask_daemon(path, "/status", timeout)


def web_ready(path: Path, timeout: float = 5.0) -> bool:
    """Whether the web server answers on its socket."""
    answer = ask_daemon(path, "/ready", timeout)
    return answer is not None and bool(answer.get("mycodo"))


def ask_daemon(path: Path, what: str, timeout: float = 5.0) -> dict[str, Any] | None:
    """What a service answers on its socket, or None when it doesn't."""
    connection = _SocketConnection(path, timeout)
    try:
        connection.request("GET", what)
        response = connection.getresponse()
        answer = json.loads(response.read())
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        # AttributeError: a system without Unix sockets
        return None
    finally:
        connection.close()
    return answer if response.status == 200 and isinstance(answer, dict) else None


def status(system: System, say: Say = say_aloud) -> int:
    """Say how the installation is doing. Returns 1 when something needs looking at."""
    problems = 0
    link = system.path(CURRENT)
    if not link.is_symlink():
        say("Mycodo isn't installed here (there's no /opt/mycodo/current).")
        return 1
    running = Path(os.readlink(link)).name
    others = sorted(folder.name for folder in system.path(RELEASES).iterdir() if folder.name != running)
    say(f"Release: {running}" + (f" (also kept: {', '.join(others)})" if others else ""))

    about = json.loads((link / INFO).read_text(encoding="utf-8")) if (link / INFO).is_file() else {}
    if about.get("commit"):
        say(f"Commit: {about['commit']} of {about.get('committed')}")
    if system.path(NOTE).exists():
        say("An install is being done now, or was cut off. If none is, put it right: sudo mycodo-admin recover")
        problems += 1
    active = system.run(["systemctl", "is-active", DAEMON_UNIT], check=False).out.strip() or "unknown"
    enabled = system.run(["systemctl", "is-enabled", DAEMON_UNIT], check=False).out.strip() or "unknown"
    say(f"Daemon service: {active}, {enabled} at boot")
    problems += active != "active"
    web_active = system.run(["systemctl", "is-active", WEB_UNIT], check=False).out.strip() or "unknown"
    web_enabled = system.run(["systemctl", "is-enabled", WEB_UNIT], check=False).out.strip() or "unknown"
    say(f"Web service: {web_active}, {web_enabled} at boot")
    problems += web_active != "active"
    # Started when the daemon first has a module of a user's to run, so it's fine for it not to be running
    listening = system.run(["systemctl", "is-active", MODULES_SOCKET_UNIT], check=False).out.strip() or "unknown"
    modules = system.run(["systemctl", "is-active", MODULES_UNIT], check=False).out.strip() or "unknown"
    if listening == "active":
        say(f"Service for users' modules: {'running' if modules == 'active' else 'ready, none is running'}")
    else:
        say(f"Service for users' modules: its socket is {listening}, so users' own modules can't run")
        problems += 1

    if not os.access(system.path(ETC), os.R_OK | os.X_OK) or not os.access(system.path(CONFIG), os.R_OK):
        # Without them the rest would be said about settings this installation doesn't have
        say(f"Settings: {CONFIG} can only be read by root and the mycodo group: run this with sudo")
        return 1
    try:
        settings = config.load(system.path(CONFIG))
    except config.ConfigError as error:
        say(f"Settings: {error}")
        return 1
    answer = daemon_status(system.path(settings.daemon_socket))
    if answer is None:
        say(f"Daemon: doesn't answer on {settings.daemon_socket}")
        problems += 1
    else:
        devices = answer.get("devices") or {}
        counted = ", ".join(f"{count} {state}" for state, count in devices.items()) or "none active"
        say(f"Daemon: Mycodo {answer.get('version')}, running since {answer.get('started_at')}")
        say(f"Devices: {counted}")
        problems += bool(devices.get("error"))
        measurements = answer.get("measurements") or {}
        if measurements.get("store_reachable"):
            say(f"Measurements: stored as they come ({measurements.get('waiting', 0)} waiting to be written)")
        else:
            say(f"Measurements: InfluxDB can't be written to, {measurements.get('waiting', 0)} are waiting")
            problems += 1
    if influxdb.reachable(settings.influxdb_url):
        say(f"InfluxDB: answers at {settings.influxdb_url}, bucket {settings.influxdb_bucket}")
    else:
        say(f"InfluxDB: doesn't answer at {settings.influxdb_url}")
        problems += 1
    if not settings.influxdb_token:
        say(f"InfluxDB: no token in {CONFIG}, so measurements aren't stored")
        problems += 1
    if not settings.web_nginx_site:
        say("Web interface: not put into nginx by Mycodo (nginx_site = false)")
    elif system.web_answers(settings.web_https_port):
        say(f"Web interface: {web.address(system, settings.web_https_port)}")
    else:
        say(f"Web interface: doesn't answer through nginx at https://127.0.0.1:{settings.web_https_port}/")
        problems += 1
    free = system.free_space(system.path(settings.data_dir))
    say(f"Free space for data: {free / 2**30:.1f} GB")
    return 1 if problems else 0


def service(system: System, action: str, say: Say = say_aloud) -> None:
    """Start, stop or restart Mycodo: the daemon and the web server."""
    if not system.is_root():
        raise AdminError(f"To {action} Mycodo, run this with sudo")
    if action == "stop":
        # With its socket: a request that arrives on that would start the web server again
        system.run(["systemctl", "stop", WEB_SOCKET_UNIT, WEB_UNIT, DAEMON_UNIT])
        say("Mycodo is stopped")
        return
    system.run(["systemctl", action, DAEMON_UNIT, WEB_UNIT])
    try:
        settings = config.load(system.path(CONFIG))
    except config.ConfigError as error:
        raise AdminError(str(error)) from None
    # Started isn't answering yet: the web server takes a few seconds on a Raspberry Pi
    until = time.monotonic() + START_TIMEOUT
    while True:
        silent = None
        if daemon_status(system.path(settings.daemon_socket)) is None:
            silent = ("daemon", DAEMON_UNIT)
        elif not web_ready(system.path(settings.web_socket)):
            silent = ("web server", WEB_UNIT)
        if silent is None:
            break
        if time.monotonic() >= until:
            raise AdminError(
                f"Mycodo is {action}ed, but its {silent[0]} doesn't answer. Its log: journalctl -u {silent[1]} -n 50"
            )
        time.sleep(0.5)
    say(f"Mycodo is {action}ed")
