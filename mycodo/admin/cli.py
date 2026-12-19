"""The mycodo-admin command line.

Installing runs with the system's Python before Mycodo's own environment exists, so this file
and what install, uninstall, status and service use import only Python's own library.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from collections.abc import Sequence
from pathlib import Path

from mycodo import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mycodo-admin",
        description="Install, upgrade and look after a Mycodo installation.",
    )
    parser.add_argument("--version", action="version", version=f"Mycodo {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.add_parser("version", help="show the Mycodo version")
    module = commands.add_parser("module", help="work with module files")
    module_commands = module.add_subparsers(dest="module_command", metavar="command", required=True)
    check = module_commands.add_parser(
        "check",
        help="check that module files can be used, and say what to change in the ones that can't",
        description="Checks module files as Mycodo does when it loads them. This runs each file's code, "
        "so only check files you would also install.",
    )
    check.add_argument("files", nargs="+", type=Path, metavar="file")

    install = commands.add_parser(
        "install",
        help="install Mycodo on this system, or install it again over the one that runs",
        description="Installs Mycodo from a checkout of its source: a release in /opt/mycodo, the mycodo "
        "user, the settings in /etc/mycodo, its place in InfluxDB, and the mycodo-daemon service. "
        "Run again, it builds a new release beside the running one and switches to it.",
    )
    install.add_argument(
        "--from-source", type=Path, required=True, metavar="FOLDER", help="the checkout of Mycodo's source to install"
    )
    install.add_argument("--uv", metavar="FILE", help="the uv program to build with, when it isn't found by itself")
    install.add_argument("--influxdb-url", metavar="URL", help="where InfluxDB is (default: http://127.0.0.1:8086)")
    way_in = install.add_mutually_exclusive_group()
    way_in.add_argument(
        "--influxdb-token-file",
        type=Path,
        metavar="FILE",
        help="for an InfluxDB that's set up already: a file with a token that may create buckets and tokens",
    )
    way_in.add_argument(
        "--influxdb-recover",
        action="store_true",
        help="for an InfluxDB on this system that's set up already: make that token with InfluxDB's recovery "
        "command, which stops InfluxDB for a moment",
    )
    way_in.add_argument("--no-influxdb", action="store_true", help="leave InfluxDB for later")
    install.add_argument(
        "--new-database", action="store_true", help="start with empty settings: the settings database is moved aside"
    )
    install.add_argument("--no-start", action="store_true", help="don't start the daemon")

    uninstall = commands.add_parser("uninstall", help="remove Mycodo from this system")
    uninstall.add_argument("--purge", action="store_true", help="also remove the settings, the data and the logs")

    commands.add_parser("status", help="say how the installation is doing")
    service = commands.add_parser("service", help="start, stop or restart the daemon")
    service.add_argument("action", choices=["start", "stop", "restart"])
    return parser


def check_modules(files: Sequence[Path]) -> int:
    """Load each module file as Mycodo would. Returns 1 when any of them can't be used."""
    # Imported here, so the other commands don't wait for it
    from mycodo.registry import ModuleLoadError, load_file
    from mycodo.units import Units

    units = Units()
    failed = False
    for file in files:
        try:
            module = load_file(file, units)
        except ModuleLoadError as error:
            failed = True
            print(f"{file}: can't be used")
            for problem in error.problems:
                print(f"  {problem.field}: {problem.message}")
        else:
            print(f"{file}: OK ({module.kind} {module.id}: {module.name})")
    return 1 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "module":
        return check_modules(args.files)
    if args.command in ("install", "uninstall", "status", "service"):
        return _system_command(args)
    parser.print_help()
    return 2


def _system_command(args: argparse.Namespace) -> int:
    # The first install runs with whatever Python the system has: an older one is told so in a line
    if sys.version_info < (3, 11):  # noqa: UP036
        print("mycodo-admin: Mycodo needs Python 3.11 or newer", file=sys.stderr)
        return 1
    import signal

    from mycodo.admin import install, status
    from mycodo.admin.system import AdminError, System

    def interrupted(number: int, frame: object) -> None:
        raise KeyboardInterrupt

    # A dropped SSH session or a kill is handled like Ctrl-C: what was stopped for a step is started again
    for name in ("SIGHUP", "SIGTERM"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), interrupted)
    system = System()
    try:
        if args.command == "install":
            install.install(
                system,
                install.Options(
                    source=args.from_source.resolve(),
                    uv=args.uv,
                    influxdb_recover=args.influxdb_recover,
                    influxdb_token_file=args.influxdb_token_file,
                    influxdb_url=args.influxdb_url,
                    no_influxdb=args.no_influxdb,
                    new_database=args.new_database,
                    no_start=args.no_start,
                ),
            )
        elif args.command == "uninstall":
            install.uninstall(system, purge=args.purge)
        elif args.command == "status":
            return status.status(system)
        else:
            status.service(system, args.action)
    except AdminError as error:
        _complain(f"mycodo-admin: {error}")
        return 1
    except KeyboardInterrupt:
        _complain("mycodo-admin: interrupted")
        return 130
    return 0


def _complain(line: str) -> None:
    """The last line of a command that failed. With the terminal gone, there's nobody to tell."""
    with contextlib.suppress(OSError, ValueError):
        print(line, file=sys.stderr, flush=True)


if __name__ == "__main__":
    sys.exit(main())
