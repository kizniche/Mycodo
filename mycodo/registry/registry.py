"""Every module Mycodo can use, loaded once when a process starts.

Pages and the API read the declarations kept here. They never run a module file again, and a
module that can't be loaded is listed with what's wrong with it, without stopping the others.
"""

import importlib
import importlib.metadata
from pathlib import Path

import mycodo.builtin
from mycodo.registry.loader import LoadedModule, ModuleLoadError, from_namespace, load_file
from mycodo.registry.options import Problem
from mycodo.units import Units

ENTRY_POINT_GROUP = "mycodo.modules"


class UnknownModule(LookupError):
    """No module of this kind and id is loaded (a custom module that was removed, for example)."""


class Registry:
    def __init__(self, units: Units | None = None) -> None:
        self.units = units or Units()
        self._modules: dict[tuple[str, str], LoadedModule] = {}
        # What's wrong with each file or package that couldn't be loaded, by where it is
        self.problems: dict[str, list[Problem]] = {}

    @classmethod
    def with_builtin(cls, units: Units | None = None, custom: Path | None = None, packages: bool = True) -> "Registry":
        """The modules that come with Mycodo, then installed packages' modules, then the user's own files."""
        registry = cls(units)
        registry.add_directory(Path(mycodo.builtin.__file__).parent, "builtin")
        if packages:
            registry.add_entry_points()
        if custom is not None and custom.is_dir():
            registry.add_directory(custom, "custom")
        return registry

    def add_directory(self, directory: Path, source: str) -> None:
        """Load every module file in a folder and the folders in it. Files whose names start with _ are skipped."""
        for path in sorted(directory.rglob("*.py")):
            if not path.name.startswith("_"):
                self.add_file(path, source)

    def add_file(self, path: Path, source: str = "custom") -> LoadedModule | None:
        try:
            return self._add(load_file(path, self.units, source), str(path))
        except ModuleLoadError as error:
            self.problems[error.where] = error.problems
        except Exception as error:
            # Never expected, and never a reason for the other modules not to load
            self.problems[str(path)] = [Problem("file", f"It can't be loaded: {type(error).__name__}: {error}")]
        return None

    def add_entry_points(self) -> None:
        """Modules of installed Python packages, each registered as an entry point in the mycodo.modules group."""
        for entry_point in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
            where = f"{entry_point.name} = {entry_point.value}"
            try:
                namespace = importlib.import_module(entry_point.module)
                self._add(from_namespace(namespace, self.units, "package", where), where)
            except ModuleLoadError as error:
                self.problems[error.where] = error.problems
            except (Exception, SystemExit) as error:
                message = f"It fails when it's loaded: {type(error).__name__}: {error}"
                self.problems[where] = [Problem("package", message)]

    def _add(self, module: LoadedModule, where: str) -> LoadedModule:
        existing = self._modules.get((module.kind, module.id))
        if existing is not None:
            origin = existing.path or existing.source
            problem = Problem("id", f"Another {module.kind} module already has the id {module.id}: {origin}")
            raise ModuleLoadError(where, [problem])
        self._modules[module.kind, module.id] = module
        return module

    def get(self, kind: str, module_id: str) -> LoadedModule:
        try:
            return self._modules[kind, module_id]
        except KeyError:
            raise UnknownModule(f"There is no {kind} module with the id {module_id}") from None

    def find(self, kind: str, module_id: str) -> LoadedModule | None:
        return self._modules.get((kind, module_id))

    def all(self, kind: str | None = None) -> list[LoadedModule]:
        """The loaded modules, by name."""
        modules = [module for module in self._modules.values() if kind is None or module.kind == kind]
        return sorted(modules, key=lambda module: (module.name.casefold(), module.id))
