"""The mycodo-admin command line.

Commands are added as the admin tool is built (plan milestone 1).
"""

from __future__ import annotations

import argparse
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
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
