"""Running a module's file and finding its class: what the daemon does with Mycodo's own modules, and a
module's own process with any other.

Nothing but Python's own library is used here: a module's process has none of Mycodo's libraries.
Whether a declaration is right is checked by the registry, in Mycodo.
"""

import hashlib
import importlib
import inspect
import linecache
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from mycodo.module.base import Action, Function, Input, Module, Output

BASES: dict[str, type[Module]] = {"input": Input, "output": Output, "function": Function, "action": Action}
# What Mycodo calls of a module, besides its commands
CALLED = (
    "setup", "teardown", "measure", "listen", "set", "get", "run", "changed", "validate", "upgrade_options", "find",
)  # fmt: skip
_MYCODO_8 = re.compile(r"^(INPUT|OUTPUT|FUNCTION|ACTION|WIDGET)_INFORMATION\s*=", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class Problem:
    """Something wrong with a module file: where, and what to change."""

    field: str
    message: str

    def __str__(self) -> str:
        return f"{self.field}: {self.message}"


class ModuleLoadError(Exception):
    """A module that can't be used, with everything that's wrong with it."""

    def __init__(self, where: str, problems: list[Problem]) -> None:
        super().__init__(f"{where}: " + "; ".join(str(problem) for problem in problems))
        self.where = where
        self.problems = problems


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


def run_text(text: str, path: Path) -> ModuleType:
    """Run a module file's text. What it declares isn't checked here.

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
    return namespace


def run_entry_point(value: str) -> ModuleType:
    """Import the module of an installed package.

    :param value: what the package registers: the Python module's name
    """
    try:
        return importlib.import_module(value)
    except (Exception, SystemExit) as error:
        problem = Problem("package", f"It fails when it's loaded: {type(error).__name__}: {error}")
        raise ModuleLoadError(value, [problem]) from None


def declaration_of(namespace: ModuleType, where: str) -> Any:
    """What a module that was run declares."""
    if not hasattr(namespace, "MODULE"):
        problem = Problem("MODULE", "The file has no MODULE = {...}, the module's declaration")
        raise ModuleLoadError(where, [problem])
    return namespace.MODULE


def find_class(namespace: ModuleType, declaration: Mapping[str, Any], where: str) -> type[Module]:
    """The class that goes with a declaration that was found right. Raises ModuleLoadError."""
    base = BASES[declaration["kind"]]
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
    return cls


def methods_of(cls: type[Module], declaration: Mapping[str, Any]) -> dict[str, bool]:
    """The methods a module has of its own, each with whether it's an async def."""
    base = BASES[declaration["kind"]]
    names = may_be_called(declaration)
    return {name: inspect.iscoroutinefunction(getattr(cls, name)) for name in names if _has(cls, base, name)}


def may_be_called(declaration: Mapping[str, Any]) -> list[str]:
    """What Mycodo calls of a module that declares this, where it has it."""
    names = [name for name in CALLED if hasattr(BASES[declaration["kind"]], name)]
    return names + [command["id"] for command in declaration.get("commands", [])]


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
    if any(option.get("finds") for option in declaration.get("options", ())) and not _has(cls, base, "find"):
        problems.append(Problem("class", f"{name} needs a find() method, for the option declared with 'finds'"))
    for command in declaration.get("commands", []):
        own = getattr(cls, command["id"], None)
        # Its own method: sleep and store are there for every module, and aren't commands
        if not callable(own) or own is getattr(base, command["id"], None):
            problems.append(
                Problem(f"commands.{command['id']}", f"{name} needs a method named {command['id']} for this command")
            )
    return problems
