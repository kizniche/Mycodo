"""The mycodo-daemon command: what the mycodo-daemon service runs."""

import argparse
import asyncio
import contextlib
import faulthandler
import logging
import os
import signal
import socket
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import uvicorn
from sqlalchemy.exc import SQLAlchemyError

from mycodo import __version__
from mycodo.config import Config, ConfigError, load
from mycodo.daemon.api import create_app
from mycodo.daemon.daemon import UNSET_FILE, Daemon, DaemonError
from mycodo.db import Database, MigrationError, changed_since, copy_to, current_revision, head_revision, upgrade

logger = logging.getLogger("mycodo.daemon")


def notify(state: str) -> None:
    """Tell systemd how the service is doing (READY=1, WATCHDOG=1, STOPPING=1). Does nothing outside systemd."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address or not hasattr(socket, "AF_UNIX"):
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
        connection.sendto(state.encode(), address)


class _Server(uvicorn.Server):
    """uvicorn without its own signal handling: the daemon stops its devices before it exits."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


async def _watchdog() -> None:
    """Ping systemd at half the interval it expects, so a daemon that hangs is restarted."""
    interval = int(os.environ.get("WATCHDOG_USEC", "0")) / 2_000_000
    while interval > 0:
        notify("WATCHDOG=1")
        await asyncio.sleep(interval)


def listen(path: Path) -> socket.socket:
    """The daemon's socket, open to the mycodo user and group only from the moment it exists."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.connect(str(path))
        raise DaemonError(f"A Mycodo daemon is already running (it answers on {path})")
    # Left behind by a daemon that didn't stop cleanly
    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(0o117)
    try:
        listener.bind(str(path))
    finally:
        os.umask(previous)
    # Listening from now on: a request that comes while the devices are starting waits, and isn't refused
    listener.listen(128)
    return listener


# Seconds the server gives open requests to finish when the daemon is stopping
SHUTDOWN_TIMEOUT = 5
# Seconds the threads that ran module calls get to end, before one counts as never having returned
THREADS_TIMEOUT = 1.0


async def run(config: Config) -> None:
    config.run_dir.mkdir(parents=True, exist_ok=True)
    listener = listen(config.daemon_socket)
    try:
        daemon = Daemon.from_config(config)
    except BaseException:
        # Nothing answers on the socket, so it isn't left behind
        _close(listener, config.daemon_socket)
        raise
    server = _Server(
        uvicorn.Config(
            create_app(daemon), log_config=None, access_log=False, timeout_graceful_shutdown=SHUTDOWN_TIMEOUT
        )
    )
    stop_asked = asyncio.Event()

    def stop() -> None:
        stop_asked.set()
        server.should_exit = True
        # An open event stream would keep the server, and so the daemon, from ever stopping
        daemon.end_streams()

    # Before the devices start: a stop that's asked for while they do is a clean one too
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop)
    watchdog = asyncio.create_task(_watchdog())
    try:
        await daemon.start()
        notify("READY=1")
        if not stop_asked.is_set():
            await server.serve(sockets=[listener])
    finally:
        notify("STOPPING=1")
        watchdog.cancel()
        await daemon.stop()
        _close(listener, config.daemon_socket)


async def stop_outputs(config: Config) -> bool:
    """After the daemon has ended: its outputs to what they stop as, if it didn't get to it itself."""
    if not any((config.data_dir / name).exists() for name in ("running", UNSET_FILE)):
        # It stopped as it should, with nothing left to set. Nothing is loaded for that.
        return True
    if _answers(config.daemon_socket):
        # Run by hand while the daemon runs: the outputs are the daemon's
        logger.error("The daemon is running: its outputs are its own. This is for after it has ended")
        return False
    return await Daemon.from_config(config).stop_outputs()


def upgrade_database(config: Config, copy: Path | None) -> bool:
    """Bring the settings database to this version of Mycodo, for the installer: the daemon and the web
    server are stopped then. Nothing is changed when it can't be done.

    :param copy: where the database is copied to first, also when there's nothing to change: the new version may
        still change a device's options when it starts
    """
    if _answers(config.daemon_socket):
        logger.error("The daemon is running: stop Mycodo first (mycodo-admin service stop)")
        return False
    database = Database(config.database)
    try:
        before, needed = current_revision(database), head_revision()
        if before is not None and copy is not None:
            copy_to(database, copy)
        upgrade(database)
        if before != needed:
            logger.info("The settings database went from revision %s to %s", before, needed)
    except (MigrationError, OSError, sqlite3.Error, SQLAlchemyError) as error:
        logger.error("The settings database couldn't be upgraded, and is as it was: %s", error)
        return False
    finally:
        database.close()
    return True


