"""Loading a module: checking what it declares, and pairing its declaration with its class."""

import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any

from pydantic import BaseModel

from mycodo.module.base import Module
from mycodo.module.loading import (
    ModuleLoadError,
    Problem,
    declaration_of,
    find_class,
    may_be_called,
    methods_of,
    read_file,
    run_text,
)
from mycodo.registry import options as option_tools
from mycodo.registry import pre_output
from mycodo.registry.check import check_declaration
from mycodo.registry.options import build_model, validate
from mycodo.units import Units

__all__ = [
    "LoadedModule",
    "ModuleLoadError",
    "digest",
    "from_namespace",
    "from_what_was_read",
    "load_file",
    "load_text",
    "read_file",
]


@dataclass(frozen=True)
class LoadedModule:
    """A module ready to use: its declaration, its class, and the models that check its options.

    A module that isn't Mycodo's own has no class here: its file was run in a process of its own (see
    ``mycodo.daemon.files``), and only what it declares is known.
    """

    kind: str
    id: str
    declaration: Mapping[str, Any]
    cls: type[Module] | None
    options_model: type[BaseModel]
    channel_options_model: type[BaseModel]
    # builtin, custom or package
    source: str
    # The file it came from, for a module that is one
    path: Path | None
    # The methods it has of its own, each with whether it's an async def
    methods: Mapping[str, bool]
    # Of the file's text as it was read
    digest: str = ""

    @property
    def name(self) -> str:
        return str(self.declaration["name"])

    @property
    def options(self) -> list[Mapping[str, Any]]:
        """The options as declared."""
        return list(self.declaration.get("options", []))

    @property
    def options_version(self) -> int:
        return int(self.declaration.get("options_version", 1))

    @property
    def isolated(self) -> bool:
        """Whether it runs in a process of its own: when it isn't Mycodo's own, or runs what a user typed in.
        It goes by who wrote the code, so also for a module that comes with Mycodo."""
        declared = [self.declaration.get("options", ()), self.declaration.get("channel_options", ())]
        declared += [command.get("fields", ()) for command in self.declaration.get("commands", ())]
        return self.source != "builtin" or any(option_tools.runs_code(options) for options in declared)

    def validate(self, values: Mapping[str, Any]) -> BaseModel:
        """The values as the module's options. Raises InvalidOptions."""
        return validate(self.options_model, values)


def load_file(path: Path, units: Units, source: str = "custom") -> LoadedModule:
    """Load one module file. Raises ModuleLoadError saying everything that has to change."""
    return load_text(read_file(path), path, units, source)


def load_text(text: str, path: Path, units: Units, source: str = "custom") -> LoadedModule:
    """Run a module file's text here, and check what it declares."""
    return replace(from_namespace(run_text(text, path), units, source, str(path), path), digest=digest(text))


def digest(text: str) -> str:
    """What tells one text of a file from another."""
    return hashlib.sha256(text.encode()).hexdigest()


def from_namespace(
    namespace: ModuleType, units: Units, source: str, where: str, path: Path | None = None
) -> LoadedModule:
    """A loaded Python module (a module file, or a module of an installed package) as a Mycodo module."""
    declaration = declaration_of(namespace, where)
    check(declaration, units, where)
    cls = find_class(namespace, declaration, where)
    cls.declaration = MappingProxyType(dict(declaration))
    return _module(cls.declaration, cls, methods_of(cls, declaration), source, path)


def from_what_was_read(
    declaration: Any, methods: Any, digest: str, units: Units, path: Path, source: str = "custom"
) -> LoadedModule:
    """A module whose file was run in a process of its own, from what that process said. It can say anything, so
    all of it is checked. Raises ModuleLoadError."""
    where = str(path)
    be_plain(declaration, where)
    be_plain(methods, where)
    check(declaration, units, where)
    known = may_be_called(declaration)
    if not isinstance(methods, dict) or not all(
        name in known and isinstance(is_async, bool) for name, is_async in methods.items()
    ):
        raise ModuleLoadError(where, [Problem("class", "Its process didn't say which methods its class has")])
    read = _module(MappingProxyType(dict(declaration)), None, dict(methods), source, path)
    return replace(read, digest=digest)


def be_plain(sent: Any, where: str) -> None:
    """Raises ModuleLoadError for what a process said about a file that isn't plain data. Whatever it is, it isn't
    kept or shown."""
    if odd := _not_plain(sent):
        raise ModuleLoadError(where, [Problem("MODULE", f"Its process sent what isn't plain data: {odd}")])


def _not_plain(sent: Any) -> str:
    """What in it isn't plain data, or nothing. Plain is what a file of JSON holds: text, whole and finite numbers,
    True and False, None, lists, and dicts whose keys are text."""
    waiting = [sent]
    while waiting:
        value = waiting.pop()
        if value is None or type(value) in (bool, int, str):
            continue
        if type(value) is float:
            if not math.isfinite(value):
                return "a number that isn't one"
        elif type(value) is list:
            waiting += value
        elif type(value) is dict:
            if not all(type(key) is str for key in value):
                return "a name that isn't text"
            waiting += value.values()
        else:
            return f"a value of the kind {type(value).__name__}"
    return ""


def check(declaration: Any, units: Units, where: str) -> None:
    """Raises ModuleLoadError with everything that's wrong with a declaration."""
    try:
        problems = check_declaration(declaration, units)
    except Exception as error:
        # A value the check didn't expect. Whatever it is, it's this file's problem and no other's.
        problems = [Problem("MODULE", f"The declaration can't be checked: {type(error).__name__}: {error}")]
    if problems:
        raise ModuleLoadError(where, problems)


def _module(
    declaration: Mapping[str, Any],
    cls: type[Module] | None,
    methods: Mapping[str, bool],
    source: str,
    path: Path | None,
) -> LoadedModule:
    declaration = MappingProxyType(dict(pre_output.with_it(declaration)))
    return LoadedModule(
        kind=declaration["kind"],
        id=declaration["id"],
        declaration=declaration,
        cls=cls,
        options_model=build_model(f"{declaration['id']}_options", declaration.get("options", [])),
        channel_options_model=build_model(
            f"{declaration['id']}_channel_options", declaration.get("channel_options", [])
        ),
        source=source,
        path=path,
        methods=methods,
    )
