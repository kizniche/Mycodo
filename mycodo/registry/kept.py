"""What was read of users' module files, kept in a file of plain data.

The daemon writes it and reads it when it starts, so a file that hasn't changed isn't run again. The web
server reads it and nothing else of a user's module, so its pages work while the daemon is down, and no
code of a user's ever runs in it.
"""

import json
import logging
import os
import platform
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mycodo import __version__
from mycodo.module.loading import Problem
from mycodo.registry.loader import LoadedModule
from mycodo.registry.registry import Registry

logger = logging.getLogger(__name__)

# Raised when what's in the file changes its form
FORMAT = 1
# Seconds between two looks at whether the file has changed
LOOK_EVERY = 1.0


def read(file: Path, same_versions: bool = False) -> dict[str, dict[str, Any]]:
    """What's kept of each file, by where that is. Empty when there's nothing, or nothing that can be read.

    :param same_versions: only what the same versions of Mycodo and Python have read
    """
    try:
        kept = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning("What's known of users' modules couldn't be read: %s", error)
        return {}
    if not isinstance(kept, dict) or kept.get("format") != FORMAT or not isinstance(kept.get("files"), dict):
        return {}
    if same_versions and (kept.get("mycodo"), kept.get("python")) != (__version__, platform.python_version()):
        return {}
    return {where: found for where, found in kept["files"].items() if isinstance(found, dict)}


def write(file: Path, files: Mapping[str, Mapping[str, Any]]) -> None:
    """Keep this and nothing else. One that can't be written is a line in the log: the files are read anew then."""
    kept = {"format": FORMAT, "mycodo": __version__, "python": platform.python_version(), "files": files}
    beside = file.with_suffix(".new")
    try:
        file.parent.mkdir(exist_ok=True)
        beside.write_text(json.dumps(kept), encoding="utf-8")
        beside.replace(file)
    except Exception as error:
        # Whatever it is: nothing waits for this file, and nothing ends for want of it
        logger.warning(
            "What's known of users' modules couldn't be kept in %s: %s: %s", file, type(error).__name__, error
        )


class KeptRegistry(Registry):
    """Mycodo's own modules, and users' as the daemon has read them: looked at again when that file changes."""

    def __init__(self, own: Registry, file: Path) -> None:
        super().__init__(own.units)
        self._own, self._file = own, file
        self._lock = threading.Lock()
        self._seen: tuple[int, ...] | None = None
        self._look_at = 0.0
        self._take_up({})

    def _look(self) -> None:
        if time.monotonic() < self._look_at:
            return
        with self._lock:
            if time.monotonic() < self._look_at:
                return
            try:
                now = os.stat(self._file)
                seen: tuple[int, ...] = (now.st_mtime_ns, now.st_size, now.st_ino)
            except OSError:
                seen = ()
            if seen != self._seen:
                self._take_up(read(self._file) if seen else {})
                self._seen = seen
            self._look_at = time.monotonic() + LOOK_EVERY

    def _take_up(self, files: Mapping[str, Mapping[str, Any]]) -> None:
        # Beside what's there, and then in its place: a page that's being made isn't without its modules
        found = Registry(self.units)
        found._modules, found._problems = dict(self._own._modules), dict(self._own._problems)
        for where, one in files.items():
            found.add_read(where, one)
        self._modules, self._problems = found._modules, found._problems

    @property
    def problems(self) -> dict[str, list[Problem]]:
        self._look()
        return self._problems

    def find(self, kind: str, module_id: str) -> LoadedModule | None:
        self._look()
        return super().find(kind, module_id)

    def all(self, kind: str | None = None) -> list[LoadedModule]:
        self._look()
        return super().all(kind)
