"""mycodo-admin status and service: how the installation is doing, and starting and stopping it."""

import http.client
import json
import os
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mycodo import config
from mycodo.admin import influxdb
from mycodo.admin.system import CONFIG, CURRENT, DAEMON_UNIT, ETC, RELEASES, AdminError, System
from mycodo.admin.system import say as say_aloud

Say = Callable[[str], None]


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
    connection = _SocketConnection(path, timeout)
    try:
        connection.request("GET", "/status")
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

    active = system.run(["systemctl", "is-active", DAEMON_UNIT], check=False).out.strip() or "unknown"
    enabled = system.run(["systemctl", "is-enabled", DAEMON_UNIT], check=False).out.strip() or "unknown"
    say(f"Daemon service: {active}, {enabled} at boot")
    problems += active != "active"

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
    free = system.free_space(system.path(settings.data_dir))
    say(f"Free space for data: {free / 2**30:.1f} GB")
    return 1 if problems else 0


def service(system: System, action: str, say: Say = say_aloud) -> None:
    """Start, stop or restart the daemon."""
    if not system.is_root():
        raise AdminError(f"To {action} the daemon, run this with sudo")
    system.run(["systemctl", action, DAEMON_UNIT])
    say(f"The daemon is {action}ed" if action != "stop" else "The daemon is stopped")
