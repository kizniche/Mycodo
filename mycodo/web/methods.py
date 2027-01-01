"""The pages for methods: the schedules and programs there are, adding one, and a method's own page.

A method's points or steps are one table, which is saved as a whole. Until it's saved, every change to it is
drawn: the table is sent here, and what comes back is what it would be. The buttons that add, move and take
away a row work the same way, so they need no script: without one the page is loaded with the table as it
was typed.

Values are stored in one unit for each kind of measurement, and typed and shown here in the one the method
is set to. What was shown and is sent back as it was keeps its stored value to the last digit.
"""

import dataclasses
import hashlib
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from markupsafe import Markup
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from mycodo import methods as calculation
from mycodo.db import Permission
from mycodo.db.base import new_id
from mycodo.methods import LONGEST, MOST_POINTS, How, Laid
from mycodo.methods.schedule import MONTHS, WEEKDAYS
from mycodo.methods.words import says
from mycodo.module.program import PROGRAM as RUN_PROGRAM
from mycodo.registry import LoadedModule
from mycodo.registry.options import value_of
from mycodo.services import DeviceInfo, InUse, LoginInfo, MethodInfo, NotFound, ServiceError, Standing
from mycodo.services.methods import AGAIN_LEAST, NEAR_AT_FIRST, PROGRAM, SCHEDULE, InvalidMethod, all_held, build
from mycodo.text import lasts, named
from mycodo.units import UnitError, Units
from mycodo.units.shown import InUnit, in_unit
from mycodo.web import drawing, forms
from mycodo.web.devices import KINDS, Site, device_picks, plain
from mycodo.web.drawing import DAY, HOUR, MINUTE, SPANS, Drawing, Values
from mycodo.web.operate import text as _text
from mycodo.web.operate import typed_number as _number
from mycodo.zone import system_zone

if TYPE_CHECKING:
    from mycodo.web.programs import ShownProgram

PATH = "/methods"
# A table of the most points there can be has this many fields, and some
MOST_FIELDS = MOST_POINTS * 12
CYCLES = {
    "day": "Every day",
    "week": "Every week",
    "month": "Every month",
    "year": "Every year",
    "every": "Every so long, of any length",
    "once": "Once, by the date",
}
LENGTHS = {"seconds": 1, "minutes": MINUTE, "hours": HOUR, "days": DAY}
ON_OFF, PLAIN = "on_off", "plain"
SINE = ("lowest", "highest", "waves", "peak")
BEZIER = ("shift_angle", "x0", "y0", "x1", "y1", "x2", "y2", "x3", "y3")
_ROW = re.compile(r"row\.(\d{1,6})\.(\w+)")
# In a step's row: something to do in it
_TASK = re.compile(r"task(\d{1,3})_([a-z_]+)")
# In a program's settings: a value it has beside its own
_OTHER = re.compile(r"other\.(\d{1,3})\.([a-z_]+)")
# What a task's being done does to its step
WAITS, ENDS, GOES_ON = "wait", "end", "go"
# What says that a task is done: a user, or else a value of the program that's measured, as a step waits for one
BY_HAND = "hand"

Typed = dict[str, str]


class _Wrong(ValueError):
    """What was typed can't be read, in words."""


# How values are shown and typed


@dataclass(frozen=True)
class Shown:
    """What a method's values are, and the unit they're shown and typed in."""

    on_off: bool = False
    kind: str = ""
    kind_name: str = ""
    difference: bool = False
    unit: str = ""
    symbol: str = ""
    out: Callable[[float], float] = float
    back: Callable[[float], float] = float
    # Whether a line stays a line in the unit
    linear: bool = True
    # How a distance from a value is shown. None: a measurement can't be compared with its values
    distance: InUnit | None = None

    @classmethod
    def of_method(cls, units: Units, info: MethodInfo) -> "Shown":
        """How a method's values are shown: in its unit, or in the one they're stored in where one of them can't be
        in its unit, such as 0 in one that's a logarithm. Its page then opens, and its unit can be changed there."""
        shape = info.settings.get("shape")
        numbers = [info.settings.get(name) for name in ("lowest", "highest", "end_value")]
        numbers += [row.options.get("value") for row in info.rows]
        if isinstance(shape, Mapping):
            numbers += [each for name, each in shape.items() if name[0] == "y"]
            if shape.get("type") == "sine" and all(map(_is_number, (shape.get("shift_y"), shape.get("amplitude")))):
                numbers += [shape["shift_y"] - shape["amplitude"], shape["shift_y"] + shape["amplitude"]]
        return cls.for_numbers(units, info.settings, numbers)

    @classmethod
    def for_numbers(cls, units: Units, settings: Mapping[str, Any], numbers: Sequence[Any]) -> "Shown":
        """How such numbers are shown: in their unit, or in the one they're stored in where one can't be in that."""
        found = cls.of(units, settings)
        try:
            for number in numbers:
                if _is_number(number):
                    found.out(float(number))
        except (ArithmeticError, ValueError):
            return cls.of(units, {**settings, "unit": ""})
        return found

    @classmethod
    def of(cls, units: Units, settings: Mapping[str, Any]) -> "Shown":
        kind, difference = str(settings.get("kind") or ""), bool(settings.get("difference"))
        if settings.get("on_off"):
            return cls(on_off=True)
        if not kind:
            return cls()
        try:
            name, stored = units.kind(kind).name, units.values_in(kind)
        except UnitError:
            # A kind that was removed: its numbers are shown as they're stored
            return cls(kind=kind, kind_name=kind, difference=difference)
        unit = str(settings.get("unit") or stored)
        try:
            out, back = units.conversion(stored, unit), units.conversion(unit, stored)
            symbol = units.unit(unit).symbol
        except UnitError:
            unit = stored
            out, back = units.conversion(stored, stored), units.conversion(stored, stored)
            symbol = units.unit(stored).symbol
        if difference:
            # 2 above is 3.6 above, not 35.6: a difference is converted without the offset
            return cls(False, kind, name, True, unit, symbol, lambda x: x * out.factor, lambda x: x * back.factor)
        distance = in_unit({"difference": True}, units, stored, unit)
        return cls(False, kind, name, False, unit, symbol, out, back, out.linear, distance)

    @property
    def values(self) -> Values:
        return Values(self.out, self.symbol, self.on_off, self.linear)

    @property
    def words(self) -> str:
        """What the values are, for a list."""
        if self.on_off:
            return "On and off"
        if not self.kind:
            return "Numbers"
        named = f"{self.kind_name}, {self.symbol}" if self.symbol else self.kind_name
        return f"{named}, as differences" if self.difference else named

    def text(self, value: Any) -> str:
        """A stored number as it goes in a field."""
        if value is None or isinstance(value, bool):
            return ""
        return plain(float(f"{self.out(float(value)):.10g}"))

    def number(self, typed: str) -> float:
        """What a number that was typed is stored as."""
        try:
            return float(f"{self.back(_number(typed)):.12g}")
        except ValueError:
            raise _Wrong("a number is needed") from None

    def typed_number(self, typed: str) -> float | None:
        """The same. None: it's no number."""
        try:
            return self.number(typed)
        except _Wrong:
            return None

    def distance_text(self, value: Any) -> str:
        return self.distance.shown(float(value)) if self.distance is not None and _is_number(value) else ""

    def distance_number(self, typed: str) -> float | None:
        """What a distance that was typed is stored as. None: nothing was."""
        found = self.distance.typed(typed) if self.distance is not None else None
        if isinstance(found, str) or (found is not None and not found > 0):
            raise _Wrong("a number above 0 is needed")
        return found


@dataclass(frozen=True)
class OtherValue:
    """A value that a program has beside its own, and how it's shown and typed in a step."""

    id: str
    name: str
    shown: Shown
    # What's close enough for a step that waits for it and has none of its own
    near: str = ""

    @property
    def waited_for(self) -> bool:
        """Whether a step can wait until it's measured."""
        return self.shown.on_off or bool(self.shown.kind)

    def text(self, value: Any) -> str:
        """What a step has of it. Nothing: it gives none."""
        if self.shown.on_off:
            return {True: "on", False: "off"}.get(value, "") if isinstance(value, bool) else ""
        return self.shown.text(value) if _is_number(value) else ""

    def number(self, typed: str) -> float | bool | None:
        if not typed:
            return None
        if self.shown.on_off:
            return typed == "on"
        try:
            return self.shown.number(typed)
        except _Wrong:
            raise _Wrong(f'"{self.name}" needs a number, or nothing') from None


def others_of(units: Units, info: MethodInfo) -> list[OtherValue]:
    """The values that a program has beside its own."""
    found = []
    for one in info.settings.get("others") or []:
        numbers = [one.get("lowest"), one.get("highest")]
        numbers += [(row.options.get("others") or {}).get(one["id"]) for row in info.rows]
        shown = Shown.for_numbers(units, one, numbers)
        near = shown.distance_text(one.get("near") or NEAR_AT_FIRST.get(shown.kind))
        found.append(OtherValue(one["id"], one["name"], shown, near))
    return found


def waited_for(shown: Shown, others: Sequence[OtherValue]) -> list[tuple[str, str]]:
    """The values that a step of a program can wait for, each as its field has it and by its name."""
    own = [("", "the program's own value")] if shown.distance is not None else []
    return own + [(str(index), one.name) for index, one in enumerate(others) if one.waited_for]


def done_by(shown: Shown, others: Sequence[OtherValue]) -> list[tuple[str, str]]:
    """The values that can tick off something to do, each as its field has it and by its name."""
    own = [("", "the measurement")] if shown.on_off or shown.kind else []
    return own + [(by, f'"{name}"') for by, name in waited_for(shown, others) if by]


def gives(row: Typed, others: Sequence[OtherValue]) -> list[int]:
    """Which of the values beside the program's own a step has a field for: those it gives, and those that were
    added to it and are still empty."""
    return [index for index in range(len(others)) if row.get(f"other{index}") or row.get(f"gives{index}")]


def length_typed(seconds: float, days: bool = True) -> tuple[str, str]:
    """A length of time as it's typed: a number and the largest unit it reads well in. That's one that makes it
    a whole number, as in 90 minutes, or else the largest one, as in 29.53 days."""
    sizes = [(unit, size) for unit, size in reversed(LENGTHS.items()) if days or unit != "days"]
    for unit, size in sizes:
        if seconds and seconds % size == 0 and seconds / size < 1000:
            return plain(seconds / size), unit
    for unit, size in sizes:
        count = seconds / size
        if count < 1:
            continue
        if math.isclose(round(count, 4) * size, seconds, rel_tol=1e-12, abs_tol=1e-6):
            return plain(round(count, 4)), unit
    return plain(seconds), "seconds" if seconds else "minutes"