def copy_database(file: Path, copy: Path) -> bool:
    """Copy a settings database, for mycodo-admin: it's root, and writes nothing where the mycodo user may."""
    if not file.is_file():
        logger.error("%s doesn't exist", file)
        return False
    database = Database(file)
    try:
        copy_to(database, copy)
    except (MigrationError, OSError, sqlite3.Error) as error:
        logger.error("%s couldn't be copied: %s", file, error)
        return False
    finally:
        database.close()
    return True


def _answers(path: Path) -> bool:
    """Whether a daemon listens on its socket: one left by a daemon that ended doesn't answer."""
    if not hasattr(socket, "AF_UNIX"):
        return False
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1.0)
    try:
        probe.connect(str(path))
    except OSError:
        return False
    finally:
        probe.close()
    return True


def _close(listener: socket.socket, path: Path) -> None:
    listener.close()
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _leave(code: int) -> int:
    """End the process, also when a module's call in a thread never returned.

    Python waits for such a thread before it exits. Everything is stopped and saved by now, so
    the process ends here, and systemd doesn't have to kill it after its stop timeout.
    """
    threads = [thread for thread in threading.enumerate() if thread.name.startswith("module")]
    # Threads with nothing to do were only just asked to end: they get a moment for it
    until = time.monotonic() + THREADS_TIMEOUT
    for thread in threads:
        thread.join(max(0.0, until - time.monotonic()))
    stuck = [thread.name for thread in threads if thread.is_alive()]
    if stuck:
        logger.warning("Leaving with %s module calls that never returned", len(stuck))
        logging.shutdown()
        os._exit(code)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mycodo-daemon", description="Runs Mycodo's devices.")
    parser.add_argument("--version", action="version", version=f"Mycodo {__version__}")
    parser.add_argument("--config", type=Path, help="the settings file (default: /etc/mycodo/mycodo.toml)")
    parser.add_argument(
        "--stop-outputs",
        action="store_true",
        help="set every Output to what it stops as, if the daemon ended without doing it, and leave: "
        "run by systemd after the daemon has ended",
    )
    parser.add_argument(
        "--upgrade-database",
        action="store_true",
        help="bring the settings database to this version of Mycodo, and leave: run by mycodo-admin install "
        "while Mycodo is stopped",
    )
    parser.add_argument(
        "--copy-database", type=Path, metavar="FILE", help="copy this settings database to --copy-to, and leave"
    )
    parser.add_argument(
        "--copy-to", type=Path, metavar="FILE", help="with --upgrade-database: copy the database here before a change"
    )
    parser.add_argument(
        "--settings-changed-since",
        type=Path,
        metavar="FILE",
        help="say yes or no: whether a newer version of Mycodo changed the settings since this copy of them was made",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    # When systemd's watchdog ends a daemon that hangs, every thread's place is in the log: it names the module
    # (Not where the error output isn't a file, as under a test)
    with contextlib.suppress(OSError, ValueError):
        faulthandler.enable()
    # One line for every write to InfluxDB would bury everything else
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # And several for every look at the database's version
    logging.getLogger("alembic").setLevel(logging.WARNING)
    try:
        if args.stop_outputs:
            return _leave(0 if asyncio.run(stop_outputs(load(args.config))) else 1)
        if args.settings_changed_since:
            print("yes" if changed_since(load(args.config).database, args.settings_changed_since) else "no")
            return 0
        if args.copy_database:
            if args.copy_to is None:
                parser.error("--copy-database needs --copy-to")
            return 0 if copy_database(args.copy_database, args.copy_to) else 1
        if args.upgrade_database:
            return _leave(0 if upgrade_database(load(args.config), args.copy_to) else 1)
        asyncio.run(run(load(args.config)))
    except (ConfigError, DaemonError) as error:
        logger.error("%s", error)
        return _leave(1)
    except (OSError, sqlite3.Error, SQLAlchemyError) as error:
        # A folder the daemon may not use, a database that can't be opened: said in a line, not a traceback
        logger.error("The daemon couldn't start: %s", error)
        return _leave(1)
    return _leave(0)


if __name__ == "__main__":
    sys.exit(main())
