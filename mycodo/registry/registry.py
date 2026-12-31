"""Every module Mycodo can use.

Pages and the API read the declarations kept here. They never run a module file again, and a
module that can't be loaded is listed with what's wrong with it, without stopping the others.

Mycodo's own modules are loaded when a process starts. The files of users are run in a process of
their own, which the daemon starts for it (``mycodo.daemon.files``). What was read of them is kept
in a file of plain data (``mycodo.registry.kept``), and the web server only ever reads that.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import mycodo.builtin
from mycodo.module.loading import Problem
from mycodo.registry.loader import LoadedModule, ModuleLoadError, from_what_was_read, load_file
from mycodo.text import sound
from mycodo.units import Units


class UnknownModule(LookupError):
    """No module of this kind and id is loaded (a custom module that was removed, for example)."""


class Registry:
    def __init__(self, units: Units | None = None) -> None:
        self.units = units or Units()
        self._modules: dict[tuple[str, str], LoadedModule] = {}
        # What's wrong with each file or package that couldn't be loaded, by where it is
        self._problems: dict[str, list[Problem]] = {}

    @classmethod
    def with_builtin(cls, units: Units | None = None) -> "Registry":
        """The modules that come with Mycodo."""
        registry = cls(units)
        folder = Path(mycodo.builtin.__file__).parent
        for path in module_files(folder):
            # Blueprints are there too: those are read, and aren't modules
            if path.relative_to(folder).parts[0] != "blueprints":
                registry.add_file(path, "builtin")
        return registry

    @property
    def problems(self) -> dict[str, list[Problem]]:
        """What's wrong with each file or package that couldn't be loaded, by where it is."""
        return self._problems

    def add_directory(self, directory: Path, source: str) -> None:
        """Load every module file in a folder and the folders in it, here. For Mycodo's own."""
        for path in module_files(directory):
            self.add_file(path, source)

    def add_file(self, path: Path, source: str = "custom") -> LoadedModule | None:
        """Load a module file here: its code is run in this process. Not for a user's, while Mycodo runs."""
        try:
            return self._add(load_file(path, self.units, source), str(path))
        except ModuleLoadError as error:
            self._problems[error.where] = error.problems
        except Exception as error:
            # Never expected, and never a reason for the other modules not to load
            self._problems[str(path)] = [Problem("file", f"It can't be loaded: {type(error).__name__}: {error}")]
        return None

    def add_read(self, where: str, read: Mapping[str, Any]) -> LoadedModule | None:
        """Add a module by what was read of its file, as ``mycodo.registry.kept`` keeps it. None when it can't be
        used: then ``problems`` says why."""
        try:
            if "problems" in read:
                found = [Problem(sound(str(field)), sound(str(message))) for field, message in read["problems"]]
                raise ModuleLoadError(where, found or [Problem("file", "It can't be used")])
            module = from_what_was_read(
                read.get("declaration"), read.get("methods"), str(read.get("digest", "")), self.units, Path(where)
            )
            return self._add(module, where)
        except ModuleLoadError as error:
            self._problems[where] = error.problems
        except Exception as error:
            self._problems[where] = [Problem("file", f"It can't be loaded: {type(error).__name__}: {error}")]
        return None

    def _add(self, module: LoadedModule, where: str) -> LoadedModule:
        existing = self._modules.get((module.kind, module.id))
        if existing is not None:
            origin = existing.path or existing.source
            problem = Problem("id", f"Another {module.kind} module already has the id {module.id}: {origin}")
            raise ModuleLoadError(where, [problem])
        self._modules[module.kind, module.id] = module
        return module

    def get(self, kind: str, module_id: str) -> LoadedModule:
        module = self.find(kind, module_id)
        if module is None:
            raise UnknownModule(f"There is no {kind} module with the id {module_id}")
        return module

    def find(self, kind: str, module_id: str) -> LoadedModule | None:
        return self._modules.get((kind, module_id))

    def all(self, kind: str | None = None) -> list[LoadedModule]:
        """The loaded modules, by name."""
        modules = [module for module in list(self._modules.values()) if kind is None or module.kind == kind]
        return sorted(modules, key=lambda module: (module.name.casefold(), module.id))


def module_files(folder: Path) -> list[Path]:
    """Every module file in a folder and the folders in it, in order. Not those whose names start with _."""
    return sorted(path for path in folder.rglob("*.py") if not path.name.startswith("_"))