def length_stored(number: str, unit: str) -> float:
    try:
        seconds = _number(number) * LENGTHS[unit]
    except (ValueError, KeyError):
        raise _Wrong("it needs a length of time") from None
    if seconds < 0:
        raise _Wrong("it can't last less than nothing")
    if seconds > LONGEST:
        raise _Wrong("it can last 100 years at most")
    # 1.1 hours are 3960 seconds, and not a ten millionth more
    return round(seconds, 6)


# A method's points or steps, as a table


class Table:
    """The points or steps of a method as they're typed: each a row of texts, by the fields' names."""

    def __init__(self, info: MethodInfo, shown: Shown, others: Sequence[OtherValue] = ()) -> None:
        self.info, self.shown, self.others = info, shown, others
        self.waited_for = [value for value, _ in waited_for(shown, others)]
        self.steps = info.type == PROGRAM
        self.cycle = str(info.settings.get("cycle", ""))
        self.named = "Step" if self.steps else "Point"
        self.saved = {row.id: row.options for row in info.rows}
        # What's close enough to the program's own value for a step that doesn't say
        self.near = shown.distance_text(info.settings.get("near") or NEAR_AT_FIRST.get(shown.kind))

    def rows(self) -> list[Typed]:
        return [self.typed(row.options) | {"id": row.id, "like": ""} for row in self.info.rows]

    def typed(self, options: Mapping[str, Any]) -> Typed:
        """A stored point or step as it's typed. What can't be shown is empty: a restored database can hold it."""
        value, does = options.get("value"), str(options.get("does" if self.steps else "then") or "stay")
        if does != "follow":
            if self.shown.on_off and isinstance(value, bool):
                does = "on" if value else "off"
            elif value is None:
                does = "nothing"
        found = {"does": does, "value": self.shown.text(value) if _is_number(value) else ""}
        if self.steps:
            length = options.get("length") or 0
            in_days = options.get("counted") == "days"
            number, unit = (plain(length), "days") if in_days else length_typed(length, days=False)
            within, within_unit = length_typed(options.get("within") or 0, days=False)
            for index, task in enumerate(_tasks(options)):
                found |= {f"task{index}_{name}": typed for name, typed in self.task_typed(task).items()}
            has = options.get("others") or {}
            found |= {f"other{index}": one.text(has.get(one.id)) for index, one in enumerate(self.others)}
            by = self.by_typed(options.get("by"))
            by = by or next(iter(self.waited_for), "")
            longest, longest_unit = length_typed(options.get("longest") or 0, days=False)
            return found | {
                "counts": str(options.get("counts") or "always"),
                "by": by,
                "side": str(options.get("side") or "near"),
                "near": self.waited(by).distance_text(options.get("near")),
                "longest": longest if options.get("longest") else "",
                "longest_unit": longest_unit,
                "then": str(options.get("then") or "stop"),
                "attended": "1" if options.get("attended") else "",
                "within": within if options.get("within") else "",
                "within_unit": within_unit,
                "name": str(options.get("name") or ""),
                "length": number,
                "length_unit": unit,
                "schedule": str(options.get("schedule") or ""),
                "ends": str(options.get("ends") or "time"),
            }
        after, unit = length_typed(options.get("after") or 0)
        return found | {
            "weekday": str(options.get("weekday", 0)),
            "month": str(options.get("month", 1)),
            "day": str(options.get("day", 1)),
            "time": _clock(str(options.get("time") or "")),
            "at": _clock(str(options.get("at") or "")),
            "after": after,
            "after_unit": unit,
        }

    def by_typed(self, value_id: Any) -> str:
        """One of the program's values as a field has it. Nothing: its own."""
        return next((str(index) for index, one in enumerate(self.others) if one.id == value_id), "")

    def task_typed(self, task: Mapping[str, Any]) -> Typed:
        """Something to do in a step, as it's typed."""
        found = task_typed(task)
        if task.get("by") is None:
            return found
        by, to = self.by_typed(task["by"]), task.get("to")
        shown = self.waited(by)
        if shown.on_off:
            text = {True: "on", False: "off"}.get(to, "") if isinstance(to, bool) else ""
        else:
            text = shown.text(to) if _is_number(to) else ""
        return found | {"by": by, "side": str(task.get("side") or "above"), "to": text}

    @staticmethod
    def _reminders_stored(task: Typed, was: Mapping[str, Any] | None, shown: Typed) -> dict[str, Any]:
        """When a task is told of before it comes, and again until it's done, as it's stored."""
        found = {}
        for name, about in (("heads_up", "is told of before it comes"), ("again", "is told of again")):
            if was is not None and task[name] == shown[name]:
                found[name] = was.get(name) or 0.0
                continue
            try:
                found[name] = length_stored(task[name] or "0", "minutes")
            except _Wrong:
                raise _Wrong(f'when "{task["text"]}" {about} needs a number of minutes') from None
        if 0 < found["again"] < AGAIN_LEAST:
            raise _Wrong(f'"{task["text"]}" can be told of again after 1 minute at the soonest')
        return found

    def _done_by_stored(self, task: Typed, was: Mapping[str, Any] | None, shown: Typed) -> dict[str, Any]:
        """What ticks off a task by itself, as it's stored."""
        if task["by"] == BY_HAND:
            return {"by": None, "to": None, "side": "above"}
        about = self.waited(task["by"])
        if was is not None and all(task[name] == shown[name] for name in ("by", "to")):
            to = was.get("to")
        elif about.on_off:
            to = task["to"] != "off"
        else:
            try:
                to = about.number(task["to"])
            except _Wrong:
                raise _Wrong(f'"{task["text"]}" needs the number it\'s done at') from None
        by = self.others[int(task["by"])].id if about is not self.shown else ""
        return {"by": by, "to": to, "side": "above" if about.on_off else task["side"]}

    def waited(self, by: str) -> Shown:
        """How the value is shown that a step waits for, which its row has as ``by``."""
        return self.others[int(by)].shown if by.isdecimal() and int(by) < len(self.others) else self.shown

    def _waits_stored(self, row: Typed, before: Mapping[str, Any] | None, kept: Callable[..., bool]) -> dict[str, Any]:
        """What a step waits for that's measured, and how."""
        own = row["by"] == ""
        # A step without a value has nothing to be at. Where that's all it could wait for, what its fields said goes
        # with it: they aren't shown then
        if row["counts"] != "near" or (own and row["does"] not in ("stay", "line") and len(self.waited_for) < 2):
            return {"counts": "always", "by": "", "side": "near", "near": None, "within": 0.0}
        if own and row["does"] not in ("stay", "line"):
            raise _Wrong("it waits for the program's own value, and has none")
        shown = self.waited(row["by"])
        found: dict[str, Any] = {"counts": "near", "near": None, "within": 0.0}
        # One that the program doesn't have is said by the check of the whole
        found["by"] = self.others[int(row["by"])].id if shown is not self.shown else row["by"]
        found["side"] = "near" if shown.on_off else row["side"]
        if not shown.on_off:
            same = before is not None and kept("near", "by")
            found["near"] = before.get("near") if before and same else shown.distance_number(row["near"])
        if row["within"]:
            same = before is not None and kept("within", "within_unit")
            typed = row["within"], row["within_unit"]
            found["within"] = before.get("within") if before and same else length_stored(*typed)
        return found

    def _others_stored(
        self, row: Typed, before: Mapping[str, Any] | None, kept: Callable[..., bool]
    ) -> dict[str, float | bool]:
        """What a step has of the program's other values, without those that it gives nothing of."""
        had = (before or {}).get("others") or {}
        found = {
            one.id: had.get(one.id) if kept(f"other{index}") else one.number(row.get(f"other{index}", ""))
            for index, one in enumerate(self.others)
        }
        return {id: value for id, value in found.items() if value is not None}

    def _tasks_stored(self, row: Typed, before: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        saved = {str(task.get("id")): task for task in _tasks(before or {})}
        found = []
        for _, task in tasks_typed(row):
            if not task["text"] and task["after"] in ("", "0"):
                # Nothing was typed in it, or it was emptied
                continue
            was = saved.get(task["id"])
            shown = self.task_typed(was) if was is not None else {}
            if was is not None and all(task[name] == shown[name] for name in ("after", "after_unit")):
                after = was.get("after") or 0.0
            else:
                try:
                    after = length_stored(task["after"] or "0", task["after_unit"])
                except _Wrong:
                    raise _Wrong(f'when "{task["text"]}" comes needs a length of time') from None
            found.append(
                {
                    "id": task["id"] or new_id(),
                    "text": task["text"],
                    "after": after,
                    "of": task["of"],
                    "waits": task["waits"] == WAITS,
                    "ends": task["waits"] == ENDS,
                }
                | self._reminders_stored(task, was, shown)
                | self._done_by_stored(task, was, shown)
            )
        return found

    def words(self, rows: Sequence[Typed]) -> list[str]:
        """What the steps wait for, what's to do in them and how long they can take, in words, as they're typed.
        Nothing for one that can't be read: what's wrong with it is said."""
        found = []
        for row in rows if self.steps else ():
            try:
                found.append("" if self.is_empty(row) else self._words(row))
            except _Wrong:
                found.append("")
        return found

    def _words(self, row: Typed) -> str:
        return conditions(self.stored(row), self.shown, self.others, self.near)

    def new(self, before: Typed | None) -> Typed:
        """An empty row to fill in, after another: the day it's on and what's likely to be next are filled in."""
        empty = self.typed({"value": None}) | {"id": "", "like": "", "length": "", "length_unit": "minutes"}
        empty |= {"time": "", "after": "", "after_unit": "minutes"}
        empty["does"] = "on" if self.shown.on_off else "stay"
        if before is not None:
            for name in ("weekday", "month", "day", "after_unit", "length_unit", "counts", "by", "side"):
                empty[name] = before.get(name, empty.get(name, ""))
            if before["does"] == "on":
                empty["does"] = "off"
            if self.others:
                # The same values, to be filled in
                empty |= {f"gives{index}": "1" for index in gives(before, self.others)}
                empty["does"] = "nothing" if before["does"] == "nothing" else empty["does"]
        return empty

    def read(self, form: FormData) -> list[Typed]:
        """The rows a form has, in its order, without those nothing was typed in."""
        found: dict[int, Typed] = {}
        for key, typed in form.multi_items():
            match = _ROW.fullmatch(key)
            if match and isinstance(typed, str):
                found.setdefault(int(match[1]), {})[match[2]] = typed.strip()
        empty = self.new(None)
        return [empty | row for _, row in sorted(found.items())]

    @staticmethod
    def is_empty(row: Typed) -> bool:
        """A new row that nothing was typed in."""
        names = ("id", "name", "value", "length", "time", "at", "after", "schedule")
        return not any(row.get(name) for name in names) and not any(
            typed
            for key, typed in row.items()
            if (key.startswith("task") and key.endswith("_text")) or key.removeprefix("other").isdecimal()
        )

    def stored(self, row: Typed) -> dict[str, Any]:
        """A typed row as it's stored. Raises _Wrong for what can't be read."""
        # A copy is as the one it was made of was shown
        before = self.saved.get(row["id"] or row["like"])
        was = self.typed(before) if before is not None else {}

        def kept(*names: str) -> bool:
            """Whether these are as they were shown. What's stored for them then stays: a value has digits
            that aren't shown, and a time can have a part of a second."""
            return before is not None and all(row.get(name, "") == was.get(name, "") for name in names)

        found: dict[str, Any] = {"id": row["id"]} if row["id"] else {}
        does = row["does"]
        # A number that's as it was shown stays, also when only what it does was changed
        numbers = ("stay", "line")
        if kept("does", "value") or (does in numbers and was.get("does") in numbers and kept("value")):
            assert before is not None
            found["value"] = before.get("value")
        elif does in ("on", "off"):
            found["value"] = does == "on"
        elif does in ("nothing", "follow"):
            found["value"] = None
        elif not row["value"]:
            raise _Wrong('it needs a value, or to say "nothing from here"')
        else:
            found["value"] = self.shown.number(row["value"])
        how = does if does in ("line", "follow") else "stay"
        if self.steps:
            if kept("length", "length_unit"):
                assert before is not None
                found |= {name: before[name] for name in ("length", "counted") if name in before}
            elif not row["length"]:
                raise _Wrong("it needs a length of time")
            else:
                in_days = row["length_unit"] == "days"
                seconds = length_stored(row["length"], row["length_unit"])
                found["counted"] = "days" if in_days else "time"
                found["length"] = seconds / DAY if in_days else seconds
            schedule = row["schedule"] if does == "follow" else ""
            found |= {"name": row["name"], "does": how, "schedule": schedule, "ends": row["ends"]}
            found |= self._waits_stored(row, before, kept)
            found |= {"others": self._others_stored(row, before, kept), "tasks": self._tasks_stored(row, before)}
            found |= {"longest": 0.0, "then": row["then"], "attended": bool(row["attended"])}
            if row["longest"]:
                same = before is not None and kept("longest", "longest_unit")
                typed = row["longest"], row["longest_unit"]
                found["longest"] = before.get("longest") if before and same else length_stored(*typed)
            return found
        found["then"] = how
        if self.cycle == "once":
            if not row["at"]:
                raise _Wrong("it needs a date and time")
            found["at"] = before["at"] if before is not None and kept("at") else row["at"]
            return found
        if self.cycle == "every":
            if not row["after"]:
                raise _Wrong("it needs to say how long after the cycle begins it is")
            stored = (
                before["after"] if before is not None and kept("after", "after_unit") and "after" in before else None
            )
            found["after"] = length_stored(row["after"], row["after_unit"]) if stored is None else stored
            return found
        if not row["time"]:
            raise _Wrong("it needs a time of day")
        found["time"] = before["time"] if before is not None and kept("time") and "time" in before else row["time"]
        for name in {"week": ("weekday",), "month": ("day",), "year": ("month", "day")}.get(self.cycle, ()):
            try:
                found[name] = int(row[name])
            except ValueError:
                raise _Wrong("it needs a day") from None
        return found

    def all_stored(self, rows: list[Typed]) -> tuple[list[Typed], list[dict[str, Any]]]:
        """Every row that isn't empty, as typed and as stored. The points of a schedule are put in the order of
        the clock: it's no use to a person to be told that they aren't. Raises InvalidMethod, with the number the
        row has among those that were given."""
        kept, stored = [], []
        for number, row in enumerate(rows, start=1):
            if self.is_empty(row):
                continue
            kept.append(row)
            try:
                stored.append(self.stored(row))
            except _Wrong as error:
                raise InvalidMethod(f"{self.named} {number}: {error}", number) from None
        rows = kept
        if self.steps:
            return rows, stored
        given = [(str(index), {k: v for k, v in one.items() if k != "id"}) for index, one in enumerate(stored)]
        made = build(SCHEDULE, self.info.id, self.info.name, self.info.settings, given)
        assert isinstance(made, calculation.Schedule)
        order = calculation.in_order(made)
        return [rows[index] for index in order], [stored[index] for index in order]

    def placed(self, error: InvalidMethod, kept: list[Typed], rows: list[Typed]) -> InvalidMethod:
        """An error about one of the rows as they'd be saved, with the number that row has on the page."""
        if error.row is None or not 0 < error.row <= len(kept):
            return error
        number = next(at for at, row in enumerate(rows, start=1) if row is kept[error.row - 1])
        said = str(error)
        begins = f"{self.named} {error.row}"
        if said.startswith(begins):
            said = f"{self.named} {number}{said.removeprefix(begins)}"
        return InvalidMethod(said, number)

    def changed(self, rows: list[Typed], do: str, form: FormData) -> tuple[list[Typed], str]:
        """The rows after one of the table's buttons, and what to say when it couldn't be done."""
        what, _, which = do.partition(".")
        which, _, task = which.partition(".")
        at = int(which) if which.isdecimal() and len(which) < 7 else len(rows)
        rows = list(rows)
        if what == "add":
            rows.insert(at + 1, self.new(rows[min(at, len(rows) - 1)] if rows else None))
        elif what == "remove" and at < len(rows):
            del rows[at]
        elif what == "task" and at < len(rows):
            # One more thing to do in a step, in the unit its length is in
            number = max((number for number, _ in tasks_typed(rows[at])), default=-1) + 1
            empty = task_typed({}) | {"id": new_id(), "after": "", "after_unit": rows[at]["length_unit"]}
            rows[at] = rows[at] | {f"task{number}_{name}": typed for name, typed in empty.items()} | {"open": "1"}
        elif what == "untask" and at < len(rows) and task.isdecimal():
            rows[at] = {key: typed for key, typed in rows[at].items() if not key.startswith(f"task{task}_")}
        elif what in ("give", "drop") and at < len(rows):
            # One of the program's values, its own or another, to be in a step or not
            if task == "own":
                does = ("on" if self.shown.on_off else "stay") if what == "give" else "nothing"
                rows[at] = rows[at] | {"does": does, "value": "", "schedule": ""}
            elif task.isdecimal() and int(task) < len(self.others):
                given = "on" if what == "give" and self.others[int(task)].shown.on_off else ""
                rows[at] = rows[at] | {f"other{task}": given, f"gives{task}": "1" if what == "give" else ""}
        elif what in ("up", "down") and at < len(rows):
            to = at - 1 if what == "up" else at + 1
            if 0 <= to < len(rows):
                rows[at], rows[to] = rows[to], rows[at]
        elif what == "copy":
            day, to_days = _text(form, "copy_from"), {one for one in form.getlist("copy_to") if isinstance(one, str)}
            to_days -= {day}
            copied = [row for row in rows if row["weekday"] == day and not self.is_empty(row)]
            if not copied or day not in map(str, range(7)):
                return rows, "The day to copy has no points."
            if not to_days:
                return rows, "Choose the days to copy it to."
            rows = [row for row in rows if row["weekday"] not in to_days]
            for to_day in sorted(to_days & set(map(str, range(7)))):
                rows += [row | {"id": "", "like": row["id"] or row["like"], "weekday": to_day} for row in copied]
            first = int(self.info.settings.get("week_begins", 0))
            rows.sort(key=lambda row: ((int(row["weekday"] or 0) - first) % 7, row["time"]))
        return rows, ""

    def spans(self, rows: Sequence[Typed]) -> list[str]:
        """Which part of a program each step is, from its lengths: "day 15 to 42", or "to 1 h 30 min"."""
        if not self.steps:
            return []
        found, had = [], 0.0
        try:
            lengths = [0 if self.is_empty(row) else length_stored(row["length"], row["length_unit"]) for row in rows]
        except _Wrong:
            return [""] * len(rows)
        whole = bool(lengths) and all(row["length_unit"] == "days" or self.is_empty(row) for row in rows)
        for length in lengths:
            if whole and length:
                first, last = had / DAY + 1, (had + length) / DAY
                found.append(f"day {first:.0f} to {last:.0f}" if last > first else f"day {first:.0f}")
            else:
                found.append(f"to {lasts(had + length)}" if length else "")
            had += length
        return found


def _minutes(seconds: Any) -> str:
    """A time that's typed in minutes, and nothing for none."""
    return plain(round(float(seconds) / 60, 3)) if seconds else ""


def task_typed(task: Mapping[str, Any]) -> Typed:
    """Something to do in a step, as it's typed."""
    after, unit = length_typed(task.get("after") or 0)
    return {
        "id": str(task.get("id") or ""),
        "text": str(task.get("text") or ""),
        "after": after,
        "after_unit": unit,
        "of": str(task.get("of") or "begin"),
        "waits": WAITS if task.get("waits") else ENDS if task.get("ends") else GOES_ON,
        "heads_up": _minutes(task.get("heads_up")),
        "again": _minutes(task.get("again")),
        "by": BY_HAND,
        "side": "above",
        "to": "",
    }


def tasks_typed(row: Typed) -> list[tuple[int, Typed]]:
    """What's to do in a step as its row has it, each with the number its fields have."""
    found: dict[int, Typed] = {}
    for key, typed in row.items():
        if match := _TASK.fullmatch(key):
            found.setdefault(int(match[1]), {})[match[2]] = typed
    empty = task_typed({})
    return [(number, empty | task) for number, task in sorted(found.items())]


def _tasks(options: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """What's to do in a step as it's stored."""
    found = options.get("tasks")
    return [task for task in found if isinstance(task, Mapping)] if isinstance(found, list) else []


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _clock(stored: str) -> str:
    """A stored time, or date and time, as the browser's field takes it: seconds only where there are some."""
    text = stored.partition(".")[0]
    return text.removesuffix(":00") if text.count(":") == 2 else text


def _mark(info: MethodInfo, units: Units) -> str:
    """What the settings and the points or steps are, in short, as "settings.rows": a page that was loaded before
    they were changed says another. The unit the page shows is part of the first: it isn't always the one that's
    set (see Shown.of_method)."""
    shown = Shown.of_method(units, info).unit
    rows = [(row.id, sorted(row.options.items())) for row in info.rows]
    return ".".join(
        hashlib.sha256(repr(what).encode()).hexdigest()[:16] for what in ((sorted(info.settings.items()), shown), rows)
    )


def _settings_changed(info: MethodInfo, units: Units, form: FormData) -> bool:
    """Whether the settings aren't those the page was drawn with any more. The numbers typed on it can then be in
    another unit than the one that's set."""
    return _text(form, "mark").partition(".")[0] != _mark(info, units).partition(".")[0]


# Said when a change to a program would put something that runs in another step
MOVES = "It puts what uses it in another step, as listed on this page. Save again to do that."
CHANGED_ELSEWHERE = "Its settings were changed elsewhere since this page was loaded."


# A program's other values, as they're typed


def others_typed(info: MethodInfo, units: Units) -> list[Typed]:
    """The values that a program has beside its own, as the form of its settings shows them."""
    listed = info.settings.get("others") or []
    return [_other_typed(one, value.shown) for one, value in zip(listed, others_of(units, info), strict=True)]


def _other_typed(one: Mapping[str, Any], shown: Shown) -> Typed:
    values = ON_OFF if shown.on_off else f"{shown.kind}|{shown.unit}" if shown.kind else PLAIN
    return {
        "id": str(one.get("id") or ""),
        "name": str(one.get("name") or ""),
        "values": values,
        # What the numbers beside it are in, also when another is chosen
        "was": values,
        "near": shown.distance_text(one.get("near") or NEAR_AT_FIRST.get(shown.kind)),
        "lowest": shown.text(one.get("lowest")),
        "highest": shown.text(one.get("highest")),
    }


def _shown_as(units: Units, values: str) -> Shown:
    """How values are shown that are what was chosen in a list of them."""
    kind, _, unit = values.partition("|")
    if values in (ON_OFF, PLAIN, ""):
        return Shown.of(units, {"on_off": values == ON_OFF})
    return Shown.of(units, {"kind": kind, "unit": unit})


def others_sent(typed: Mapping[str, Any]) -> list[Typed]:
    """The other values that a form of a program's settings has, in its order."""
    found: dict[int, Typed] = {}
    for key, value in typed.items():
        if (match := _OTHER.fullmatch(key)) and isinstance(value, str):
            found.setdefault(int(match[1]), {})[match[2]] = value.strip()
    empty = dict.fromkeys(("id", "name", "values", "was", "near", "lowest", "highest"), "")
    return [empty | one for _, one in sorted(found.items())]


def _is_new_and_empty(one: Typed) -> bool:
    return not (one["id"] or one["name"])


def others_read(
    typed: Mapping[str, Any], units: Units, info: MethodInfo | None, errors: dict[str, str]
) -> list[dict[str, Any]]:
    """The other values that a form has, as they're stored. What's wrong with one goes in ``errors`` by its field."""
    saved = {one["id"]: one for one in (info.settings.get("others") or [])} if info is not None else {}
    before = {one["id"]: one for one in others_typed(info, units)} if info is not None else {}
    found = []
    for number, one in enumerate(others_sent(typed)):
        if _is_new_and_empty(one):
            continue
        if not one["name"]:
            errors[f"other.{number}.name"] = "It needs a name"
        its, was = _shown_as(units, one["values"]), before.get(one["id"], {})
        made: dict[str, Any] = {"id": one["id"], "name": one["name"], "on_off": its.on_off}
        made |= {"kind": its.kind, "unit": its.unit, "near": None, "lowest": None, "highest": None}
        # Numbers of another kind say nothing of this one
        beside = _shown_as(units, one["was"] or one["values"])
        if not its.on_off and (beside.on_off, beside.kind) == (its.on_off, its.kind):
            same = one["was"] == was.get("was")
            for name in ("near", "lowest", "highest"):
                if same and one[name] == was.get(name):
                    made[name] = saved[one["id"]].get(name)
                    continue
                try:
                    if name == "near":
                        made[name] = beside.distance_number(one[name])
                    elif one[name]:
                        made[name] = beside.number(one[name])
                except _Wrong as error:
                    errors[f"other.{number}.{name}"] = str(error).capitalize()
        found.append(made)
    return found


def others_changed(rows: list[Typed], do: str, units: Units) -> list[Typed]:
    """The other values after one of their buttons, or after another kind or unit was chosen for one."""
    what, _, which = do.partition(".")
    if what == "remove" and which.isdecimal():
        rows = [row for number, row in enumerate(rows) if number != int(which)]
    found = []
    for row in rows:
        its, was, now = row["values"], _shown_as(units, row["was"] or row["values"]), _shown_as(units, row["values"])
        if row["was"] != its:
            for name in ("near", "lowest", "highest"):
                try:
                    if (was.on_off, was.kind) != (now.on_off, now.kind) or now.on_off:
                        row[name] = now.distance_text(NEAR_AT_FIRST.get(now.kind)) if name == "near" else ""
                    elif name == "near":
                        row[name] = now.distance_text(was.distance_number(row[name]))
                    elif row[name]:
                        row[name] = now.text(was.number(row[name]))
                except (_Wrong, ArithmeticError):
                    # What was typed isn't a number: it's said when it's saved
                    pass
        found.append(row | {"was": its})
    if what == "add":
        found.append(others_sent({"other.0.values": ON_OFF})[0] | {"was": ON_OFF})
    return found


# The settings, as they're typed


def settings_typed(info: MethodInfo, shown: Shown) -> Typed:
    """A method's settings as its form shows them."""
    saved = info.settings
    zone = system_zone()

    def moment(name: str) -> str:
        try:
            return _clock(datetime.fromisoformat(str(saved[name])).astimezone(zone).replace(tzinfo=None).isoformat())
        except (KeyError, ValueError, OverflowError):
            return ""

    length, length_unit = length_typed(saved.get("length") or 0)
    lasts, lasts_unit = length_typed(saved.get("lasts") or 0)
    end_value = saved.get("end_value")
    typed = {
        "name": info.name,
        "values": ON_OFF if shown.on_off else f"{shown.kind}|{shown.unit}" if shown.kind else PLAIN,
        "difference": "1" if saved.get("difference") else "",
        "lowest": shown.text(saved.get("lowest")),
        "highest": shown.text(saved.get("highest")),
        "cycle": str(saved.get("cycle", "")),
        "length": length if saved.get("length") else "",
        "length_unit": length_unit,
        "start": moment("start"),
        "week_begins": str(saved.get("week_begins", 0)),
        "repeat": str(saved.get("repeat", "")),
        "times": str(saved.get("times", 1)),
        "lasts": lasts if saved.get("lasts") else "",
        "lasts_unit": lasts_unit,
        "until": moment("until"),
        "near": shown.distance_text(saved.get("near") or NEAR_AT_FIRST.get(shown.kind)),
        "away": str(saved.get("away") or "wait"),
        "end": str(saved.get("end", "")),
        "end_value": ("on" if end_value else "off") if isinstance(end_value, bool) else shown.text(end_value),
        "shape": "points",
    }
    shape = saved.get("shape")
    if isinstance(shape, Mapping):
        typed |= {"shape": str(shape.get("type", ""))} | _shape_typed(shape, shown, typed["cycle"])
    return typed


def _shape_typed(shape: Mapping[str, Any], shown: Shown, cycle: str) -> Typed:
    try:
        if shape["type"] == "sine":
            size, waves = abs(shape["amplitude"]), shape["frequency"]
            peak = 0.0
            if waves:
                # Where in the cycle it's first at its highest. One that's upside down is half a wave on.
                angle = shape["shift_angle"] + (90 if shape["amplitude"] >= 0 else 270) / waves
                peak = angle % abs(360 / waves) / 360
            minutes = peak * 1440
            is_time = cycle == "day" and math.isclose(minutes, round(minutes), abs_tol=1e-6)
            clock = divmod(round(minutes) % 1440, 60)
            return {
                "sine.lowest": shown.text(shape["shift_y"] - size),
                "sine.highest": shown.text(shape["shift_y"] + size),
                "sine.waves": plain(waves),
                "sine.peak": f"{clock[0]:02d}:{clock[1]:02d}" if is_time else f"{plain(round(peak * 100, 4))} %",
            }
        return {f"bezier.{name}": shown.text(shape[name]) if name[0] == "y" else plain(shape[name]) for name in BEZIER}
    except (KeyError, TypeError, ValueError):
        return {}


def _shape_stored(kind: str, form: Typed, shown: Shown, errors: dict[str, str]) -> dict[str, Any] | None:
    numbers: dict[str, float] = {}
    for name in SINE if kind == "sine" else BEZIER:
        typed = form.get(f"{kind}.{name}", "")
        try:
            if name in ("lowest", "highest") or name[0] == "y":
                numbers[name] = shown.number(typed)
            elif name == "peak":
                numbers[name] = _peak(typed, form.get("cycle", ""))
            else:
                numbers[name] = _number(typed)
        except _Wrong as error:
            errors[f"{kind}.{name}"] = str(error).capitalize()
        except ValueError:
            errors[f"{kind}.{name}"] = "A number is needed"
    if errors:
        return None
    if kind == "bezier":
        return {"type": "bezier"} | numbers
    lowest, highest, waves = numbers["lowest"], numbers["highest"], numbers["waves"]
    if highest < lowest:
        errors["sine.highest"] = "The highest is above the lowest"
    if waves <= 0:
        errors["sine.waves"] = "At least part of a wave: more than 0"
    if errors:
        return None
    angle = (numbers["peak"] * 360 - 90 / waves) % (360 / waves)
    return {
        "type": "sine",
        "amplitude": (highest - lowest) / 2,
        "frequency": waves,
        "shift_angle": float(f"{angle:.12g}"),
        "shift_y": (highest + lowest) / 2,
    }


def _peak(typed: str, cycle: str) -> float:
    """Where in the cycle a wave is highest, 0 to 1: typed as a time of day in a cycle of a day, or as how far
    through it is. A number by itself could be either, so it's asked for again."""
    in_day = cycle == "day"
    try:
        if in_day and ":" in typed:
            at = time.fromisoformat(typed.zfill(5))
            return (at.hour * 3600 + at.minute * 60 + at.second) / DAY
        if typed.endswith("%"):
            return _number(typed.removesuffix("%").strip()) / 100
    except ValueError:
        pass
    part = "how far through the cycle it is, such as 25 %, is needed"
    raise _Wrong(f"a time of day such as 14:00, or {part}" if in_day else part)


def settings_read(
    form: FormData, units: Units, info: MethodInfo | None, type: str
) -> tuple[Typed, dict[str, Any], dict[str, str]]:
    """The settings a form has: as they were typed, as they're stored, and what's wrong, by the field.

    Only what counts for what was chosen is read: the length of a cycle isn't looked at for one of a day.

    :param info: the method as it's saved, or None for a new one
    """
    typed = {key: value.strip() for key, value in form.items() if isinstance(value, str) and not _ROW.fullmatch(key)}
    typed.setdefault("difference", "")
    errors: dict[str, str] = {}
    found: dict[str, Any] = {}
    was = Shown.of_method(units, info) if info is not None else None
    before = settings_typed(info, was) if info is not None and was is not None else {}

    def kept(*names: str) -> bool:
        return info is not None and all(typed.get(name, "") == before.get(name) for name in names)

    values = typed.get("values", "")
    if values:
        kind, _, unit = values.partition("|")
        numbers = values not in (ON_OFF, PLAIN)
        found["on_off"] = values == ON_OFF
        found["kind"], found["unit"] = (kind, unit) if numbers else ("", "")
        found["difference"] = numbers and bool(typed["difference"])
    new = Shown.of(units, {**(info.settings if info is not None else {}), **found})
    same = was is not None and (was.on_off, was.kind, was.difference) == (new.on_off, new.kind, new.difference)
    # The unit beside a field is the one the page was drawn with, also when another is chosen on it
    shown = was if same and was is not None else new

    def number(name: str) -> float | bool | None:
        text = typed.get(name, "")
        if shown.on_off:
            if text not in ("on", "off"):
                raise _Wrong("on or off is needed")
            return text == "on"
        return shown.number(text)

    def moment(name: str) -> str | None:
        if not typed.get(name):
            return None
        try:
            return datetime.fromisoformat(typed[name]).replace(tzinfo=system_zone()).isoformat()
        except ValueError:
            errors[name] = "A date and time is needed"
            return None

    for name in ("lowest", "highest"):
        if name not in typed or (same and kept(name)):
            continue
        try:
            found[name] = shown.number(typed[name]) if typed[name] and not new.on_off else None
        except _Wrong:
            errors[name] = "A number is needed, or nothing"

    def length(name: str) -> None:
        if kept(name, f"{name}_unit"):
            return
        try:
            found[name] = length_stored(typed.get(name, ""), typed.get(f"{name}_unit", ""))
        except _Wrong as error:
            errors[name] = str(error).capitalize()

    if type == SCHEDULE:
        cycle = found["cycle"] = typed.get("cycle") or "day"
        if cycle == "week" and typed.get("week_begins", "").isdecimal():
            found["week_begins"] = int(typed["week_begins"])
        if cycle == "every":
            length("length")
            if "start" in typed and not kept("start"):
                found["start"] = moment("start")
        shape = typed.get("shape", "")
        # What runs once and what's on and off have no shape, and its field isn't shown for them
        if shape == "points" or cycle == "once" or new.on_off:
            found["shape"] = None
        elif shape in ("sine", "bezier"):
            names = [f"{shape}.{name}" for name in (SINE if shape == "sine" else BEZIER)]
            if not (same and kept("shape", "cycle", *names)):
                found["shape"] = _shape_stored(shape, typed, shown, errors)
    else:
        repeat = found["repeat"] = typed.get("repeat") or "once"
        if repeat == "times" and not kept("times"):
            text = typed.get("times", "")
            if text.isdecimal() and 0 < len(text) < 10:
                found["times"] = int(text)
            else:
                errors["times"] = "A whole number is needed, at least 1"
        elif repeat == "for":
            length("lasts")
        elif repeat == "until" and not kept("until"):
            found["until"] = moment("until")
        if typed.get("away"):
            found["away"] = typed["away"]
        if "others" in typed:
            found["others"] = others_read(typed, units, info, errors)
        if not same:
            # What was close enough for another kind of values says nothing of these
            found["near"] = None
        elif "near" in typed and not kept("near"):
            try:
                found["near"] = shown.distance_number(typed["near"])
            except _Wrong as error:
                errors["near"] = str(error).capitalize()
    if typed.get("end") and (type == PROGRAM or found.get("cycle") == "once"):
        found["end"] = typed["end"]
        if typed["end"] == "value" and not (same and kept("end_value")):
            try:
                found["end_value"] = number("end_value")
            except _Wrong as error:
                errors["end_value"] = str(error).capitalize()
    return typed, found, errors


# What a page shows of a method


@dataclass(frozen=True)
class User:
    """Something that uses a method, with where to look at it."""

    name: str
    what: str
    where: str
    href: str
    enabled: bool | None = None
    # Where it stands in a program, in words, and the run it's read by, with whether it's elsewhere than that
    stands: str = ""
    run: str = ""
    run_href: str = ""
    apart: bool = False
    # The measurement it holds, when the run it goes by waits for another
    measures: str = ""


@dataclass(frozen=True)
class Line:
    """A method in the list."""

    info: MethodInfo
    values: str
    summary: str
    users: int
    drawing: Drawing


@dataclass(frozen=True)
class Reader:
    """A method that's read by a run, on the run's page."""

    user: User
    method: str
    method_href: str
    drawing: Drawing


@dataclass(frozen=True)
class Run:
    """Where a run is in its program, and what goes by it."""

    method: str
    method_href: str
    stands: str
    drawing: Drawing
    readers: list[Reader]
    # It waits until the system's clock is right: before that it can't be said where it is
    waits: bool = False
    # What's to do in it and what can be set, and where that's sent. None: nobody knows where it is
    to_do: "ShownProgram | None" = None
    sent_to: str = ""

    @property
    def done_at(self) -> str:
        return f"{self.sent_to}/done"

    @property
    def set_at(self) -> str:
        return f"{self.sent_to}/set"


@dataclass(frozen=True)
class Moved:
    """What a change to a program does to where something is in it."""

    name: str
    now: str
    then: str
    # It's in another step after it, or finished, so Actions run and values change at once
    jumps: bool
    key: str


@dataclass
class Page:
    """What a method's own page shows of its table, as saved or as typed."""

    rows: list[Typed]
    drawing: Drawing
    # Which row something's wrong with, counted from 1, and what
    problem: str = ""
    wrong_row: int | None = None
    unsaved: bool = False
    span: str = ""
    spans: list[str] = field(default_factory=list)
    # What each step waits for, what's to do in it and the rest, in words
    words: list[str] = field(default_factory=list)
    # What uses the program and would be elsewhere in it with what's typed
    moved: list[Moved] = field(default_factory=list)

    @property
    def seen(self) -> str:
        return seen_of(self.moved)

    @staticmethod
    def waited(row: Typed, shown: Shown, others: Sequence[OtherValue]) -> tuple[Shown, str]:
        """How the value is shown that a step waits for, and what's close enough to it where the step doesn't say."""
        by = row.get("by", "")
        one = others[int(by)] if by.isdecimal() and int(by) < len(others) else None
        return (one.shown, one.near) if one is not None else (shown, "")

    @staticmethod
    def gives(
        row: Typed, others: Sequence[OtherValue]
    ) -> tuple[list[tuple[int, OtherValue]], list[tuple[int, OtherValue]]]:
        """The values that a step has a field for, each with its number, and those it can have as well."""
        has, each = gives(row, others), list(enumerate(others))
        return [one for one in each if one[0] in has], [one for one in each if one[0] not in has]

    @staticmethod
    def tasks(row: Typed) -> list[tuple[int, Typed]]:
        return tasks_typed(row)

    @staticmethod
    def done_by(shown: Shown, others: Sequence[OtherValue]) -> list[tuple[str, str]]:
        return done_by(shown, others)


def seen_of(moved: Sequence[Moved]) -> str:
    """What stands for what a change moves to another step: sent with the form by whoever saw it on the page."""
    return ",".join(sorted(one.key for one in moved if one.jumps))


def moved_by(changes: Sequence[tuple[Standing, Standing]]) -> list[Moved]:
    """What would be elsewhere in a program, or on another day of it, from where each stands now and would."""
    found = []
    for was, then in changes:
        before, after = was.answer.stands, then.answer.stands
        if before is None or (after is None and then.answer.what is not calculation.Is.NO_VALUE):
            # It isn't in it yet
            continue
        jumps = after is None or (before.step, before.finished) != (after.step, after.finished)
        words = says(was.answer), says(then.answer)
        if jumps or words[0] != words[1]:
            where = "nowhere" if after is None else "over" if after.finished else after.step
            found.append(Moved(was.device_name, *words, jumps, f"{was.device_id}.{was.option}.{where}"))
    return found


def run_of(site: Site, run: DeviceInfo, waits: bool = False, kept: Mapping[str, Any] | None = None) -> Run | None:
    """Where a run is, and what goes by it, each with its method's line along the run's program. None for one
    that has no program.

    :param waits: it waits until the system's clock is right
    :param kept: what the daemon keeps of its place, which is newer than what's saved
    """
    # Imported here: it uses this module's parts
    from mycodo.web import programs

    every, found = site.methods.every(), []
    infos = {info.id: info for info in site.methods.all()}
    info = infos.get((run.options.get(RUN_PROGRAM) or {}).get("method", ""))
    if info is None:
        return None
    program, now = every.get(info.id), datetime.now(system_zone())
    stood = None if waits else site.places.run_now(run.id, kept)
    stand, picture = stood.standing if stood is not None else None, Drawing()
    if isinstance(program, calculation.Program) and not info.fault:
        places = [(stand.along, "now")] if stand is not None and stand.along is not None else []
        shown = Shown.of_method(site.registry.units, info)
        picture = drawing.draw(program, all_held(program, every), now, shown.values, places=places)
    for one in site.places.readers(run.id):
        method = every.get(one.method_id)
        drawn = Drawing()
        if method is not None and isinstance(program, calculation.Program):
            drawn = drawing.draw_along(method, all_held(method, every), program, now)
        try:
            device = site.devices.get(one.device_id)
        except NotFound:
            continue
        user = _device_user(device, device, one.option, site.registry.find(device.kind, device.module))
        if not waits:
            goal = goal_of(site.registry.units, infos[one.method_id], one.answer) if one.method_id in infos else ""
            user = dataclasses.replace(user, **_standing(one, isinstance(method, calculation.Program), goal))
            if isinstance(program, calculation.Program):
                user = dataclasses.replace(user, measures=_measures_another(site, device, one.option, run, program))
        name = infos[one.method_id].name if one.method_id in infos else ""
        found.append(Reader(user, name, f"{PATH}/{one.method_id}", drawn))
    stands = says(stand.answer, goal_of(site.registry.units, info, stand.answer)) if stand is not None else ""
    to_do = programs.shown(site.registry.units, stood, info) if stood is not None and stand is not None else None
    return Run(info.name, f"{PATH}/{info.id}", stands, picture, found, waits, to_do, f"/functions/{run.id}/run")


def _measures_another(site: Site, reader: DeviceInfo, path: str, run: DeviceInfo, program: calculation.Program) -> str:
    """The measurement that something holds to a program's value, when the run waits for another one to be at it: that
    can be meant, and can be a mistake."""
    module = site.registry.find(reader.kind, reader.module)
    declared = next((one for one in (module.options if module is not None else []) if one["id"] == path), {})
    its = (reader.options.get(str(declared.get("values_of", ""))) or {}).get("measurement")
    which = value_of(module.options, reader.options, path) if module is not None else ""
    if not any(calculation.counts_near(step) and step.by == which for step in program.steps):
        return ""
    waits_by = {str(one.get("value")): one.get("measurement") for one in run.options.get("others") or []}
    runs = ((waits_by.get(which) if which else run.options.get("measurement")) or {}).get("measurement")
    if not its or not runs or its == runs:
        return ""
    picks = device_picks(site.registry.units, site.devices.all())
    return next((pick.label for pick in picks.measurements if pick.id == its), "another measurement")


def goal_of(units: Units, info: MethodInfo, answer: calculation.Answer) -> str:
    """The value that's to be measured in the step something is in, for one that waits for that. On and off are said
    in words of their own."""
    stands = answer.stands
    if stands is None or not stands.near:
        return ""
    if stands.by:
        other = next((one for one in others_of(units, info) if one.id == stands.by), None)
        return other.shown.values.text(stands.to) if other is not None and _is_number(stands.to) else ""
    return Shown.of_method(units, info).values.text(answer.value) if answer.value is not None else ""


def _standing(one: Standing, steps: bool, goal: str = "") -> dict[str, Any]:
    """What a page says of where something is. Of what follows a schedule there's no step to say.

    :param goal: as ``goal_of()`` says it
    """
    waits = one.answer.what is calculation.Is.NOT_STARTED
    return {
        "stands": says(one.answer, goal) if steps or waits else "",
        "run": one.run_name,
        "run_href": f"/functions/{one.run_id}" if one.run_id else "",
        "apart": one.apart,
    }


def summary_of(info: MethodInfo) -> str:
    """How a method goes, in a few words."""
    saved, count = info.settings, len(info.rows)
    if info.type == SCHEDULE:
        cycle = str(saved.get("cycle", ""))
        how = {"every": f"Every {lasts(saved.get('length') or 0)}", "once": "Once"}.get(cycle, CYCLES.get(cycle, cycle))
        shape = saved.get("shape")
        if shape:
            return f"{how}, {'a sine wave' if shape.get('type') == 'sine' else 'a Bezier curve'}"
        return f"{how}, {count} point{'' if count == 1 else 's'}"
    seconds = sum(
        (row.options.get("length") or 0) * (DAY if row.options.get("counted") == "days" else 1) for row in info.rows
    )
    longer = any(
        row.options.get("ends") == "user"
        or row.options.get("counts") == "near"
        or any(task.get("waits") for task in row.options.get("tasks") or ())
        for row in info.rows
    )
    how = f"{count} step{'' if count == 1 else 's'}"
    if seconds or not longer:
        how += f", {'at least ' if longer else ''}{lasts(seconds)}"
    repeat = str(saved.get("repeat", "once"))
    more = {
        "times": f"{saved.get('times')} times",
        "for": f"repeated for {lasts(saved.get('lasts') or 0)}",
        "until": "repeated until a date",
        "forever": "repeated until it's stopped",
    }.get(repeat, "")
    others = len(saved.get("others") or [])
    beside = f"with {others} more value{'' if others == 1 else 's'}" if others else ""
    return ", ".join(part for part in (how, more, beside) if part)


def label_of(units: Units, info: MethodInfo) -> str:
    """A method in a list to pick from."""
    return f"{info.name} · {info.type} · {Shown.of(units, info.settings).words}"


def note_of(info: MethodInfo, every: Mapping[str, calculation.Method]) -> str:
    """What to say of a method where it's picked: what's wrong with it, or from when it counts."""
    if info.fault:
        return f"It can't be used as it is: {info.fault}"
    method = every.get(info.id)
    if method is None or not calculation.counts_from_start(method, every):
        return ""
    itself = info.type == PROGRAM or (info.settings.get("cycle") == "every" and not info.settings.get("start"))
    what = "It" if itself else "What's laid over it"
    return f"{what} begins when this is activated with it, and goes on after a restart. Start over begins it again."


def small_drawing(site: Site, method_id: str, every: Mapping[str, calculation.Method] | None = None) -> Drawing:
    """A method's line, for beside its name. Nothing for one that can't be drawn."""
    every = site.methods.every() if every is None else every
    method = every.get(method_id)
    if method is None:
        return Drawing()
    try:
        calculation.check(method)
        calculation.check_laid(method, every)
    except calculation.MethodError as error:
        return Drawing(problem=str(error))
    return drawing.draw_small(method, all_held(method, every), datetime.now(system_zone()))


def value_picks(site: Site) -> dict[str, list[forms.Pick]]:
    """By the ID of each program that has other values beside its own: these, for an option that names one."""
    found = {info.id: others_picks(site.registry.units, info) for info in site.methods.all()}
    return {id: picks for id, picks in found.items() if picks}


def others_picks(units: Units, info: MethodInfo) -> list[forms.Pick]:
    """The values one program has beside its own, for an option that names one."""
    return [
        forms.Pick(
            one.id,
            f"{one.name} · {one.shown.words}",
            type=ON_OFF if one.shown.on_off else "number",
            kind=one.shown.kind,
        )
        for one in others_of(units, info)
    ]


def conditions(
    step: Mapping[str, Any], shown: Shown, others: Sequence[OtherValue], near: str
) -> str:
    """What a step has beside its length and its values, in words: what it waits for, what's to do in it, the
    longest it can take, and whether somebody should be there.

    :param near: what's close enough to the program's own value for a step that doesn't say
    """
    said = []
    if step.get("counts") == "near":
        by, side = str(step.get("by") or ""), str(step.get("side") or "near")
        other = next((one for one in others if one.id == by), None)
        its, to = (other.shown, (step.get("others") or {}).get(by)) if other else (shown, step.get("value"))
        name = f'"{other.name}"' if other else "the measurement"
        close = its.distance_text(step.get("near")) or (other.near if other else near)
        within = f"within {close} {its.distance.said} of" if its.distance is not None and close else "at"
        if to is None:
            where = "there"
        elif its.on_off:
            where = its.values.text(to)
        elif step.get("does") == "line" and other is None:
            where = f"{within} its line"
        elif side == "near":
            where = f"{within} {its.values.text(to)}"
        else:
            where = f"at {its.values.text(to)} or {'more' if side == 'above' else 'less'}"
        waits = f"Its time counts while {name} is {where}" if step.get("length") else f"Until {name} is {where}"
        said.append(waits + (f", which should take {lasts(step['within'])} at most" if step.get("within") else ""))
    tasks = [task for task in step.get("tasks") or () if task.get("text")]
    for begins, those in (
        ("Waits until it's done: ", [task for task in tasks if task.get("waits")]),
        ("Over once it's done: ", [task for task in tasks if task.get("ends")]),
        ("To do: ", [task for task in tasks if not task.get("waits") and not task.get("ends")]),
    ):
        if those:
            said.append(begins + named([str(task["text"]) for task in those]))
    if step.get("longest"):
        then = "the next step begins" if step.get("then") == "next" else "it stops there"
        said.append(f"At most {lasts(step['longest'])}, then {then}")
    if step.get("attended"):
        said.append("Somebody should be there")
    return ". ".join(said) + ("." if said else "")


@dataclass(frozen=True)
class StepInWords:
    """A step of a program for reading: where it's looked over before it's there."""

    name: str
    # How long, and what it waits for
    how: str
    # What it gives, each by its name
    gives: list[tuple[str, str]]
    tasks: list[str]


def steps_in_words(units: Units, info: MethodInfo) -> list[StepInWords]:
    """The steps of a program. Nothing for a schedule: its line says it."""
    if info.type != PROGRAM:
        return []
    shown, others, found = Shown.of_method(units, info), others_of(units, info), []
    for index, row in enumerate(info.rows):
        step = row.options
        days, length = step.get("counted") == "days", float(step.get("length") or 0)
        how = [lasts(length * (DAY if days else 1))] if length else []
        by, side = str(step.get("by") or ""), str(step.get("side") or "near")
        waited = next((one for one in others if one.id == by), None)
        to = (step.get("others") or {}).get(by) if by else step.get("value")
        if step.get("counts") == "near":
            values = waited.shown.values if waited is not None else shown.values
            goal = values.text(to) if to is not None else "it's there"
            if waited is not None:
                goal = f"{waited.name} {goal}"
            goal += {"above": " or more", "below": " or less"}.get(side, "")
            how = [f"{how[0]} at {goal}" if how else f"until {goal}"]
        then, ends = "then " if how else "", any(task.get("ends") for task in step.get("tasks") or ())
        if any(task.get("waits") for task in step.get("tasks") or ()):
            how.append(f"{then}until what's to do is done")
        elif step.get("ends") == "user":
            how.append(f"{then}until one of these is done" if ends else f'{then}until you press "Next step"')
        elif ends:
            how.append("or until one of these is done")
        if step.get("longest"):
            how.append(f"{lasts(step['longest'])} at most")
        gives = [("", shown.values.text(step["value"]))] if step.get("value") is not None else []
        gives += [
            (one.name, one.shown.values.text(value))
            for one in others
            if (value := (step.get("others") or {}).get(one.id)) is not None
        ]
        tasks = [str(task.get("text")) for task in step.get("tasks") or () if task.get("text")]
        found.append(StepInWords(step.get("name") or f"Step {index + 1}", ", ".join(how), gives, tasks))
    return found


def method_picks(site: Site) -> tuple[list[forms.Pick], Callable[[str], Markup]]:
    """The methods an option can choose from, and what draws one."""
    units, every = site.registry.units, site.methods.every()
    listed = [
        forms.Pick(info.id, label_of(units, info), kind=info.type, note=note_of(info, every))
        for info in site.methods.all()
    ]
    return listed, lambda method_id: small_drawing(site, method_id, every).svg


def add_pages(app: FastAPI, site: Site) -> None:
    methods, units = site.methods, site.registry.units

    def context(login: LoginInfo, **more: Any) -> dict[str, Any]:
        return {"active": "methods", "may_edit": login.user.may(Permission.EDIT_SETTINGS)} | more

    def find(method_id: str) -> MethodInfo:
        try:
            return methods.get(method_id)
        except NotFound as error:
            raise site.refused(str(error), 404) from None

    async def sent(request: Request) -> tuple[LoginInfo, FormData]:
        """A form of someone who may change methods."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form(max_fields=MOST_FIELDS)
        site.checked(request, login, _text(form, "csrf"))
        return login, form

    def value_choices(only: str = "") -> list[tuple[str, list[tuple[str, str]]]]:
        """Every kind of measurement, or only one, with the units its values can be typed in."""
        found = []
        listed = [one for one in units.kinds.values() if only in ("", one.key)]
        for kind in sorted(listed, key=lambda one: one.name.lower()):
            offered = []
            # The kind's own first, which is the one its sensors report
            for unit in sorted(methods.units_for(kind.key), key=lambda one: one != kind.units[0]):
                one = units.unit(unit)
                offered.append((f"{kind.key}|{unit}", f"{kind.name}, {one.symbol or one.name}"))
            found.append((kind.name, offered))
        return found

    def users_of(method_id: str) -> list[User]:
        """What uses a method, one line each, a Function's option by the name it has on its page."""
        found, info = [], methods.get(method_id)
        stand = {(one.device_id, one.option): one for one in site.places.of_method(method_id)}
        for use in methods.used_by(method_id):
            try:
                if use.owner_kind == "method":
                    other = methods.get(use.owner_id)
                    found.append(User(use.owner_name, other.type.capitalize(), use.option, f"{PATH}/{use.owner_id}"))
                    continue
                device = site.devices.get(use.owner_id)
                top = site.devices.get(device.parent_id) if device.parent_id else device
            except NotFound:
                # Deleted since
                continue
            user = _device_user(device, top, use.option, site.registry.find(device.kind, device.module))
            one = stand.get((device.id, _by_its_id(device, use.option)))
            if one is not None:
                user = dataclasses.replace(user, **_standing(one, True, goal_of(units, info, one.answer)))
            found.append(user)
        return found

    def drawn(
        method: calculation.Method,
        held: Mapping[str, calculation.Method],
        shown: Shown,
        span: str,
        stand: Sequence[Standing] = (),
    ) -> Drawing:
        places = [(one.along, one.device_name) for one in stand if one.along is not None]
        return drawing.draw(method, held, datetime.now(system_zone()), shown.values, span, places=places)

    def table_of(info: MethodInfo, shown: Shown) -> Table:
        return Table(info, shown, others_of(units, info))

    def page_of(info: MethodInfo, shown: Shown, span: str) -> Page:
        """The table and the drawing as they're saved."""
        table = table_of(info, shown)
        rows = table.rows()
        try:
            method, held = methods.built(info.id)
            stand = site.places.of_method(info.id)
            picture = Drawing() if info.fault else drawn(method, held, shown, span, stand)
        except InvalidMethod:
            picture = Drawing()
        return Page(rows, picture, span=span, spans=table.spans(rows), words=table.words(rows))

    def opened(page: Page, request: Request) -> Page:
        """The steps that were open when they were saved are open again."""
        for which in request.query_params.get("open", "").split("."):
            if which.isdecimal() and len(which) < 7 and int(which) < len(page.rows):
                page.rows[int(which)]["open"] = "1"
        return page

    def page_typed(info: MethodInfo, shown: Shown, rows: list[Typed], span: str) -> Page:
        """The table and the drawing as they'd be with these rows. Nothing is saved."""
        table = table_of(info, shown)
        made = Page(rows, Drawing(), unsaved=True, span=span, spans=table.spans(rows), words=table.words(rows))
        try:
            kept, stored = table.all_stored(rows)
            method, held, wrong = methods.tried(info.id, stored)
            if wrong is not None:
                raise table.placed(wrong, kept, rows)
            changes = site.places.after(info.id, method, held)
            made.moved = moved_by(changes)
            made.drawing = drawn(method, held, shown, span, [then for _, then in changes])
        except InvalidMethod as error:
            made.problem = str(error)
        return made

    def other_rows(info: MethodInfo, typed: Typed | None) -> list[tuple[Typed, Shown]]:
        """A program's other values as the form of its settings shows them, each with how its numbers are shown."""
        rows = others_sent(typed) if typed is not None and "others" in typed else others_typed(info, units)
        return [(row, _shown_as(units, row["was"])) for row in rows]

    def laid_choices(info: MethodInfo) -> dict[str, list[MethodInfo]]:
        """The methods that can scale this one, and those that can shift it."""
        every = methods.every()
        this = every.get(info.id)
        found: dict[str, list[MethodInfo]] = {"times": [], "plus": []}
        if this is None or info.settings.get("on_off"):
            return found
        for other in methods.all():
            if other.id == info.id or other.fault:
                continue
            for how, listed in found.items():
                try:
                    laid = dataclasses.replace(this, laid=(*this.laid, Laid(How(how), other.id)))
                    calculation.check_laid(laid, {**every, info.id: laid})
                except calculation.MethodError:
                    continue
                listed.append(other)
        return found

    async def method_page(
        request: Request,
        login: LoginInfo,
        info: MethodInfo,
        page: Page | None = None,
        status: int = 200,
        *,
        typed: Typed | None = None,
        errors: Mapping[str, str] | None = None,
        **more: Any,
    ) -> Response:
        """A method's page, as saved or with what was typed and what's wrong with it."""

        def gather() -> dict[str, Any]:
            shown = Shown.of_method(units, info)
            span = request.query_params.get("span", "")
            every = methods.all() if info.type == PROGRAM else []
            users = users_of(info.id)
            # While it's used its values stay of the kind they are, in any unit of it
            choices = value_choices(shown.kind if users else "")
            if shown.kind and shown.kind not in units.kinds:
                # A kind that's gone: it's there to be kept, or the browser would choose another in its place
                choices.append((shown.words, [(f"{shown.kind}|", shown.words)]))
            return {
                "method": info,
                "shown": shown,
                "page": page or opened(page_of(info, shown, span if span in SPANS else ""), request),
                "typed": settings_typed(info, shown) | (typed or {}),
                "other_rows": other_rows(info, typed),
                "other_choices": value_choices() if info.type == PROGRAM else [],
                "users": users,
                "laid_choices": laid_choices(info),
                "summary": summary_of(info),
                "schedules": [one for one in every if one.type == SCHEDULE],
                "value_choices": choices,
                # What was typed in its settings and refused is on the page, and not saved
                "settings_unsaved": typed is not None,
            }

        found = await run_in_threadpool(gather)
        found |= (
            _fixed(info, units)
            | {"errors": errors or {}, "problem": "", "note": "", "settings_move": []}
            | {"take_rows": False, "rows_taken": False}
            | more
        )
        return site.page(request, "method.html", login, status=status, **context(login, **found))

    # The lists

    @app.get(PATH, response_class=HTMLResponse)
    async def method_list(request: Request, deleted: str = "") -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)

        def lines() -> list[Line]:
            every = methods.every()
            return [
                Line(
                    info,
                    Shown.of(units, info.settings).words,
                    summary_of(info),
                    len({(use.owner_kind, use.owner_id) for use in methods.used_by(info.id)}),
                    Drawing() if info.fault else small_drawing(site, info.id, every),
                )
                for info in methods.all()
            ]

        found = await run_in_threadpool(lines)
        schedules = [line for line in found if line.info.type == SCHEDULE]
        programs = [line for line in found if line.info.type == PROGRAM]
        note = "The method is deleted." if deleted else ""
        return site.page(
            request, "methods.html", login, **context(login, schedules=schedules, programs=programs, note=note)
        )

    @app.get(PATH + "/add", response_class=HTMLResponse)
    async def add_page(request: Request, type: str = "") -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        return await add_form(request, login, {"type": type, "cycle": "day", "values": "temperature|celsius"}, {}, "")

    async def add_form(
        request: Request, login: LoginInfo, typed: Typed, errors: Mapping[str, str], problem: str, status: int = 200
    ) -> Response:
        choices = await run_in_threadpool(value_choices)
        more = context(login, typed=typed, errors=errors, problem=problem, value_choices=choices, cycles=CYCLES)
        return site.page(request, "method_add.html", login, status=status, **more, lengths=LENGTHS)

    @app.post(PATH + "/add", response_class=HTMLResponse)
    async def add(request: Request) -> Response:
        login, form = await sent(request)
        type = _text(form, "type")
        if type not in (SCHEDULE, PROGRAM):
            typed = {key: value for key, value in form.items() if isinstance(value, str)}
            return await add_form(request, login, typed, {"type": "Choose one of the two"}, "", 400)
        typed, settings, errors = settings_read(form, units, None, type)
        if errors:
            return await add_form(request, login, typed, errors, "", 400)
        try:
            info = await run_in_threadpool(methods.add, type, typed.get("name", ""), settings)
        except ServiceError as error:
            return await add_form(request, login, typed, {}, f"Not added. {error}", 400)
        return RedirectResponse(f"{PATH}/{info.id}?added=1", 303)

    # A method's own page

    @app.get(PATH + "/{method_id}", response_class=HTMLResponse)
    async def show(request: Request, method_id: str, added: str = "", saved: str = "", copied: str = "") -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        info = await run_in_threadpool(find, method_id)
        page = None
        if not info.rows and not info.settings.get("shape") and login.user.may(Permission.EDIT_SETTINGS):
            # An empty table begins with a row to fill in
            shown = Shown.of_method(units, info)
            empty = "It has no steps yet." if info.type == PROGRAM else "It has no points yet."
            page = Page([table_of(info, shown).new(None)], Drawing(problem=empty), spans=[""])
        steps = "steps" if info.type == PROGRAM else "points"
        note = f"The {info.type} is added. Fill in its {steps} and save them." if added else ""
        note = note or ("Saved." if saved else "This is the copy." if copied else "")
        return await method_page(request, login, info, page, note=note)

    @app.post(PATH + "/{method_id}", response_class=HTMLResponse)
    async def save(request: Request, method_id: str) -> Response:
        """Its name and settings."""
        login, form = await sent(request)
        info = await run_in_threadpool(find, method_id)
        if _settings_changed(info, units, form):
            problem = f"Not saved. {CHANGED_ELSEWHERE} This is how they are now."
            return await method_page(request, login, info, None, 409, problem=problem)
        typed, settings, errors = settings_read(form, units, info, info.type)
        if errors:
            problem = "Not saved: see what's marked in its settings."
            return await method_page(request, login, info, None, 400, typed=typed, errors=errors, problem=problem)
        # Asked for where the points don't fit what's set: they go, and the settings are saved
        rows: list[Any] | None = [] if "take_rows" in form else None
        moved = await run_in_threadpool(_moved_by_settings, info, settings, rows)
        if seen_of(moved) != _text(form, "seen") and seen_of(moved):
            problem = f"Not saved yet. {MOVES}"
            return await method_page(
                request,
                login,
                info,
                None,
                409,
                typed=typed,
                problem=problem,
                settings_move=moved,
                settings_seen=seen_of(moved),
                take_rows=rows is not None,
                rows_taken=rows is not None,
            )
        try:
            await run_in_threadpool(
                lambda: methods.change(info.id, name=typed.get("name", ""), settings=settings, rows=rows)
            )
        except ServiceError as error:
            # Only for what the points are why of: a name that's missing is no reason to lose them
            in_the_way = isinstance(error, InvalidMethod) and rows is None
            in_the_way = in_the_way and await run_in_threadpool(_rows_in_the_way, info, settings)
            problem = f"Not saved. {error}"
            # Where that leaves what uses it is said beside the box
            moved = await run_in_threadpool(_moved_by_settings, info, settings, []) if in_the_way else []
            if in_the_way:
                rows_are = "steps" if info.type == PROGRAM else "points"
                problem = (
                    f"{problem.rstrip('.')}. To save the settings without its {rows_are}, tick the box below them."
                )
            return await method_page(
                request,
                login,
                info,
                None,
                400,
                typed=typed,
                problem=problem,
                take_rows=in_the_way,
                settings_move=moved,
                settings_seen=seen_of(moved),
            )
        await site.daemon.method_changed(info.id)
        return RedirectResponse(f"{PATH}/{info.id}?saved=1", 303)

    def _moved_by_settings(info: MethodInfo, settings: Mapping[str, Any], rows: list[Any] | None) -> list[Moved]:
        """What uses a program and would be elsewhere in it with these settings: finished, when it runs once.

        :param rows: the steps it's saved with, or None for those it has
        """
        if info.type != PROGRAM:
            return []
        laid = [{"id": one.id, "how": one.how, "method": one.method, "finished": one.finished} for one in info.laid]
        its = [(row.id, row.options) for row in info.rows] if rows is None else rows
        try:
            made = build(info.type, info.id, info.name, {**info.settings, **settings, "laid": laid}, its)
            calculation.check(made)
        except (InvalidMethod, calculation.MethodError):
            # Saving it says what's wrong
            return []
        return moved_by(site.places.after(info.id, made, all_held(made, methods.every())))

    def _rows_in_the_way(info: MethodInfo, settings: Mapping[str, Any]) -> bool:
        """Whether it's its points or steps that stop these settings from being saved: without them they could be."""
        laid = [{"id": one.id, "how": one.how, "method": one.method, "finished": one.finished} for one in info.laid]
        options = {**info.settings, **settings, "laid": laid}
        every = methods.every()

        def sound(rows: Sequence[tuple[str, Mapping[str, Any]]]) -> bool:
            try:
                made = build(info.type, info.id, info.name, options, rows)
                if isinstance(made, calculation.Schedule) and made.cycle is calculation.Cycle.WEEK:
                    # As they'd be saved: in the order of a week that can begin on another day now
                    points = tuple(made.points[index] for index in calculation.in_order(made))
                    made = dataclasses.replace(made, points=points)
                calculation.check(made)
                calculation.check_laid(made, every)
            except (InvalidMethod, calculation.MethodError):
                return False
            return True

        if not info.rows or not sound([]):
            return False
        other_cycle = options.get("cycle") != info.settings.get("cycle")
        return other_cycle or not sound([(row.id, row.options) for row in info.rows])

    @app.post(PATH + "/{method_id}/others", response_class=HTMLResponse)
    async def other_values(request: Request, method_id: str) -> Response:
        """The other values in the form of a program's settings, with one more or less, or another unit. Nothing is
        saved."""
        login, form = await sent(request)
        info = await run_in_threadpool(find, method_id)
        rows = others_changed(others_sent(dict(form)), _text(form, "do"), units)
        now = {f"other.{number}.{name}": typed for number, row in enumerate(rows) for name, typed in row.items()}
        if not request.headers.get("HX-Request"):
            typed = {key: text for key, text in form.items() if isinstance(text, str) and not _OTHER.fullmatch(key)}
            return await method_page(request, login, info, typed=typed | now)
        more = {"method": info, "other_rows": other_rows(info, now | {"others": "1"}), "errors": {}}
        more["other_choices"] = await run_in_threadpool(value_choices)
        return site.page(request, "partials/method_others.html", login, **context(login, **more))

    @app.post(PATH + "/{method_id}/rows", response_class=HTMLResponse)
    async def rows(request: Request, method_id: str) -> Response:
        """Its table: saved, or with ``do`` changed and drawn as it would be."""
        login, form = await sent(request)
        info = await run_in_threadpool(find, method_id)
        shown = Shown.of_method(units, info)
        table = table_of(info, shown)
        typed, do = table.read(form), _text(form, "do")
        span = _text(form, "span") if _text(form, "span") in SPANS else ""
        mark = _text(form, "mark")
        stale = _settings_changed(info, units, form)
        if stale and not do:
            problem = f"Not saved. {CHANGED_ELSEWHERE} This is how it is now."
            return await method_page(request, login, info, None, 409, problem=problem)
        if do:
            if stale:
                page = await run_in_threadpool(page_of, info, shown, span)
                page.problem, mark = f"{CHANGED_ELSEWHERE} Load it again.", _mark(info, units)
            else:
                typed, problem = table.changed(typed, do, form)
                page = await run_in_threadpool(page_typed, info, shown, typed, span)
                page.problem = problem or page.problem
            if not request.headers.get("HX-Request"):
                return await method_page(request, login, info, page, mark=mark)
            template = "partials/method_drawing.html" if do == "draw" else "partials/method_work.html"
            every = await run_in_threadpool(methods.all) if info.type == PROGRAM else []
            more = {"method": info, "shown": shown, "page": page} | _fixed(info, units) | {"mark": mark}
            more["schedules"] = [one for one in every if one.type == SCHEDULE]
            more["with_spans"] = do == "draw" and info.type == PROGRAM
            return site.page(request, template, login, **context(login, **more))

        async def again(problem: str, row: int | None = None, status: int = 400) -> Response:
            page = await run_in_threadpool(page_typed, info, shown, typed, span)
            page.problem, page.wrong_row = "", row
            return await method_page(request, login, info, page, status, problem=problem)

        if mark != _mark(info, units):
            # Someone else's points would go without a word, and a step's ID may not be there any more
            for row in typed:
                row["id"] = row["id"] if row["id"] in table.saved else ""
            changed = f"Not saved: its {table.named.lower()}s were changed elsewhere since this page was loaded. "
            return await again(changed + "Below is what you typed. Save again to put it in their place.", status=409)
        try:
            typed, stored = await run_in_threadpool(table.all_stored, typed)

            def moved() -> list[Moved]:
                method, held, wrong = methods.tried(info.id, stored)
                return moved_by(site.places.after(info.id, method, held)) if wrong is None else []

            jumps = seen_of(await run_in_threadpool(moved))
            if jumps and jumps != _text(form, "seen"):
                return await again(f"Not saved yet. {MOVES}", status=409)
            await run_in_threadpool(methods.set_rows, info.id, stored)
        except InvalidMethod as error:
            return await again(f"Not saved. {error}", error.row)
        except ServiceError as error:
            return await again(f"Not saved. {error}")
        await site.daemon.method_changed(info.id)
        still = ".".join(str(index) for index, row in enumerate(typed) if row.get("open"))
        more = (f"&span={span}" if span else "") + (f"&open={still}" if still else "")
        return RedirectResponse(f"{PATH}/{info.id}?saved=1{more}", 303)

    # What's laid over it

    async def laid_change(request: Request, method_id: str, change: Callable[[MethodInfo, FormData], Any]) -> Response:
        login, form = await sent(request)
        info = await run_in_threadpool(find, method_id)
        try:
            await run_in_threadpool(change, info, form)
        except ServiceError as error:
            status = 404 if isinstance(error, NotFound) else 400
            return await method_page(request, login, info, None, status, problem=f"Not saved. {error}")
        await site.daemon.method_changed(info.id)
        return RedirectResponse(f"{PATH}/{info.id}?saved=1#laid", 303)

    @app.post(PATH + "/{method_id}/laid", response_class=HTMLResponse)
    async def lay(request: Request, method_id: str) -> Response:
        def change(info: MethodInfo, form: FormData) -> None:
            how, _, laid = _text(form, "laid").partition("|")
            if not laid:
                raise ServiceError("Choose a method to lay over this one")
            methods.lay(info.id, how, laid, _text(form, "finished") or "last")

        return await laid_change(request, method_id, change)

    @app.post(PATH + "/{method_id}/laid/{entry_id}", response_class=HTMLResponse)
    async def change_laid(request: Request, method_id: str, entry_id: str) -> Response:
        def change(info: MethodInfo, form: FormData) -> None:
            if "remove" in form:
                methods.unlay(info.id, entry_id)
            else:
                methods.change_laid(info.id, entry_id, finished=_text(form, "finished"))

        return await laid_change(request, method_id, change)

    # The whole of it

    @app.post(PATH + "/{method_id}/copy")
    async def copy(request: Request, method_id: str) -> Response:
        await sent(request)
        info = await run_in_threadpool(find, method_id)
        try:
            made = await run_in_threadpool(methods.copy, info.id)
        except ServiceError as error:
            raise site.refused(f"Not copied. {error}", 400) from None
        return RedirectResponse(f"{PATH}/{made.id}?copied=1", 303)

    @app.get(PATH + "/{method_id}/delete", response_class=HTMLResponse)
    async def delete_page(request: Request, method_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        info = await run_in_threadpool(find, method_id)
        users = await run_in_threadpool(users_of, info.id)
        return site.page(request, "method_delete.html", login, **context(login, method=info, users=users))

    @app.post(PATH + "/{method_id}/delete", response_class=HTMLResponse)
    async def delete(request: Request, method_id: str) -> Response:
        login, _ = await sent(request)
        info = await run_in_threadpool(find, method_id)
        try:
            await run_in_threadpool(methods.delete, info.id)
        except InUse:
            users = await run_in_threadpool(users_of, info.id)
            more = context(login, method=info, users=users)
            return site.page(request, "method_delete.html", login, status=409, **more)
        await site.daemon.method_changed(info.id)
        return RedirectResponse(f"{PATH}?deleted=1", 303)


def _fixed(info: MethodInfo, units: Units) -> dict[str, Any]:
    """What a method's page needs that's the same for every method."""
    first = info.settings.get("week_begins", 0)
    first = first if isinstance(first, int) else 0
    shown, others = Shown.of_method(units, info), others_of(units, info)
    return {
        "mark": _mark(info, units),
        "zone": str(system_zone()),
        "cycles": CYCLES,
        "lengths": LENGTHS,
        "span_choices": SPANS,
        # In the order of its week
        "weekdays": [((first + index) % 7, WEEKDAYS[(first + index) % 7]) for index in range(7)],
        "all_weekdays": list(enumerate(WEEKDAYS)),
        "months": list(enumerate(MONTHS))[1:],
        "bezier": BEZIER,
        # What's close enough for a step that has none of its own
        "near": settings_typed(info, shown)["near"],
        # A program's other values, and which of all it has a step can wait for
        "others": others,
        "waited_for": waited_for(shown, others),
    }


def _by_its_id(device: DeviceInfo, option: str) -> str:
    """An option in a list as a place is kept by: with its item's own ID and not its number."""
    parts = option.split(".")
    if len(parts) != 3 or not parts[1].isdigit():
        return option
    items = device.options.get(parts[0]) or []
    number = int(parts[1])
    parts[1] = str(items[number].get("id") or parts[1]) if number < len(items) else parts[1]
    return ".".join(parts)


def _device_user(device: DeviceInfo, top: DeviceInfo, option: str, module: LoadedModule | None) -> User:
    """A device that uses a method, or the Function an Action that does belongs to."""
    # An option in a list is named with its item: the list's own label says where to look
    first = option.split(".")[0]
    declared = module.options if module is not None else []
    where = next((str(one.get("label") or first) for one in declared if one["id"] == first), first)
    path, singular = next(((one.path, one.singular) for one in KINDS if one.key == top.kind), ("", top.kind))
    href = f"/{path}/{top.id}" if path else ""
    if device is top:
        return User(device.name, singular, where, href, device.enabled)
    href = f"{href}/actions/{device.id}" if href else ""
    return User(f"{device.name} ({top.name})", "Action", where, href, device.enabled and top.enabled)
