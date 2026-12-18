"""The mycodo-admin command line.

Commands are added as the admin tool is built (plan milestone 1). For now it reports the
version, so packaging and the console entry point can be tested.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from mycodo import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mycodo-admin",
        description="Install, upgrade and look after a Mycodo installation.",
    )
    parser.add_argument("--version", action="version", version=f"Mycodo {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.add_parser("version", help="show the Mycodo version")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
