"""The mycodo-admin command line.

Installing runs with the system's Python before Mycodo's own environment exists, so this file
and what install, uninstall, status and service use import only Python's own library.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from mycodo import __version__

if TYPE_CHECKING:
    from mycodo.admin.system import System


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
    check.add_argument("files", nargs="+", type=Path, metavar="file", help="a module's file, or several")
    check.add_argument(
        "--as-root",
        action="store_true",
        help="run the files' code also when this is root. Mycodo itself never runs a module as root",
    )

    install = commands.add_parser(
        "install",
        help="install Mycodo on this system, or install it again over the one that runs",
        description="Installs Mycodo from a checkout of its source: a release in /opt/mycodo, the mycodo "
        "user, the settings in /etc/mycodo, its place in InfluxDB, the mycodo-daemon and mycodo-web services, "
        "and the web interface's site in nginx. "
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
    install.add_argument("--no-start", action="store_true", help="don't start the daemon and the web server")
    install.add_argument(
        "--http-port", type=int, metavar="PORT", help="the web interface's port for http (default: 80, or 8080)"
    )
    install.add_argument(
        "--https-port", type=int, metavar="PORT", help="the web interface's port for https (default: 443, or 8443)"
    )
    install.add_argument(
        "--modules-first-id",
        type=int,
        metavar="ID",
        help="the first of the 6000 user IDs that users' own modules run as, each device's as its own, for "
        "a system that has the usual ones in use (default: 70000)",
    )
    install.add_argument(
        "--nginx-site",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="put the web interface into nginx as a site of its own (the default). With --no-nginx-site "
        "nginx is left alone, and what to put into a site of your own is printed",
    )
    default_site = install.add_mutually_exclusive_group()
    default_site.add_argument(
        "--disable-nginx-default",
        dest="nginx_default_off",
        action="store_const",
        const=True,
        default=None,
        help='turn off the site nginx was installed with (its "Welcome to nginx" page), which has port 80. '
        "Asked for when the install is run from a terminal, and left on otherwise",
    )
    default_site.add_argument(
        "--keep-nginx-default",
        dest="nginx_default_off",
        action="store_const",
        const=False,
        help="keep that site, and don't ask",
    )

    install.add_argument("--steps", action="store_true", help=argparse.SUPPRESS)

    update = commands.add_parser(
        "update",
        help="update Mycodo to the newest version, or go back to the one before",
        description="Asks GitHub for the newest version of Mycodo that passed its tests, says what's new in it, and "
        "installs it after asking. When it doesn't start, the version before runs again. The System page of the "
        "web interface does the same.",
    )
    update.add_argument(
        "--back",
        action="store_true",
        help="have the version from before the last update run again. If the settings were changed for the newer "
        "one, they're again as they were before that update",
    )
    update.add_argument("--yes", action="store_true", help="don't ask: for a script")
    update.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)

    recover = commands.add_parser(
        "recover",
        help="undo an install or an update that was cut off",
        description="Has the release from before run again, with the settings it had. The system does this by itself "
        "when it starts, and so does the next install.",
    )
    recover.add_argument("--at-boot", action="store_true", help=argparse.SUPPRESS)
    # Whoever asks has the lock, and writes down how the update ended. An older version asks this of a newer one.
    recover.add_argument("--for-another", action="store_true", help=argparse.SUPPRESS)

    uninstall = commands.add_parser("uninstall", help="remove Mycodo from this system")
    uninstall.add_argument("--purge", action="store_true", help="also remove the settings, the data and the logs")

    commands.add_parser("status", help="say how the installation is doing")
    service = commands.add_parser("service", help="start, stop or restart the daemon and the web server")
    service.add_argument("action", choices=["start", "stop", "restart"], help="what to do with both")

    user = commands.add_parser("user", help="look after the web interface's users from the command line")
    user_commands = user.add_subparsers(dest="user_command", metavar="command", required=True)
    user_commands.add_parser("list", help="show the users and their roles")
    reset = user_commands.add_parser(
        "reset-password",
        help="give a user a new password, for someone who can't log in",
        description="Asks for the new password twice. Where there's no terminal, it's read from the input: "
        "one line. Every login of the user ends.",
    )
    reset.add_argument("name", help="the user's name")

    hardware = commands.add_parser(
        "hardware",
        help="set up what the firmware gives the pins: PWM, and a pin's level at boot",
        description="Changes the Raspberry Pi firmware's config.txt after asking, with a copy of it kept. "
        "A change counts after the next restart of the system.",
    )
    hardware_commands = hardware.add_subparsers(dest="hardware_command", metavar="command", required=True)
    hardware_commands.add_parser("show", help="the board, and what config.txt sets up for its pins")
    pwm = hardware_commands.add_parser("pwm", help="set up PWM for a pin, or take it away")
    pwm.add_argument("pin", help="the pin, as Mycodo names it: GPIO18")
    pwm.add_argument("--remove", action="store_true", help="take PWM away from the pin")
    pwm.add_argument("--yes", action="store_true", help="don't ask: for a script")
    level = hardware_commands.add_parser(
        "pin",
        help="have the firmware make a pin an output at a level when the system starts",
        description="For a relay that would switch on before Mycodo runs: the firmware drives the pin to the "
        "level that's off, a few seconds after power comes.",
    )
    level.add_argument("pin", help="the pin, as Mycodo names it: GPIO17")
    level.add_argument("--boot", required=True, choices=["high", "low", "none"], help="its level at boot, or none")
    level.add_argument("--yes", action="store_true", help="don't ask: for a script")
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
        if not args.as_root and hasattr(os, "geteuid") and os.geteuid() == 0:
            # sudo is a habit from the other commands. Mycodo runs a user's module as a user that can do little.
            print(
                "mycodo-admin: checking a module file runs its code, and this would run it as root. Run it "
                "without sudo, or add --as-root if that's what you want.",
                file=sys.stderr,
            )
            return 2
        return check_modules(args.files)
    if args.command in ("install", "update", "recover", "uninstall", "status", "service", "user", "hardware"):
        return _system_command(args)
    parser.print_help()
    return 2


def _system_command(args: argparse.Namespace) -> int:
    # The first install runs with whatever Python the system has: an older one is told so in a line
    if sys.version_info < (3, 11):  # noqa: UP036
        print("mycodo-admin: Mycodo needs Python 3.11 or newer", file=sys.stderr)
        return 1
    import signal

    from mycodo.admin import install, status, switch, update
    from mycodo.admin.system import AdminError, System, say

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
                    http_port=args.http_port,
                    modules_first_id=args.modules_first_id,
                    https_port=args.https_port,
                    nginx_site=args.nginx_site,
                    nginx_default_off=args.nginx_default_off,
                    step=(lambda name: say(f"{update.STEP_MARK}{name}")) if args.steps else switch.no_step,
                ),
            )
        elif args.command == "update":
            if args.serve:
                return update.serve(system)
            return (update.back if args.back else update.update)(system, yes=args.yes)
        elif args.command == "recover":
            _recover(system, args.at_boot, args.for_another)
        elif args.command == "uninstall":
            install.uninstall(system, purge=args.purge)
        elif args.command == "status":
            return status.status(system)
        elif args.command == "hardware":
            from mycodo.admin import hardware

            if args.hardware_command == "show":
                hardware.show(system)
            elif args.hardware_command == "pwm":
                hardware.pwm(system, args.pin, remove=args.remove, yes=args.yes)
            else:
                hardware.pin(system, args.pin, args.boot, yes=args.yes)
        elif args.command == "user":
            # Mycodo's own environment: this one isn't run before there is one
            from mycodo.admin import users

            if args.user_command == "list":
                users.list_users(system)
            else:
                users.reset_password(system, args.name)
        else:
            status.service(system, args.action)
    except AdminError as error:
        _complain(f"mycodo-admin: {error}")
        return 1
    except KeyboardInterrupt:
        _complain("mycodo-admin: interrupted")
        return 130
    return 0


def _recover(system: System, at_boot: bool, for_another: bool = False) -> None:
    from mycodo.admin import install, switch, update
    from mycodo.admin.system import AdminError, say

    if not system.is_root():
        raise AdminError("This needs root: run it with sudo")
    if for_another:
        switch.recover(system, say)
        return
    with install.one_at_a_time(system):
        if switch.recover(system, say, at_boot=at_boot):
            update.cut_off(system, True, update.CUT_OFF if at_boot else "It was ended in the middle of it")
        else:
            say("No install or update was cut off")


def _complain(line: str) -> None:
    """The last line of a command that failed. With the terminal gone, there's nobody to tell."""
    with contextlib.suppress(OSError, ValueError):
        print(line, file=sys.stderr, flush=True)


if __name__ == "__main__":
    sys.exit(main())
