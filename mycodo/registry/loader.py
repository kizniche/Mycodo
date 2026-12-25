"""Loading a module file: running it once, checking it, and pairing its declaration with its class."""

import hashlib
import importlib
import inspect
import linecache
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any

from pydantic import BaseModel

from mycodo.module.base import Action, Function, Input, Module, Output
from mycodo.registry import options as option_tools
from mycodo.registry.check import check_declaration
from mycodo.registry.options import Problem, build_model, validate
from mycodo.units import Units

BASES: dict[str, type[Module]] = {"input": Input, "output": Output, "function": Function, "action": Action}
# What Mycodo calls of a module, besides its commands
CALLED = ("setup", "teardown", "measure", "listen", "set", "get", "run", "changed", "validate", "upgrade_options")
_MYCODO_8 = re.compile(r"^(INPUT|OUTPUT|FUNCTION|ACTION|WIDGET)_INFORMATION\s*=", re.MULTILINE)


class ModuleLoadError(Exception):
    """A module that can't be used, with everything that's wrong with it."""

    def __init__(self, where: str, problems: list[Problem]) -> None:
        super().__init__(f"{where}: " + "; ".join(str(problem) for problem in problems))
        self.where = where
        self.problems = problems


@dataclass(frozen=True)
class LoadedModule:
    """A module ready to use: its declaration, its class, and the models that check its options."""

    kind: str
    id: str
    declaration: Mapping[str, Any]
    cls: type[Module]
    options_model: type[BaseModel]
    channel_options_model: type[BaseModel]
    # builtin, custom or package
    source: str
    # The file it came from, for a module that is one
    path: Path | None
    # The methods it has of its own, each with whether it's an async def
    methods: Mapping[str, bool]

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
        declared = (self.declaration.get("options", ()), self.declaration.get("channel_options", ()))
        return self.source != "builtin" or any(option_tools.runs_code(options) for options in declared)

    def validate(self, values: Mapping[str, Any]) -> BaseModel:
        """The values as the module's options. Raises InvalidOptions."""
        return validate(self.options_model, values)


def load_file(path: Path, units: Units, source: str = "custom") -> LoadedModule:
    """Load one module file. Raises ModuleLoadError saying everything that has to change."""
    return load_text(read_file(path), path, units, source)


def read_file(path: Path) -> str:
    """The text of a module file. Nothing of it is run."""
    where = str(path)
    if path.suffix != ".py":
        raise ModuleLoadError(where, [Problem("file", "A module is a Python file: its name ends in .py")])
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ModuleLoadError(where, [Problem("file", f"The file can't be read: {error}")]) from None
    found = _MYCODO_8.search(text)
    if found:
        raise ModuleLoadError(
            where,
            [
                Problem(
                    "file",
                    f"This is a Mycodo 8 module ({found.group(1)}_INFORMATION). Mycodo 9 modules are written "
                    "differently: the porting guide in the manual shows what changes",
                )
            ],
        )
    return text


def load_text(text: str, path: Path, units: Units, source: str = "custom") -> LoadedModule:
    """Run a module file's text, and check what it declares.

    :param path: the file it's from, which is named where something is wrong. It isn't read.
    """
    where = str(path)
    # A name of its own, so two files called the same don't replace each other
    name = f"mycodo_module_{path.stem}_{hashlib.sha256(where.encode()).hexdigest()[:12]}"
    namespace = ModuleType(name)
    namespace.__file__ = where
    sys.modules[name] = namespace
    # So that an error shows the line it happened in, also where the file can't be read
    linecache.cache[where] = (len(text), None, text.splitlines(keepends=True), where)
    try:
        exec(compile(text, where, "exec", dont_inherit=True), namespace.__dict__)
    except ImportError as error:
        sys.modules.pop(name, None)
        message = (
            f"The file imports {error.name or 'something'} at the top, which isn't installed. Import a module's "
            "libraries inside setup(), and list them in dependencies, so Mycodo can install them first"
        )
        raise ModuleLoadError(where, [Problem("file", message)]) from None
    except SyntaxError as error:
        sys.modules.pop(name, None)
        raise ModuleLoadError(where, [Problem("file", f"Line {error.lineno}: {error.msg}")]) from None
    except (Exception, SystemExit) as error:
        # SystemExit too: a file that calls sys.exit() must not end Mycodo
        sys.modules.pop(name, None)
        problem = Problem("file", f"The file fails when it's loaded: {type(error).__name__}: {error}")
        raise ModuleLoadError(where, [problem]) from None
    return from_namespace(namespace, units, source, where, path)


