"""Blueprints: files that say how something whole is set up, with its devices and dashboards.

A file is read as data and never run: only the value of ``BLUEPRINT = {...}`` is taken, and it has to be made of
texts, numbers, lists and dicts. That's what makes one from a stranger something that can be opened. What it adds
still goes through the same checks as what a user types in (see ``mycodo.services.setups``).
"""

import ast
import contextlib
import os
import re
import tempfile
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

import mycodo.builtin
from mycodo import __version__
from mycodo.db import DeviceKind
from mycodo.module.loading import ModuleLoadError, Problem
from mycodo.registry import options as option_tools
from mycodo.registry.check import MODULE_ID, PERIOD_MAX, _texts, _too_large, _too_much, check_defaults
from mycodo.registry.options import REFERENCES, build_model, check_options
from mycodo.text import all_sound
from mycodo.widgets import COLUMNS, ROWS_MOST, WIDGETS

# Characters of a file. A Blueprint of many dashboards has a tenth of it
FILE_MOST = 500_000
# Files of one's own that are read
FILES_MOST = 500
# What a question can be: an option that's answered the same on every computer. A pin or an address is asked for
# where the device that has it is set up
QUESTIONS = frozenset({
    "text", "multiline_text", "integer", "number", "boolean", "select", "multi_select", "duration", "time_of_day",
    "date", "measurement", "measurement_value", "channel", "color",
})  # fmt: skip
# And those of them that ask for a piece of equipment, which can be a new device: by its kind
EQUIPMENT = {"measurement": DeviceKind.INPUT, "channel": DeviceKind.OUTPUT}
KINDS = tuple(DeviceKind)
# And what's no device: a method, by its type, and what its points or steps are called in the file
METHOD = "method"
# What a question for an output can have beside what an option has: what to see to before it's tried
BEFORE_TRYING = "before_trying"
ROWS_OF = {"program": "steps", "schedule": "points"}
# The answers that can be added up
NUMBERS = {"integer", "number", "duration", "measurement_value"}
WIDTH_MOST, HEIGHT_MOST = COLUMNS, 200
_FILE = {"id", "name", "version", "author", "link", "requires_mycodo", "description", "guide", "needs", "questions"}
_PART = {"id", "name", "description", "questions", "add", "dashboard", "chosen"}
_ITEM = {
    "as", *KINDS, "name", "about", "period", "options", "channels", "measurements", "optional", "try", "if", "in",
    "list",
}  # fmt: skip
_METHOD = {"as", METHOD, "name", "about", "options", "optional", "if", *ROWS_OF.values()}
# What can be set of a channel and of a measurement of a device
CHANNEL_FIELDS, MEASUREMENT_FIELDS = {"name", "options", "settings"}, {"name", "enabled"}
_WIDGET = {"kind", "name", "options", "if", "phone"}
# On a phone, where the widgets are one below the other: the place among them, how high in pixels, and left out or not
_PHONE = {"position": (1, 200), "height": (50, 2000)}
_CHANNEL = re.compile(r"[0-9]{1,4}")
_LINK = re.compile(r"https?://[^\s/]+(/\S*)?")
# What's somebody's own: it's a question or a setting, and never in the file
# Of the kinds 192.168.0.5, 2001:db8::5, 50:c7:bf:00:00:01 and name@example.com
ADDRESS = re.compile(
    r"\b\d{1,3}(\.\d{1,3}){3}\b"
    r"|(?<![\w:])(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}(?![\w:])"
    r"|(?<![\w:])(?:[23][0-9a-f]{3}|f[cdef][0-9a-f]{2})(?::[0-9a-f]{1,4}){0,6}::"
    r"|(?<![\w:-])[0-9a-f]{2}(?P<between>[:-])(?:[0-9a-f]{2}(?P=between)){4}[0-9a-f]{2}(?![\w:-])"
    r"|[^@\s]{1,200}@[^@\s]{1,200}\.[a-z]{2,}",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Item:
    """A device that a Blueprint adds."""

    name: str
    kind: str
    module: str
    # What it's called, and what it's there for
    title: str
    about: str
    # Seconds, or {"answer": id}. None: as its module has it
    period: Any
    options: Mapping[str, Any]
    # Whether the user can leave it out, and whether it can be tried before it's added
    optional: bool
    tried: bool
    # A condition, or a list of them that all have to be met
    only_if: Any
    # For an Action: the item it's an Action of, and the list there
    parent: str
    action_list: str
    # What's set of its channels and of its measurements, by the channel's number
    channels: Mapping[int, Mapping[str, Any]]
    measurements: Mapping[int, Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class MethodItem:
    """A method that a Blueprint adds."""

    name: str
    # program or schedule
    type: str
    title: str
    about: str
    # Its settings, and its steps or points
    options: Mapping[str, Any]
    rows: tuple[Mapping[str, Any], ...]
    optional: bool
    only_if: Any


@dataclass(frozen=True, slots=True)
class BlueprintWidget:
    kind: str
    name: str
    # Its share of the row
    width: int
    options: Mapping[str, Any]
    only_if: Any
    # Where it is, in a dashboard that isn't made of rows: column, row, width, height
    place: tuple[int, int, int, int] | None = None
    # What's its own on a phone: position (from 1), height and hidden
    phone: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Row:
    """Widgets side by side. Those that are left out give their room to the others."""

    height: int
    widgets: tuple[BlueprintWidget, ...]


@dataclass(frozen=True, slots=True)
class Part:
    """What can be added by itself, with a dashboard of its own. A Blueprint that has none is one part."""

    id: str
    name: str
    description: str
    # Whether it's ticked until the user says otherwise
    chosen: bool
    questions: tuple[Mapping[str, Any], ...]
    items: tuple[Item, ...]
    dashboard: str
    rows: tuple[Row, ...]
    # In place of rows: widgets that each have a place
    placed: tuple[BlueprintWidget, ...] = ()
    methods: tuple[MethodItem, ...] = ()

    @property
    def widgets(self) -> list[BlueprintWidget]:
        return [*(one for row in self.rows for one in row.widgets), *self.placed]


@dataclass(frozen=True, slots=True)
class Blueprint:
    id: str
    name: str
    version: str
    author: str
    link: str
    description: str
    guide: tuple[str, ...]
    # What it takes, in words
    needs: str
    # For all parts: asked once, and added where a part uses them
    questions: tuple[Mapping[str, Any], ...]
    items: tuple[Item, ...]
    parts: tuple[Part, ...]
    # builtin or custom
    source: str = "builtin"
    path: Path | None = None
    declaration: Mapping[str, Any] = field(default_factory=dict, repr=False)
    methods: tuple[MethodItem, ...] = ()

    @property
    def has_parts(self) -> bool:
        """Whether the user chooses between parts."""
        return bool(self.parts[0].id)

    def part(self, part_id: str) -> Part | None:
        return next((one for one in self.parts if one.id == part_id), None)

    def questions_of(self, parts: Sequence[str]) -> list[Mapping[str, Any]]:
        """The questions for these parts, those for all of them first."""
        return [*self.questions, *(one for part in self.parts if part.id in parts for one in part.questions)]

    def items_of(self, parts: Sequence[str]) -> list[tuple[str, Item]]:
        """What these parts add, each with the part it's of: "" for what's there for all."""
        own = [(part.id, one) for part in self.parts if part.id in parts for one in part.items]
        return [*(("", one) for one in self.items), *own]

    def methods_of(self, parts: Sequence[str]) -> list[tuple[str, MethodItem]]:
        """The methods these parts add, each with the part it's of: "" for what's there for all."""
        own = [(part.id, one) for part in self.parts if part.id in parts for one in part.methods]
        return [*(("", one) for one in self.methods), *own]

    @property
    def modules(self) -> list[tuple[str, str]]:
        """The modules it names, each with its kind."""
        found = [(one.kind, one.module) for _, one in self.items_of([part.id for part in self.parts])]
        return list(dict.fromkeys(found))


class CantSave(Exception):
    """A Blueprint can't be saved or deleted, with why."""


class IsThere(CantSave):
    """There's one of one's own with the same id, which would be replaced."""

    def __init__(self, blueprint: Blueprint) -> None:
        super().__init__(f"There's a Blueprint with the id {blueprint.id} already: {blueprint.name}")
        self.blueprint = blueprint


class Blueprints:
    """The Blueprints there are, and what's wrong with the files that aren't one.

    :param own: the folder with the user's own. It's looked at each time something is asked, and what changed in it
        is read again: a file can be put there by hand too.
    """

    def __init__(self, own: Path | None = None) -> None:
        self._found: dict[str, Blueprint] = {}
        self._problems: dict[str, list[Problem]] = {}
        self._own, self._lock = own, threading.RLock()
        # What the folder was when it was read
        self._was: tuple[tuple[str, int, int], ...] = ()

    @classmethod
    def with_builtin(cls, own: Path | None = None) -> "Blueprints":
        found = cls(own)
        found.add_directory(Path(mycodo.builtin.__file__).parent / "blueprints", "builtin")
        return found

    @property
    def problems(self) -> dict[str, list[Problem]]:
        """What's wrong with the files that aren't a Blueprint, by the file."""
        with self._lock:
            self._look()
            return dict(self._problems)

    def _files(self) -> list[Path]:
        if self._own is None:
            return []
        try:
            listed = sorted(one for one in self._own.glob("*.py") if not one.name.startswith(("_", ".")))
        except OSError:
            return []
        return listed[:FILES_MOST]

    def _look(self) -> None:
        """Read the user's own again when a file was added, changed or taken away."""
        with self._lock:
            now, files = [], []
            for path in self._files():
                with contextlib.suppress(OSError):
                    about = path.stat()
                    now.append((path.name, about.st_mtime_ns, about.st_size))
                    files.append(path)
            if tuple(now) == self._was:
                return
            read_before = {str(self._own / name) for name, _, _ in self._was} if self._own is not None else set()
            self._found = {id: one for id, one in self._found.items() if str(one.path) not in read_before}
            self._problems = {where: found for where, found in self._problems.items() if where not in read_before}
            for path in files:
                self.add_file(path)
            self._was = tuple(now)

    def save(self, text: str, replace: bool = False) -> Blueprint:
        """Keep a Blueprint of one's own, from the text of its file.

        :param replace: also when there's one with its id, unless that came with Mycodo
        :raises ModuleLoadError: with everything that's wrong with it
        """
        made = read(text, "the file")
        if self._own is None:
            raise CantSave("This Mycodo has no folder for Blueprints")
        with self._lock:
            before = self.find(made.id)
            if before is not None and before.source == "builtin":
                raise CantSave(
                    f"{made.id} is the id of a Blueprint that comes with Mycodo, {before.name}. Give yours another id"
                )
            if before is not None and not replace:
                raise IsThere(before)
            if before is None and len(self._files()) >= FILES_MOST:
                raise CantSave(f"There can be {FILES_MOST} Blueprints of your own at most")
            path = before.path if before is not None else None
            number = 1
            while path is None or (before is None and path.exists()):
                # Not over a file that's there and can't be read
                path = self._own / (f"{made.id}.py" if number == 1 else f"{made.id}-{number}.py")
                number += 1
            try:
                self._own.mkdir(parents=True, exist_ok=True)
                _write(path, text)
            except OSError as error:
                raise CantSave(f"It can't be saved: {error}") from None
            # Its size and time can be those of the one before
            self._was = tuple((name, 0, 0) for name, _, _ in self._was)
            self._look()
            return self._found[made.id]

    def text_of(self, blueprint: Blueprint) -> str:
        """The text of its file, as it is now."""
        try:
            if blueprint.path is None:
                raise FileNotFoundError("it has none")
            with blueprint.path.open(encoding="utf-8-sig") as file:
                return file.read(FILE_MOST)
        except (OSError, UnicodeDecodeError) as error:
            raise CantSave(f"The file of {blueprint.name} can't be read: {error}") from None

    def delete(self, blueprint_id: str) -> Blueprint:
        """Delete one of one's own. What was set up with it stays."""
        with self._lock:
            found = self.find(blueprint_id)
            if found is None:
                raise CantSave("There's no such Blueprint")
            if found.path is None or found.source == "builtin":
                raise CantSave(f"{found.name} comes with Mycodo, and stays")
            try:
                found.path.unlink(missing_ok=True)
            except OSError as error:
                raise CantSave(f"It can't be deleted: {error}") from None
            self._look()
        return found

    def add_directory(self, directory: Path, source: str) -> None:
        for path in sorted(directory.glob("*.py")):
            if not path.name.startswith("_"):
                self.add_file(path, source)

    def add_file(self, path: Path, source: str = "custom") -> Blueprint | None:
        try:
            # An editor on Windows can put a mark at its beginning
            with path.open(encoding="utf-8-sig") as file:
                text = file.read(FILE_MOST + 1)
            return self._add(read(text, str(path), source, path), str(path))
        except ModuleLoadError as error:
            self._problems[error.where] = error.problems
        except (OSError, UnicodeDecodeError) as error:
            self._problems[str(path)] = [Problem("file", f"The file can't be read: {error}")]
        return None

    def _add(self, blueprint: Blueprint, where: str) -> Blueprint:
        if blueprint.id in self._found:
            raise ModuleLoadError(where, [Problem("id", f"There's a Blueprint with the id {blueprint.id} already")])
        self._found[blueprint.id] = blueprint
        return blueprint

    def find(self, blueprint_id: str) -> Blueprint | None:
        with self._lock:
            self._look()
            return self._found.get(blueprint_id)

    def all(self) -> list[Blueprint]:
        with self._lock:
            self._look()
            return sorted(self._found.values(), key=lambda one: (one.name.casefold(), one.id))


def _write(path: Path, text: str) -> None:
    """All of a file, or as it was."""
    descriptor, beside = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".new")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
        os.replace(beside, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(beside)
        raise


def read(text: str, where: str, source: str = "custom", path: Path | None = None) -> Blueprint:
    """A Blueprint from the text of its file. Raises ModuleLoadError with everything that has to change."""
    found = _value_of(text, where)
    try:
        problems = check_blueprint(found)
    except Exception as error:
        # Something the check didn't expect. It's this file's problem and no other's
        problems = [Problem("BLUEPRINT", f"It can't be checked: {type(error).__name__}: {error}")]
    if problems:
        raise ModuleLoadError(where, problems)
    return _made(found, source, path)


def _value_of(text: str, where: str) -> Any:
    """What's assigned to BLUEPRINT. Nothing of the file is run."""

    def wrong(message: str) -> ModuleLoadError:
        return ModuleLoadError(where, [Problem("file", message)])

    if len(text) > FILE_MOST:
        raise wrong(f"The file has more than {FILE_MOST // 1000} kB")
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        raise wrong(f"Line {error.lineno}: {error.msg}" if error.lineno else str(error.msg)) from None
    except (ValueError, RecursionError, MemoryError):
        raise wrong("It isn't a file that can be read") from None
    value: ast.expr | None = None
    for index, line in enumerate(tree.body):
        if index == 0 and isinstance(line, ast.Expr) and isinstance(line.value, ast.Constant):
            # The text at the top that says what the file is
            continue
        named = isinstance(line, ast.Assign) and len(line.targets) == 1 and isinstance(line.targets[0], ast.Name)
        if not named or value is not None or line.targets[0].id != "BLUEPRINT":  # type: ignore[attr-defined]
            raise wrong(
                f"Line {line.lineno}: a Blueprint is only BLUEPRINT = {{...}}. It's read and never run, so nothing "
                "else can be in the file"
            )
        value = line.value  # type: ignore[attr-defined]
    if value is None:
        raise wrong("The file has no BLUEPRINT = {...}")
    for part in ast.walk(value):
        plain = isinstance(part, ast.Dict | ast.List | ast.Tuple | ast.Constant | ast.UnaryOp | ast.USub | ast.Load)
        if not plain or (isinstance(part, ast.Dict) and None in part.keys):
            line_number = getattr(part, "lineno", None)
            raise wrong(
                f"{f'Line {line_number}: ' if line_number else ''}only texts, numbers, True, False, None, lists and "
                "dicts can be in a Blueprint: it's read and never run"
            )
    try:
        return ast.literal_eval(value)
    except (ValueError, TypeError, RecursionError, MemoryError):
        raise wrong("It isn't made of texts, numbers, lists and dicts only") from None


def check_blueprint(found: Any) -> list[Problem]:
    """Everything wrong with what BLUEPRINT is. An empty list means it can be used."""
    if not isinstance(found, Mapping):
        return [Problem("BLUEPRINT", "BLUEPRINT is a dict: BLUEPRINT = {'id': ..., 'name': ...}")]
    if too_much := _too_much(found):
        return [Problem("BLUEPRINT", too_much)]
    if not all_sound(found):
        return [Problem("BLUEPRINT", "A text in it has half a character (a lone surrogate), which can't be shown")]
    if _too_large(found):
        return [Problem("BLUEPRINT", "A whole number in it is too large to be stored")]
    return _Check(found).problems


class _Check:
    def __init__(self, found: Mapping[str, Any]) -> None:
        self.problems: list[Problem] = []
        # What items can refer to: other items and questions, by their names
        self._questions: dict[str, Mapping[str, Any]] = {}
        self._items: dict[str, str] = {}
        self._parts: set[str] = set()
        # The part each of them is in ("" for all parts), and the one that's looked at now
        self._where: dict[str, str] = {}
        self._now = ""
        # What each item needs of the others, and the item that's looked at now
        self._needs: dict[str, set[str]] = {}
        self._item_now = ""
        parts = found.get("parts")
        self._known(found, "", _FILE | ({"parts", "add"} if parts is not None else {"add", "dashboard"}))
        if not isinstance(found.get("id"), str) or not MODULE_ID.fullmatch(found["id"]):
            self._wrong("id", "The Blueprint's id is lowercase letters, digits and _, such as system_measurements")
        for name in ("name", "version", "description"):
            if not isinstance(found.get(name), str) or not found[name].strip():
                self._wrong(name, "This is needed, and it's text")
        for name in ("author", "needs", "link"):
            self._text(found, name, name)
        if found.get("link") and not _LINK.fullmatch(str(found["link"])):
            self._wrong("link", "This is a web address, such as https://...")
        if not _texts(found.get("guide", [])):
            self._wrong("guide", "guide is a list of texts, one for each paragraph")
        self._version(found.get("requires_mycodo", "9.0"))
        if parts is None:
            pieces = [("", found)]
        elif isinstance(parts, list) and parts and all(isinstance(one, Mapping) for one in parts):
            pieces = [(f"parts[{index}].", one) for index, one in enumerate(parts)]
            for where, one in pieces:
                self._part(one, where)
        else:
            self._wrong("parts", "parts is a list of dicts, each with an id and a name")
            return
        holders = pieces if parts is None else [("", found), *pieces]
        # All names first: a dashboard can show what's added further down
        self._ask([(where, holder.get("questions", [])) for where, holder in holders])
        items = [entry for where, holder in holders for entry in self._name_items(holder.get("add", []), where)]
        for where, item in items:
            self._now = self._where[item["as"]]
            self._item(item, where)
        for where, holder in pieces:
            self._now = where
            self._dashboard(holder.get("dashboard"), f"{where}dashboard")
        self._circle()
        if not items and not any(holder.get("dashboard") for _, holder in pieces):
            self._wrong("add", "It adds nothing")

    def _wrong(self, where: str, message: str) -> None:
        self.problems.append(Problem(where, message))

    def _known(self, found: Mapping[str, Any], where: str, names: set[str]) -> None:
        for unknown in sorted(str(one) for one in set(found) - names):
            self._wrong(f"{where}{unknown}", "There's no field with this name here. Is it misspelled?")

    def _text(self, found: Mapping[str, Any], name: str, where: str) -> None:
        if name in found and not isinstance(found[name], str):
            self._wrong(where, "This is text")

    def _flag(self, found: Mapping[str, Any], name: str, where: str) -> None:
        if name in found and not isinstance(found[name], bool):
            self._wrong(where, f"{name} is True or False")

    def _version(self, wanted: Any) -> None:
        if not isinstance(wanted, str) or not re.fullmatch(r"\d{1,4}(\.\d{1,4}){0,2}", wanted):
            self._wrong("requires_mycodo", 'This is a version of Mycodo, such as "9.0"')
        elif [int(one) for one in wanted.split(".")] > [int(one) for one in re.findall(r"\d+", __version__)[:3]]:
            self._wrong("requires_mycodo", f"It's for Mycodo {wanted} or newer, and this one is {__version__}")

    def _part(self, part: Mapping[str, Any], where: str) -> None:
        self._known(part, where, _PART)
        if not isinstance(part.get("id"), str) or not MODULE_ID.fullmatch(part["id"]) or part["id"] in self._parts:
            self._wrong(f"{where}id", "Each part has an id of its own: lowercase letters, digits and _")
        self._parts.add(str(part.get("id")))
        if not isinstance(part.get("name"), str) or not part["name"].strip():
            self._wrong(f"{where}name", "Each part has a name")
        self._text(part, "description", f"{where}description")
        self._flag(part, "chosen", f"{where}chosen")

    def _ask(self, listed: list[tuple[str, Any]]) -> None:
        for where, questions in listed:
            if not isinstance(questions, list) or not all(isinstance(one, Mapping) for one in questions):
                self._wrong(f"{where}questions", "questions is a list of dicts, each with an id and a type")
                return
        everything: list[Mapping[str, Any]] = [_as_option(one) for _, questions in listed for one in questions]
        for one in (one for _, questions in listed for one in questions if BEFORE_TRYING in one):
            at = f"questions.{one.get('id')}.{BEFORE_TRYING}"
            if one.get("type") != "channel":
                self._wrong(at, "Only an output is tried: this goes with a question of the type channel")
            elif not isinstance(one[BEFORE_TRYING], str) or not one[BEFORE_TRYING].strip():
                self._wrong(at, "This is a text")
        # Together: a question of a part can depend on one that's for all of them
        wrong = check_options(everything, "questions")
        self.problems += wrong or check_defaults(everything, "questions")
        for one in everything:
            if isinstance(one.get("type"), str) and one["type"] in option_tools.TYPES and one["type"] not in QUESTIONS:
                self._wrong(f"questions.{one.get('id')}", f"A question can't be of the type {one['type']}")
            if one.get("type") in EQUIPMENT and one.get("default") is not None:
                self._wrong(f"questions.{one.get('id')}.default", "What somebody has can't be known here: no default")
            self._questions[str(one.get("id"))] = one
        for where, questions in listed:
            self._where |= {str(one.get("id")): where for one in questions}
        for where, questions in listed:
            self._now = where
            for one in questions:
                shown = one.get("show_if")
                if isinstance(shown, Mapping):
                    self._in_reach(str(shown.get("option")), f"questions.{one.get('id')}.show_if")

    def _in_reach(self, name: str, where: str) -> None:
        """A part has its own questions and items, and those for all parts. Another one may not be there."""
        if self._where.get(name, "") not in ("", self._now):
            self._wrong(
                where, f"{name} is in another part, which may not be there: what several use is above the parts"
            )

    def _circle(self) -> None:
        """Things that need each other in a circle can't be added one after the other."""
        waiting = {name: needs & set(self._items) for name, needs in self._needs.items()}
        while ready := [name for name, needs in waiting.items() if not needs & set(waiting)]:
            for name in ready:
                del waiting[name]
        if waiting:
            self._wrong("add", f"These need each other in a circle: {', '.join(waiting)}")

    def _name_items(self, items: Any, where: str) -> Iterator[tuple[str, Mapping[str, Any]]]:
        if not isinstance(items, list) or not all(isinstance(one, Mapping) for one in items):
            self._wrong(f"{where}add", "add is a list of dicts, each with what it's called here: 'as'")
            return
        for index, item in enumerate(items):
            here, name = f"{where}add[{index}]", item.get("as")
            if not isinstance(name, str) or not MODULE_ID.fullmatch(name):
                self._wrong(f"{here}.as", "Say what it's called in this file: lowercase letters, digits and _")
                continue
            if name in self._items or name in self._questions:
                self._wrong(f"{here}.as", f"Something else is called {name} already")
            kinds = [kind for kind in (*KINDS, METHOD) if kind in item]
            if len(kinds) != 1 or not isinstance(item[kinds[0]], str):
                self._wrong(here, "Say which module it is, such as 'input': 'system_temperature'")
                continue
            if kinds[0] == METHOD and item[METHOD] not in ROWS_OF:
                self._wrong(f"{here}.{METHOD}", "A method is a 'program' or a 'schedule'")
                continue
            self._items[name], self._where[name] = kinds[0], where
            yield here, item

    def _item(self, item: Mapping[str, Any], where: str) -> None:
        self._item_now = item["as"]
        self._needs[self._item_now] = set()
        if METHOD in item:
            self._method(item, where)
            self._item_now = ""
            return
        self._known(item, f"{where}.", _ITEM)
        for name in ("name", "about", "in", "list"):
            self._text(item, name, f"{where}.{name}")
        for name in ("optional", "try"):
            self._flag(item, name, f"{where}.{name}")
        self._condition(item.get("if"), f"{where}.if")
        kind = self._items[item["as"]]
        if (kind == DeviceKind.ACTION) != ("in" in item):
            self._wrong(f"{where}.in", "An Action names what it's added to with 'in', and only an Action does")
        elif "in" in item and self._items.get(str(item["in"])) not in (DeviceKind.INPUT, DeviceKind.FUNCTION):
            self._wrong(f"{where}.in", "This names an Input or a Function of this file")
        elif "in" in item:
            self._needs[self._item_now].add(item["in"])
            self._in_reach(item["in"], f"{where}.in")
        period = item.get("period")
        if isinstance(period, Mapping):
            self._answer(period, f"{where}.period", {"integer", "number", "duration"})
        elif period is not None and (
            isinstance(period, bool) or not isinstance(period, int | float) or not 0 < period <= PERIOD_MAX
        ):
            self._wrong(f"{where}.period", "This is a number of seconds, or {'answer': the id of a question}")
        self._options(item.get("options", {}), f"{where}.options")
        self._of_channels(item.get("channels"), f"{where}.channels", CHANNEL_FIELDS)
        self._of_channels(item.get("measurements"), f"{where}.measurements", MEASUREMENT_FIELDS)
        if kind == DeviceKind.ACTION and ("channels" in item or "measurements" in item):
            self._wrong(where, "An Action has no channels or measurements")
        self._item_now = ""

    def _method(self, item: Mapping[str, Any], where: str) -> None:
        """A program or a schedule. Whether its settings and steps can be like that is known when it's added."""
        rows = ROWS_OF[item[METHOD]]
        self._known(item, f"{where}.", _METHOD - set(ROWS_OF.values()) | {rows})
        for name in ("name", "about"):
            self._text(item, name, f"{where}.{name}")
        self._flag(item, "optional", f"{where}.optional")
        self._condition(item.get("if"), f"{where}.if")
        self._options(item.get("options", {}), f"{where}.options")
        listed = item.get(rows)
        if not isinstance(listed, list) or not listed or not all(isinstance(one, Mapping) for one in listed):
            self._wrong(f"{where}.{rows}", f"{rows} is a list of dicts, one for each")
            return
        for index, row in enumerate(listed):
            here = f"{where}.{rows}[{index}]"
            self._condition(row.get("if"), f"{here}.if")
            self._options({name: one for name, one in row.items() if name != "if"}, here)

    def _of_channels(self, given: Any, where: str, names: set[str]) -> None:
        """What's set of the channels of a device. Whether it can be is known when it's added."""
        if given is None:
            return
        if not isinstance(given, Mapping) or not all(isinstance(one, Mapping) for one in given.values()):
            self._wrong(where, "This is a dict by the number of the channel: {0: {'name': 'Pump'}}")
            return
        for number, settings in given.items():
            here = f"{where}.{number}"
            if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= 9999:
                self._wrong(here, "A channel is given by its number")
            self._known(settings, f"{here}.", names)
            self._text(settings, "name", f"{here}.name")
            self._flag(settings, "enabled", f"{here}.enabled")
            for name in ("options", "settings"):
                if name in settings:
                    if settings[name] and set(settings[name]) in ({"answer"}, {"state"}):
                        self._wrong(f"{here}.{name}", "An answer is for one of these, and not for all of them")
                    self._options(settings[name], f"{here}.{name}")

    def _dashboard(self, dashboard: Any, where: str) -> None:
        if dashboard is None:
            return
        if isinstance(dashboard, Mapping) and "widgets" in dashboard:
            self._placed(dashboard, where)
            return
        rows = dashboard.get("rows") if isinstance(dashboard, Mapping) else None
        if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
            self._wrong(where, "A dashboard is {'rows': [{'height': 8, 'widgets': [...]}, ...]}")
            return
        self._known(dashboard, f"{where}.", {"name", "rows"})
        self._text(dashboard, "name", f"{where}.name")
        for index, row in enumerate(rows):
            here = f"{where}.rows[{index}]"
            self._known(row, f"{here}.", {"height", "widgets"})
            if not _whole(row.get("height"), HEIGHT_MOST):
                self._wrong(f"{here}.height", f"A row is 1 to {HEIGHT_MOST} high, in rows of the grid")
            widgets = row.get("widgets")
            if not isinstance(widgets, list) or not widgets or not all(isinstance(one, Mapping) for one in widgets):
                self._wrong(f"{here}.widgets", "widgets is a list of dicts, each with its kind")
                continue
            for number, widget in enumerate(widgets):
                self._widget(widget, f"{here}.widgets[{number}]")
            widths = [one.get("width", 1) for one in widgets]
            if all(_whole(one, WIDTH_MOST) for one in widths) and sum(widths) > WIDTH_MOST:
                self._wrong(here, f"The widths of a row are {WIDTH_MOST} together at most")
        if sum(row["height"] for row in rows if _whole(row.get("height"), HEIGHT_MOST)) > ROWS_MOST:
            self._wrong(where, f"A dashboard is {ROWS_MOST} rows of the grid high at most")

    def _placed(self, dashboard: Mapping[str, Any], where: str) -> None:
        """A dashboard whose widgets each have a place of their own."""
        self._known(dashboard, f"{where}.", {"name", "widgets"})
        self._text(dashboard, "name", f"{where}.name")
        widgets = dashboard["widgets"]
        if not isinstance(widgets, list) or not widgets or not all(isinstance(one, Mapping) for one in widgets):
            self._wrong(f"{where}.widgets", "widgets is a list of dicts, each with its kind and its place")
            return
        taken: set[tuple[int, int]] = set()
        for index, widget in enumerate(widgets):
            here = f"{where}.widgets[{index}]"
            self._widget(widget, here, "place")
            place = widget.get("place")
            whole = isinstance(place, list | tuple) and len(place) == 4
            if not whole or not all(isinstance(one, int) and not isinstance(one, bool) for one in place):
                self._wrong(f"{here}.place", "This is [column, row, width, height], in columns and rows of the grid")
                continue
            x, y, wide, high = place
            if min(x, y) < 0 or min(wide, high) < 1 or x + wide > COLUMNS or y + high > ROWS_MOST:
                self._wrong(f"{here}.place", f"The grid has {COLUMNS} columns and {ROWS_MOST} rows, counted from 0")
                continue
            covers = {(column, row) for column in range(x, x + wide) for row in range(y, y + high)}
            if covers & taken:
                self._wrong(f"{here}.place", "Another widget is there already")
                return
            taken |= covers

    def _widget(self, widget: Mapping[str, Any], where: str, size: str = "width") -> None:
        self._known(widget, f"{where}.", {*_WIDGET, size})
        if widget.get("kind") not in WIDGETS:
            self._wrong(f"{where}.kind", f"There's no such widget. The kinds: {', '.join(sorted(WIDGETS))}")
        self._text(widget, "name", f"{where}.name")
        if not _whole(widget.get("width", 1), WIDTH_MOST):
            self._wrong(f"{where}.width", f"This is its share of the row: a whole number up to {WIDTH_MOST}")
        self._condition(widget.get("if"), f"{where}.if")
        self._phone(widget.get("phone"), f"{where}.phone")
        options, kind = widget.get("options", {}), WIDGETS.get(str(widget.get("kind")))
        self._options(options, f"{where}.options")
        if kind is not None and isinstance(options, Mapping):
            known = [str(one["id"]) for one in kind.options]
            for name in options.keys() - set(known):
                self._wrong(f"{where}.options.{name}", f"This widget has no such option. It has: {', '.join(known)}")

    def _phone(self, phone: Any, where: str) -> None:
        if phone is None:
            return
        if not isinstance(phone, Mapping):
            self._wrong(where, "This is {'position': 1, 'height': 120, 'hidden': False}, each only if it's needed")
            return
        self._known(phone, f"{where}.", {*_PHONE, "hidden"})
        self._flag(phone, "hidden", f"{where}.hidden")
        for name, (least, most) in _PHONE.items():
            if name in phone and not (_whole(phone[name], most) and phone[name] >= least):
                self._wrong(f"{where}.{name}", f"This is a whole number from {least} to {most}")

    def _condition(self, condition: Any, where: str) -> None:
        if condition is None:
            return
        if isinstance(condition, list):
            for index, one in enumerate(condition):
                self._condition({} if one is None or isinstance(one, list) else one, f"{where}[{index}]")
            return
        known = ({"answer", "equals"}, {"answer", "in"}, {"answer", "given"})
        if not isinstance(condition, Mapping) or set(condition) not in known:
            self._wrong(
                where,
                "This is {'answer': id, 'equals': value}, {'answer': id, 'in': [values]} or {'answer': id, 'given': "
                "True}, or a list of them that all have to be met",
            )
        elif condition["answer"] not in self._questions:
            self._wrong(where, f"There's no question {condition['answer']!r}")
        elif self._where.get(condition["answer"], "") not in ("", self._now):
            self._in_reach(condition["answer"], where)
        elif not isinstance(condition.get("in", []), list):
            self._wrong(where, "'in' is a list of values")
        elif not isinstance(condition.get("given", True), bool):
            self._wrong(where, "'given' is True if it has to be answered, and False if it must not be")

    def _answer(self, value: Mapping[str, Any], where: str, types: set[str] | None = None) -> None:
        question = self._questions.get(str(value.get("answer")))
        if set(value) != {"answer"} or question is None:
            self._wrong(where, "This is {'answer': the id of a question}")
        elif types is not None and question.get("type") not in types:
            self._wrong(where, f"The question {question['id']} is of another type: {question.get('type')}")
        elif question.get("type") in EQUIPMENT and self._items.get(self._item_now) == METHOD:
            self._wrong(where, "A method names no equipment: what goes by it does")
        else:
            self._in_reach(str(value["answer"]), where)

    def _options(self, options: Any, where: str) -> None:
        if not isinstance(options, Mapping) or not all(isinstance(name, str) for name in options):
            self._wrong(where, "options is a dict: what the options of the module or widget are set to")
            return
        waiting: list[tuple[str, Any]] = [(f"{where}.{name}", value) for name, value in options.items()]
        while waiting:
            here, value = waiting.pop()
            if isinstance(value, str) and ADDRESS.search(value):
                self._wrong(here, "An address of somebody's own isn't put into a Blueprint: ask for it")
            elif isinstance(value, Mapping):
                if "answer" in value:
                    self._answer(value, here)
                elif set(value) == {"sum"}:
                    self._sum(value["sum"], here)
                elif set(value) == {"state"}:
                    self._state(value["state"], here)
                elif (reference := referred(value)) is not None:
                    self._refer(*reference, here)
                else:
                    waiting += [(f"{here}.{name}", one) for name, one in value.items()]
            elif isinstance(value, list | tuple):
                for index, one in enumerate(value):
                    if isinstance(one, Mapping) and "if" in one:
                        self._condition(one["if"], f"{here}.{index}.if")
                        one = {name: each for name, each in one.items() if name != "if"}
                    waiting.append((f"{here}.{index}", one))
            elif value is not None and not isinstance(value, str | int | float):
                self._wrong(here, "This is text, a number, True, False, None, a list or a dict")

    def _sum(self, values: Any, where: str) -> None:
        """The one calculation there is: numbers and answers that are added up."""
        if not isinstance(values, list) or not values:
            self._wrong(where, "This is {'sum': [...]}, a list of numbers and answers")
            return
        for index, one in enumerate(values):
            if isinstance(one, Mapping):
                self._answer(one, f"{where}.{index}", NUMBERS)
            elif isinstance(one, bool) or not isinstance(one, int | float):
                self._wrong(f"{where}.{index}", "This is a number, or {'answer': the id of a question}")

    def _state(self, name: Any, where: str) -> None:
        """What an Output's channel is at: of one that's asked for, or of an Output of this file."""
        question = self._questions.get(str(name))
        if question is None:
            self._refer("channel", str(name), where)
        elif question.get("type") != "channel":
            self._wrong(where, "This is {'state': the id of a question for a channel, or relays.0}")
        else:
            self._in_reach(str(name), where)

    def _refer(self, target: str, name: str, where: str) -> None:
        item, dot, channel = name.partition(".")
        kind = self._items.get(item)
        if kind is None:
            self._wrong(where, f"Nothing in this file is called {item!r}")
        elif self._items.get(self._item_now) == METHOD and target != METHOD:
            self._wrong(where, "A method names no device: what goes by it does")
        elif (target == METHOD) != (kind == METHOD):
            called = "a method" if kind == METHOD else "a device"
            self._wrong(where, f"{item} is {called} of this file, and this has to be {_A[target]}")
        elif (target in ("device", METHOD)) == bool(dot) or (dot and not _CHANNEL.fullmatch(channel)):
            shown = "heat" if target in ("device", METHOD) else "heat.0, with the number of its channel"
            self._wrong(where, f"A {target} is named as {shown}")
        elif target == "channel" and kind != DeviceKind.OUTPUT:
            self._wrong(where, f"{item} isn't an Output, so it has no channel to switch")
        else:
            self._in_reach(item, where)
            if self._item_now:
                self._needs[self._item_now].add(item)


_A = {
    "device": "a device",
    "channel": "a channel of an Output",
    "measurement": "a measurement of a device",
    METHOD: "a method",
}


def referred(value: Any) -> tuple[str, str] | None:
    """What a value in a Blueprint's options names of the same file: ("measurement", "heat.0"). None for the rest."""
    if not isinstance(value, Mapping) or len(value) != 1:
        return None
    ((target, name),) = value.items()
    return (target, name) if target in REFERENCES and isinstance(name, str) else None


def _as_option(question: Mapping[str, Any]) -> dict[str, Any]:
    """A question without what only a question has."""
    return {key: one for key, one in question.items() if key != BEFORE_TRYING}


def _whole(value: Any, most: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= most


def _made(found: Mapping[str, Any], source: str, path: Path | None) -> Blueprint:
    parts = found.get("parts")
    questions = [MappingProxyType(dict(one)) for one in found.get("questions", ())]
    for one in [*questions, *(one for part in parts or () for one in part.get("questions", ()))]:
        # What can't be asked raises here, and not while someone answers
        build_model("question", [_as_option(one)])
    if parts is None:
        own = {name: found[name] for name in ("add", "dashboard") if name in found}
        made: tuple[Part, ...] = (_part_of(own | {"id": "", "name": found["name"]}),)
    else:
        made = tuple(_part_of(one) for one in parts)
    return Blueprint(
        id=found["id"],
        name=found["name"].strip(),
        version=found["version"].strip(),
        author=found.get("author", ""),
        link=found.get("link", ""),
        description=found["description"],
        guide=tuple(found.get("guide", ())),
        needs=found.get("needs", ""),
        questions=tuple(questions),
        items=_items_of(found) if parts is not None else (),
        methods=_methods_of(found) if parts is not None else (),
        parts=made,
        source=source,
        path=path,
        declaration=found,
    )


def _part_of(part: Mapping[str, Any]) -> Part:
    dashboard = part.get("dashboard") or {}
    return Part(
        id=part["id"],
        name=part["name"],
        description=part.get("description", ""),
        chosen=part.get("chosen", True),
        questions=tuple(MappingProxyType(dict(one)) for one in part.get("questions", ())),
        items=_items_of(part),
        methods=_methods_of(part),
        dashboard=dashboard.get("name", ""),
        rows=tuple(
            Row(
                row["height"],
                tuple(
                    BlueprintWidget(
                        one["kind"],
                        one.get("name", ""),
                        one.get("width", 1),
                        one.get("options", {}),
                        one.get("if"),
                        phone=one.get("phone") or {},
                    )
                    for one in row["widgets"]
                ),
            )
            for row in dashboard.get("rows", ())
        ),
        placed=tuple(
            BlueprintWidget(
                one["kind"],
                one.get("name", ""),
                1,
                one.get("options", {}),
                one.get("if"),
                tuple(one["place"]),
                one.get("phone") or {},
            )
            for one in dashboard.get("widgets", ())
        ),
    )


def _items_of(holder: Mapping[str, Any]) -> tuple[Item, ...]:
    return tuple(_item_of(one) for one in holder.get("add", ()) if METHOD not in one)


def _methods_of(holder: Mapping[str, Any]) -> tuple[MethodItem, ...]:
    return tuple(
        MethodItem(
            name=one["as"],
            type=one[METHOD],
            title=one.get("name", ""),
            about=one.get("about", ""),
            options=one.get("options", {}),
            rows=tuple(one[ROWS_OF[one[METHOD]]]),
            optional=one.get("optional", False),
            only_if=one.get("if"),
        )
        for one in holder.get("add", ())
        if METHOD in one
    )


def _item_of(item: Mapping[str, Any]) -> Item:
    kind = next(one for one in KINDS if one in item)
    return Item(
        name=item["as"],
        kind=str(kind),
        module=item[kind],
        title=item.get("name", ""),
        about=item.get("about", ""),
        period=item.get("period"),
        options=item.get("options", {}),
        optional=item.get("optional", True),
        tried=item.get("try", kind == DeviceKind.INPUT) and kind == DeviceKind.INPUT,
        only_if=item.get("if"),
        parent=item.get("in", ""),
        action_list=item.get("list", ""),
        channels=item.get("channels") or {},
        measurements=item.get("measurements") or {},
    )