def load_entry_point(value: str, units: Units) -> LoadedModule:
    """Load the module of an installed package.

    :param value: what the package registers: the Python module's name
    """
    try:
        namespace = importlib.import_module(value)
    except (Exception, SystemExit) as error:
        problem = Problem("package", f"It fails when it's loaded: {type(error).__name__}: {error}")
        raise ModuleLoadError(value, [problem]) from None
    return from_namespace(namespace, units, "package", value)


def from_namespace(
    namespace: ModuleType, units: Units, source: str, where: str, path: Path | None = None
) -> LoadedModule:
    """A loaded Python module (a module file, or a module of an installed package) as a Mycodo module."""
    if not hasattr(namespace, "MODULE"):
        problem = Problem("MODULE", "The file has no MODULE = {...}, the module's declaration")
        raise ModuleLoadError(where, [problem])
    declaration = namespace.MODULE
    try:
        problems = check_declaration(declaration, units)
    except Exception as error:
        # A value the check didn't expect. Whatever it is, it's this file's problem and no other's.
        problems = [Problem("MODULE", f"The declaration can't be checked: {type(error).__name__}: {error}")]
    if problems:
        raise ModuleLoadError(where, problems)
    kind = declaration["kind"]
    base = BASES[kind]
    classes = [
        value
        for value in vars(namespace).values()
        if inspect.isclass(value) and issubclass(value, base) and value.__module__ == namespace.__name__
    ]
    # A class the file's other classes build on isn't the module: the one that builds on it is
    classes = [cls for cls in classes if not any(other is not cls and issubclass(other, cls) for other in classes)]
    if len(classes) != 1:
        found = "none" if not classes else ", ".join(cls.__name__ for cls in classes)
        problem = Problem("class", f"The file needs one class that subclasses {base.__name__}. Found: {found}")
        raise ModuleLoadError(where, [problem])
    cls = classes[0]
    problems = _check_class(cls, base, declaration)
    if problems:
        raise ModuleLoadError(where, problems)
    cls.declaration = MappingProxyType(dict(declaration))
    return LoadedModule(
        kind=kind,
        id=declaration["id"],
        declaration=cls.declaration,
        cls=cls,
        options_model=build_model(f"{declaration['id']}_options", declaration.get("options", [])),
        channel_options_model=build_model(
            f"{declaration['id']}_channel_options", declaration.get("channel_options", [])
        ),
        source=source,
        path=path,
        methods=_methods(cls, base, declaration),
    )


def _methods(cls: type[Module], base: type[Module], declaration: Mapping[str, Any]) -> dict[str, bool]:
    names = [name for name in CALLED if hasattr(base, name)]
    names += [command["id"] for command in declaration.get("commands", [])]
    return {name: inspect.iscoroutinefunction(getattr(cls, name)) for name in names if _has(cls, base, name)}


def _has(cls: type[Module], base: type[Module], method: str) -> bool:
    """Whether the class has its own version of a method of the base class."""
    # The function behind it: a classmethod is another object each time it's looked up
    own, inherited = getattr(cls, method, None), getattr(base, method, None)
    return getattr(own, "__func__", own) is not getattr(inherited, "__func__", inherited)


def _check_class(cls: type[Module], base: type[Module], declaration: Mapping[str, Any]) -> list[Problem]:
    problems = []
    name = cls.__name__
    if base is Input:
        method = "listen" if declaration.get("listens") else "measure"
        if not _has(cls, base, method):
            reason = "an Input declared with listens" if method == "listen" else "an Input"
            problems.append(Problem("class", f"{name} needs a {method}() method: it's {reason}"))
    elif base is Output:
        if not _has(cls, base, "set"):
            problems.append(Problem("class", f"{name} needs a set() method, which switches a channel"))
    elif base is Function:
        if not _has(cls, base, "run"):
            problems.append(Problem("class", f"{name} needs a run() method, which does what the Function is for"))
        if _has(cls, base, "changed") and not declaration.get("on_change"):
            problems.append(Problem("class", f"{name} has changed(), which needs 'on_change': True in MODULE"))
        methods = ["setup", "teardown", "run", "changed"]
        methods += [command["id"] for command in declaration.get("commands", [])]
        for method in methods:
            if inspect.iscoroutinefunction(getattr(cls, method, None)):
                problems.append(
                    Problem("class", f"{name}.{method}() is an async def: a Function's methods are plain def")
                )
    elif not _has(cls, base, "run"):
        problems.append(Problem("class", f"{name} needs a run() method, which does what the Action is for"))
    for command in declaration.get("commands", []):
        own = getattr(cls, command["id"], None)
        # Its own method: sleep and store are there for every module, and aren't commands
        if not callable(own) or own is getattr(base, command["id"], None):
            problems.append(
                Problem(f"commands.{command['id']}", f"{name} needs a method named {command['id']} for this command")
            )
    return problems
