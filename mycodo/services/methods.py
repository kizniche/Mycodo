"""Methods: schedules and programs, as they're stored, checked and changed.

Every change to a method goes through here. A method's settings are in its row's ``options``, with what's
laid over it; its points (a schedule) or steps (a program) are rows of their own, and a step's ID is its
row's ID, which is what a place is kept by. Each is JSON, checked with one model. What a method is, and
whether it can be used as it is, is ``mycodo.methods``' to say: every write builds the method from what's
stored and asks it. Values are in the storage unit of the method's kind of measurement; nothing is
converted here.
"""

import datetime
import hashlib
import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NaiveDatetime,
    PlainValidator,
    StrictBool,
    StrictInt,
    ValidationError,
    model_validator,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload

from mycodo import methods
from mycodo.db import Database
from mycodo.db import models as db
from mycodo.db.base import new_id
from mycodo.methods import (
    After,
    Away,
    Bezier,
    Counted,
    Counts,
    Cycle,
    Does,
    End,
    Ends,
    How,
    Laid,
    MethodError,
    Of,
    Other,
    Overdue,
    Point,
    Program,
    Repeat,
    Schedule,
    Side,
    Sine,
    Step,
    Task,
    Then,
)
from mycodo.methods.types import MOST_POINTS
from mycodo.registry import Registry
from mycodo.services import waiting
from mycodo.services.devices import (
    NAME_MAX,
    UNSET,
    InUse,
    NotAllowed,
    NotFound,
    ServiceError,
    Use,
    _owner,
    _Unset,
)
from mycodo.units import UnitError

SCHEDULE = db.MethodType.SCHEDULE.value
PROGRAM = db.MethodType.PROGRAM.value
# What a method's values are. They can't change while something uses it.
VALUES = ("on_off", "kind", "difference")


class InvalidMethod(ServiceError):
    """A method that can't be saved like that, in words. ``row`` is the point, step or entry it's about,
    counted from 1, when it's about one."""

    def __init__(self, message: str, row: int | None = None) -> None:
        super().__init__(message)
        self.row = row


# As it's stored


def _value(given: Any) -> bool | float | None:
    """On or off stays that, a number becomes a float: True isn't 1 here."""
    if given is None or isinstance(given, bool):
        return given
    if isinstance(given, int | float) and math.isfinite(given):
        return float(given)
    raise ValueError("a number, on or off, or nothing")


def _finite(given: Any) -> float:
    if isinstance(given, int | float) and not isinstance(given, bool) and math.isfinite(given):
        return float(given)
    raise ValueError("a number")


_Value = Annotated[bool | float | None, PlainValidator(_value)]
_Number = Annotated[float, PlainValidator(_finite)]


class _Stored(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LaidStored(_Stored):
    id: str
    how: How
    method: str
    finished: After = After.LAST


class SineStored(_Stored):
    type: Literal["sine"]
    amplitude: _Number
    frequency: _Number
    shift_angle: _Number
    shift_y: _Number


class BezierStored(_Stored):
    type: Literal["bezier"]
    shift_angle: _Number
    x0: _Number
    y0: _Number
    x1: _Number
    y1: _Number
    x2: _Number
    y2: _Number
    x3: _Number
    y3: _Number


class _Settings(_Stored):
    on_off: StrictBool = False
    # A kind of measurement's ID; nothing for a plain number
    kind: str = ""
    difference: StrictBool = False
    lowest: _Number | None = None
    highest: _Number | None = None
    # The unit the pages show and take its values in. Empty for the one they're stored in, which is what
    # the rest of this and the API have them in, whatever is set here.
    unit: str = ""
    laid: list[LaidStored] = []


class ScheduleSettings(_Settings):
    cycle: Cycle = Cycle.DAY
    shape: Annotated[SineStored | BezierStored, Field(discriminator="type")] | None = None
    # Seconds, for a cycle of any length
    length: _Number = 0.0
    start: AwareDatetime | None = None
    week_begins: StrictInt = 0
    end: End = End.FINISHED
    end_value: _Value = None


# How far from its value is close enough for a step that waits for the measurement, where nothing else is set: by the
# kind of its values, in the unit they're stored in. For any other kind it has to be said.
NEAR_AT_FIRST = {"temperature": 1.0}


class OtherStored(_Stored):
    """A value a program has beside its own."""

    # What it's found by, in this program and in others with a value of the name. One that's new gets one from that.
    id: str = Field("", max_length=64)
    name: str = Field(max_length=NAME_MAX)
    on_off: StrictBool = False
    # A kind of measurement's ID; nothing for a plain number
    kind: str = ""
    lowest: _Number | None = None
    highest: _Number | None = None
    # In the storage unit of its kind, as a difference
    near: _Number | None = None
    # As the program's own: only what the pages show and take it in
    unit: str = ""


class ProgramSettings(_Settings):
    repeat: Repeat = Repeat.ONCE
    times: StrictInt = 1
    # Seconds
    lasts: _Number = 0.0
    until: AwareDatetime | None = None
    end: End = End.FINISHED
    end_value: _Value = None
    # For steps that count by what's measured
    near: _Number | None = None
    away: Away = Away.WAIT
    # The values it has beside its own
    others: list[OtherStored] = []


class PointStored(_Stored):
    # Nothing (None) is a value too: nothing is given from here. So it has to be said, not left out.
    value: _Value
    then: Then = Then.STAY
    time: datetime.time = datetime.time(0)
    weekday: StrictInt = 0
    # 0 is the month's last
    day: StrictInt = 1
    month: StrictInt = 1
    # By the wall clock
    at: NaiveDatetime | None = None
    # Seconds
    after: _Number = 0.0


# Seconds after which something to do is told of again, at least
AGAIN_LEAST = 60.0


class TaskStored(_Stored):
    # What it's marked as done by. One that's new gets one.
    id: str = Field("", max_length=64)
    text: str = Field("", max_length=NAME_MAX)
    # Seconds after the step's beginning or before its end
    after: _Number = 0.0
    of: Of = Of.BEGIN
    # The step waits for it, or is over once it's done
    waits: StrictBool = False
    ends: StrictBool = False
    # What ticks it off by itself: one of the program's values by its ID, its own as "", and what that has to be.
    # None: only a user does
    by: str | None = None
    to: _Value = None
    side: Side = Side.ABOVE
    # Seconds before it comes that it's told of, and after which it's told of again until it's done. 0: not
    heads_up: _Number = 0.0
    again: _Number = 0.0

    @model_validator(mode="after")
    def _not_too_often(self) -> "TaskStored":
        if 0 < self.again < AGAIN_LEAST:
            raise ValueError("again is 60 seconds at least, or 0")
        return self


class StepStored(_Stored):
    name: str = Field("", max_length=NAME_MAX)
    # Seconds
    length: _Number = 0.0
    counted: Counted = Counted.TIME
    does: Does = Does.STAY
    value: _Value = None
    # A schedule's ID, for a step that follows one
    schedule: str = ""
    ends: Ends = Ends.TIME
    counts: Counts = Counts.ALWAYS
    # In the storage unit of the method's kind, as a difference. None: the program's
    near: _Number | None = None
    # Seconds
    within: _Number = 0.0
    # What's to do in it
    tasks: list[TaskStored] = []
    # The program's other values, by their IDs. One that's left out gives nothing.
    others: dict[str, _Value] = {}
    # Which value it waits for, where that's not the program's own, and on which side of it
    by: str = ""
    side: Side = Side.NEAR
    # Seconds that it can last at most, from its beginning. 0: as long as it takes
    longest: _Number = 0.0
    then: Overdue = Overdue.STOP
    attended: StrictBool = False

    @model_validator(mode="after")
    def _only_what_follows_names_one(self) -> "StepStored":
        if self.does is not Does.FOLLOW:
            self.schedule = ""
            if "value" not in self.model_fields_set:
                # As for a point: nothing has to be said
                raise ValueError(_NO_VALUE)
        return self


_NO_VALUE = "value is missing: a number, on or off, or null for nothing from here"
_SETTINGS: Mapping[str, type[_Settings]] = {SCHEDULE: ScheduleSettings, PROGRAM: ProgramSettings}
_ROWS: Mapping[str, type[_Stored]] = {SCHEDULE: PointStored, PROGRAM: StepStored}
_ROW_NAMES: Mapping[str, str] = {SCHEDULE: "Point", PROGRAM: "Step"}


def _words(error: ValidationError, about: str = "") -> str:
    """The first thing a model found wrong, for a person."""
    first = error.errors()[0]
    # A union's own names (sine, bezier) aren't a setting's
    name = ".".join(str(part) for part in first["loc"] if part not in ("sine", "bezier"))
    message = str(first["msg"])
    if first["type"] == "extra_forbidden":
        said = f"'{name}' isn't one of its settings"
    elif first["type"] == "enum":
        said = f"{name}: one of {str(first.get('ctx', {}).get('expected', '')).replace(' or ', ', ')}"
    elif first["type"] == "missing":
        said = _NO_VALUE if name == "value" else f"{name} is missing"
    else:
        for begins in ("Value error, ", "Input should be "):
            message = message.removeprefix(begins)
        said = f"{name}: {message}" if name else message
    return f"{about}: {said}" if about else said


def _checked(model: type[_Stored], given: Mapping[str, Any], about: str = "", row: int | None = None) -> dict[str, Any]:
    try:
        checked = model.model_validate(dict(given))
    except ValidationError as error:
        raise InvalidMethod(_words(error, about), row) from None
    if isinstance(checked, StepStored):
        for task in checked.tasks:
            task.id = task.id or new_id()
        checked.others = {id: value for id, value in checked.others.items() if value is not None}
    if isinstance(checked, ProgramSettings):
        taken = {one.id for one in checked.others}
        for one in checked.others:
            one.name = one.name.strip()
            if not one.id:
                one.id = _id_of(one.name, taken)
                taken.add(one.id)
    return checked.model_dump(mode="json")


def _id_of(name: str, taken: Collection[str]) -> str:
    """The ID of a program's value, from its name: the same in every program with a value of that name, so what goes
    by "Hot water" finds it in each."""
    plain = re.sub(r"\W+", "_", name.casefold()).strip("_")[:40] or "value"
    return next(each for each in (plain, *(f"{plain}_{number}" for number in range(2, 1000))) if each not in taken)


def build(
    type: str, id: str, name: str, options: Mapping[str, Any], rows: Sequence[tuple[str, Mapping[str, Any]]]
) -> methods.Method:
    """The method that's stored like that, as ``mycodo.methods`` takes it. The one way from rows to a method.

    :param rows: its points or steps in order, each as its row's ID and options
    Raises InvalidMethod for what isn't stored as a method is. Whether it can be used is ``methods.check()``'s.
    """
    if type not in _SETTINGS:
        raise InvalidMethod("It's neither a schedule nor a program")
    try:
        settings = _SETTINGS[type].model_validate(dict(options))
    except ValidationError as error:
        raise InvalidMethod(_words(error)) from None
    stored: list[Any] = []
    for index, (_, row) in enumerate(rows):
        try:
            stored.append(_ROWS[type].model_validate(dict(row)))
        except ValidationError as error:
            raise InvalidMethod(_words(error, f"{_ROW_NAMES[type]} {index + 1}"), index + 1) from None
    common: dict[str, Any] = {
        "id": id,
        "name": name,
        "on_off": settings.on_off,
        "kind": settings.kind,
        "difference": settings.difference,
        "lowest": settings.lowest,
        "highest": settings.highest,
        "laid": tuple(Laid(entry.how, entry.method, entry.finished, entry.id) for entry in settings.laid),
    }
    if isinstance(settings, ScheduleSettings):
        shape: Sine | Bezier | None = None
        if isinstance(settings.shape, SineStored):
            shape = Sine(**settings.shape.model_dump(exclude={"type"}))
        elif isinstance(settings.shape, BezierStored):
            shape = Bezier(**settings.shape.model_dump(exclude={"type"}))
        return Schedule(
            cycle=settings.cycle,
            points=tuple(
                Point(one.value, one.then, one.time, one.weekday, one.day, one.month, one.at, one.after)
                for one in stored
            ),
            shape=shape,
            length=settings.length,
            start=settings.start,
            week_begins=settings.week_begins,
            end=settings.end,
            end_value=settings.end_value,
            **common,
        )
    assert isinstance(settings, ProgramSettings)
    return Program(
        steps=tuple(
            Step(
                row_id,
                one.name,
                one.length,
                one.counted,
                one.does,
                one.value,
                one.schedule,
                one.ends,
                one.counts,
                one.near,
                one.within,
                tuple(Task(**task.model_dump()) for task in one.tasks),
                one.by,
                one.side,
                tuple(one.others.items()),
                one.longest,
                one.then,
                one.attended,
            )
            for (row_id, _), one in zip(rows, stored, strict=True)
        ),
        repeat=settings.repeat,
        times=settings.times,
        lasts=settings.lasts,
        until=settings.until,
        end=settings.end,
        end_value=settings.end_value,
        near=settings.near if settings.near is not None else NEAR_AT_FIRST.get(settings.kind),
        away=settings.away,
        others=tuple(
            Other(
                one.id,
                one.name,
                one.on_off,
                one.kind,
                one.lowest,
                one.highest,
                one.near if one.near is not None else NEAR_AT_FIRST.get(one.kind),
            )
            for one in settings.others
        ),
        **common,
    )


def set_of(type: str, settings: Mapping[str, Any]) -> dict[str, Any]:
    """Those of a method's settings that aren't what they are at first."""
    begins = _SETTINGS[type]().model_dump(mode="json")
    found = {name: value for name, value in settings.items() if name != "laid" and value != begins.get(name)}
    if found.get("others"):
        found["others"] = [_but_defaults(OtherStored, one) for one in found["others"]]
    return found


def set_of_row(type: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """The same for a step or point. Its value is always there. Its tasks come without their IDs: each gets its own."""
    found = _but_defaults(_ROWS[type], row)
    if found.get("does") == Does.FOLLOW.value:
        found.pop("value", None)
    else:
        found["value"] = row.get("value")
    if found.get("tasks"):
        found["tasks"] = [_but_defaults(TaskStored, {**one, "id": ""}) for one in found["tasks"]]
    return found


def _but_defaults(model: type[_Stored], given: Mapping[str, Any]) -> dict[str, Any]:
    begins = {name: one.get_default(call_default_factory=True) for name, one in model.model_fields.items()}
    return {name: value for name, value in given.items() if name not in begins or value != _as_json(begins[name])}


def _as_json(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime.time) else value


def _held(method: methods.Method) -> list[str]:
    """The IDs of the methods one holds itself: laid over it, and the schedules its steps follow."""
    held = [entry.method for entry in method.laid]
    if isinstance(method, Program):
        held += [step.schedule for step in method.steps if step.does is Does.FOLLOW and step.schedule]
    return held


def all_held(method: methods.Method, every: Mapping[str, methods.Method]) -> dict[str, methods.Method]:
    """Every method one holds, and those hold, by ID. One that isn't there is left out."""
    held: dict[str, methods.Method] = {}
    look = _held(method)
    while look:
        one = every.get(look.pop())
        if one is not None and one.id not in held and one.id != method.id:
            held[one.id] = one
            look += _held(one)
    return held


# What's given back


@dataclass(frozen=True, slots=True)
class RowInfo:
    """A point or a step: its row's ID and what's stored for it."""

    id: str
    options: dict[str, Any]


@dataclass(frozen=True, slots=True)
class LaidInfo:
    """A method that's laid over this one."""

    id: str
    how: str
    method: str
    # Nothing for one that isn't there any more
    method_name: str
    finished: str


@dataclass(frozen=True, slots=True)
class MethodInfo:
    id: str
    # schedule or program
    type: str
    name: str
    # Its settings, without what's laid over it
    settings: dict[str, Any]
    rows: tuple[RowInfo, ...]
    laid: tuple[LaidInfo, ...]
    # Why it can't be used as it is, or nothing. A restored database can hold one that couldn't be saved today.
    fault: str = ""


class MethodService:
    def __init__(self, database: Database, registry: Registry) -> None:
        self._database = database
        self._registry = registry

    # Reading

    def all(self) -> list[MethodInfo]:
        """Every method, in its order."""
        with self._database.read() as session:
            rows = self._rows(session)
            every = self._every(rows)
            names = {row.id: row.name for row in rows}
            return [self._info(row, every, names) for row in rows]

    def get(self, method_id: str) -> MethodInfo:
        with self._database.read() as session:
            rows = self._rows(session)
            names = {row.id: row.name for row in rows}
            return self._info(self._one(rows, method_id), self._every(rows), names)

    def used_by(self, method_id: str) -> list[Use]:
        """What uses a method: options of Functions, steps of programs and entries of other methods."""
        with self._database.read() as session:
            return self._uses(session, self._row(session, method_id))

    def built(self, method_id: str) -> tuple[methods.Method, dict[str, methods.Method]]:
        """A method as ``mycodo.methods`` takes it, and every method it holds, and those hold, by ID.

        Raises InvalidMethod for one that isn't stored as a method is. One it holds that isn't is left out,
        and ``value()`` says of it that it isn't there.
        """
        with self._database.read() as session:
            rows = self._rows(session)
            found = self._build(self._one(rows, method_id))
            every = self._every(rows)
        return found, all_held(found, every)

    def tried(
        self, method_id: str, rows: Sequence[Mapping[str, Any]]
    ) -> tuple[methods.Method, dict[str, methods.Method], InvalidMethod | None]:
        """What a method would be with these points or steps, as ``built()`` gives one, and why it couldn't
        be used like that, or None. Nothing is saved.

        :param rows: as ``set_rows()`` takes them
        Raises InvalidMethod for what a point or a step can't be.
        """
        with self._database.read() as session:
            stored = self._rows(session)
            row = self._one(stored, method_id)
            every = self._every(stored)
            given = []
            for index, one in enumerate(rows):
                options = {key: value for key, value in one.items() if key != "id"}
                # A step that isn't saved yet has no ID, and a step needs one
                given.append((str(one.get("id") or f"new {index + 1}"), options))
            found = build(row.type, row.id, row.name, row.options, given)
        return found, all_held(found, every), self._wrong(found, {**every, found.id: found})

    def units_for(self, kind: str, difference: bool = False) -> list[str]:
        """The units that values of a kind can be shown and typed in, the one they're stored in first.

        :param difference: they're differences, which only a conversion by a factor and an offset can take
        """
        units = self._registry.units
        stored = units.values_in(kind)
        found = [stored]
        for unit in units.kind(kind).units:
            if unit in found or not (units.convertible(stored, unit) and units.convertible(unit, stored)):
                continue
            if difference and not (units.conversion(stored, unit).linear and units.conversion(unit, stored).linear):
                continue
            found.append(unit)
        return found

    def every(self) -> dict[str, methods.Method]:
        """Every method that's stored as one is, by ID."""
        with self._database.read() as session:
            return self._every(self._rows(session))

    def stamp(self) -> str:
        """Another one whenever anything of a method is stored otherwise than before. Made of the rows as they're
        in the database: reading and checking every method takes several times as long."""
        found = hashlib.sha256()
        with self._database.read() as session:
            for table in ("method", "method_step"):
                for row in session.execute(text(f"SELECT * FROM {table} ORDER BY id")):
                    found.update(repr(tuple(row)).encode())
        return found.hexdigest()

    # Changing a method

    def add(self, type: str, name: str, settings: Mapping[str, Any] | None = None) -> MethodInfo:
        """A new method, the last in the list, without points or steps yet."""
        if type not in _SETTINGS:
            raise ServiceError("A method is a schedule or a program")
        with self._database.write() as session:
            rows = self._rows(session)
            row = db.Method(type=type, name=_name(name), position=_last(rows), options={})
            row.options = self._settings(type, {}, settings or {})
            session.add(row)
            session.flush()
            self._save(session, row, self._every(rows), None, new=True)
            return self._info_after(session, row.id)

    def change(
        self,
        method_id: str,
        *,
        name: str | None = None,
        settings: Mapping[str, Any] | None = None,
        rows: Sequence[Mapping[str, Any]] | None = None,
    ) -> MethodInfo:
        """Another name, other settings, other points or steps, or all of it, checked as it is after all.

        The settings that are given change; the rest stay. ``rows`` are all of them, as for ``set_rows()``:
        points of a day don't fit a schedule of another cycle, and neither would be a change by itself.
        """
        with self._database.write() as session:
            stored = self._rows(session)
            row = self._one(stored, method_id)
            was = self._every(stored)
            if name is not None:
                row.name = _name(name)
            if settings is not None:
                before = row.options
                row.options = self._settings(row.type, before, settings)
                changed = [key for key in VALUES if before.get(key, _DEFAULTS[key]) != row.options[key]]
                uses = self._uses(session, row) if changed else []
                if uses:
                    users = ", ".join(sorted({use.owner_name for use in uses}))
                    raise NotAllowed(f"What its values are can't be changed while something uses it: {users}")
                if row.type == PROGRAM:
                    self._change_others(session, row, before.get("others") or [])
                # One that wasn't stored as a method is had no cycle that its points were set for
                if rows is None and row.type == SCHEDULE and row.steps and row.id in was:
                    self._keep_points(row, before)
            if rows is not None:
                self._replace(row, rows)
            self._save(session, row, was, was.get(row.id))
            return self._info_after(session, row.id)

    def _change_others(self, session: Session, row: db.Method, before: Sequence[Mapping[str, Any]]) -> None:
        """What follows from other settings of a program's other values: what goes by one keeps what it is, and one
        that's taken away goes out of the steps."""
        now = {one["id"]: one for one in row.options["others"]}
        gone_by = waiting.gone_by(session, self._registry, row.id)
        for was in before:
            users = ", ".join(gone_by.get(str(was.get("id")), ()))
            its = now.get(was.get("id"))
            if users and its is None:
                raise NotAllowed(f'"{was.get("name")}" can\'t be taken away while something goes by it: {users}')
            if (
                users
                and its is not None
                and any(its[key] != was.get(key, _DEFAULTS[key]) for key in ("on_off", "kind"))
            ):
                raise NotAllowed(f'What "{was.get("name")}" is can\'t be changed while something goes by it: {users}')
        if {str(one.get("id")) for one in before} - set(now):
            for step in row.steps:
                left = {id: value for id, value in (step.options.get("others") or {}).items() if id in now}
                step.options = {**step.options, "others": left}

    def _keep_points(self, row: db.Method, before: Mapping[str, Any]) -> None:
        """Its points after its settings changed and they weren't given anew.

        In another cycle they'd stand somewhere else, all of them on a Monday or at the cycle's beginning, and
        what goes by it would go by that at once. So for that they're given with it. A week that begins on another
        day has the same points, in another order.
        """
        cycle, was = row.options["cycle"], before.get("cycle", Cycle.DAY.value)
        if cycle != was:
            raise InvalidMethod("Its points were set for another cycle, and they'd stand somewhere else in this one")
        if cycle == Cycle.WEEK.value and row.options["week_begins"] != before.get("week_begins", 0):
            made = self._build(row)
            assert isinstance(made, Schedule)
            steps = list(row.steps)
            self._arrange(row, [steps[index] for index in methods.in_order(made)])

    def copy(self, method_id: str, name: str | None = None) -> MethodInfo:
        """Another method like this one, the last in the list. It holds the same methods."""
        with self._database.write() as session:
            rows = self._rows(session)
            row = self._one(rows, method_id)
            options = dict(row.options)
            options["laid"] = [{**entry, "id": new_id()} for entry in options.get("laid", [])]
            made = db.Method(
                type=row.type,
                name=_name(name if name is not None else f"{row.name} (copy)"[:NAME_MAX]),
                position=_last(rows),
                options=options,
            )
            made.steps = [db.MethodStep(position=step.position, options=dict(step.options)) for step in row.steps]
            session.add(made)
            session.flush()
            self._save(session, made, self._every(rows), None, new=True)
            return self._info_after(session, made.id)

    def delete(self, method_id: str) -> None:
        """Deletes a method with its points or steps. The methods it holds stay.

        Raises InUse while a Function, a step or another method uses it.
        """
        with self._database.write() as session:
            row = self._row(session, method_id)
            uses = self._uses(session, row)
            if uses:
                raise InUse(row.name, uses)
            session.delete(row)

    # Its points or steps

    def add_row(self, method_id: str, options: Mapping[str, Any], after: str | None | _Unset = UNSET) -> MethodInfo:
        """A new point or step: the last, or after the one that's named, or with None the first."""
        with self._database.write() as session:
            rows = self._rows(session)
            row = self._one(rows, method_id)
            was = self._every(rows)
            steps = list(row.steps)
            at = len(steps) if after is UNSET else self._after(steps, after)
            made = db.MethodStep(options=_checked(_ROWS[row.type], options, f"{_ROW_NAMES[row.type]} {at + 1}", at + 1))
            steps.insert(at, made)
            self._arrange(row, steps)
            self._save(session, row, was, was.get(row.id))
            return self._info_after(session, row.id)

    def change_row(
        self,
        method_id: str,
        row_id: str,
        options: Mapping[str, Any] | None = None,
        after: str | None | _Unset = UNSET,
    ) -> MethodInfo:
        """Changes a point or step, moves it, or both, checked once as it is after both.

        Of ``options``, what's given changes; the rest stays. With ``after`` it's put after another of the
        method's, or with None in the first place. So a point changed from 12:00 to 03:00 and put first
        is one change, which neither half would be by itself.
        """
        with self._database.write() as session:
            rows = self._rows(session)
            row = self._one(rows, method_id)
            was = self._every(rows)
            index, step = self._step(row, row_id)
            if options is not None:
                about = f"{_ROW_NAMES[row.type]} {index + 1}"
                merged = {**step.options, **options}
                follows = Does.FOLLOW.value
                if step.options.get("does") == follows and merged.get("does") != follows and "value" not in options:
                    # While it followed a schedule it had no value to say: what's stored for it is nothing,
                    # and nobody said so. Now it has to be said.
                    merged.pop("value", None)
                step.options = _checked(_ROWS[row.type], merged, about, index + 1)
            if after is not UNSET:
                if after == row_id:
                    raise NotAllowed("It can't be moved after itself")
                steps = [one for one in row.steps if one.id != row_id]
                steps.insert(self._after(steps, after), step)
                self._arrange(row, steps)
            self._save(session, row, was, was.get(row.id))
            return self._info_after(session, row.id)

    def move_row(self, method_id: str, row_id: str, after: str | None) -> MethodInfo:
        """Moves a point or step after another of the method's, or with None to the first place."""
        return self.change_row(method_id, row_id, after=after)

    def delete_row(self, method_id: str, row_id: str) -> MethodInfo:
        with self._database.write() as session:
            rows = self._rows(session)
            row = self._one(rows, method_id)
            was = self._every(rows)
            self._step(row, row_id)
            self._arrange(row, [one for one in row.steps if one.id != row_id])
            self._save(session, row, was, was.get(row.id))
            return self._info_after(session, row.id)

    def set_rows(self, method_id: str, rows: Sequence[Mapping[str, Any]]) -> MethodInfo:
        """These are its points or steps, in this order, checked as a whole.

        One with an ``id`` that's one of the method's keeps its row, so a place stays in its step. One
        without is new. Those of the method that aren't listed go.
        """
        return self.change(method_id, rows=rows)

    # What's laid over it

    def lay(self, method_id: str, how: str, laid_id: str, finished: str = After.LAST.value) -> MethodInfo:
        """Lays another method over this one: it scales it (times) or shifts it (plus)."""
        with self._database.write() as session:
            rows = self._rows(session)
            row = self._one(rows, method_id)
            was = self._every(rows)
            self._one(rows, laid_id)
            entry = {"id": new_id(), "how": how, "method": laid_id, "finished": finished}
            self._set_laid(row, [*row.options.get("laid", []), entry])
            self._save(session, row, was, was.get(row.id))
            return self._info_after(session, row.id)

    def change_laid(
        self, method_id: str, entry_id: str, *, how: str | None = None, finished: str | None = None
    ) -> MethodInfo:
        with self._database.write() as session:
            rows = self._rows(session)
            row = self._one(rows, method_id)
            was = self._every(rows)
            entries = [dict(entry) for entry in row.options.get("laid", [])]
            entry = self._entry(entries, entry_id)
            if how is not None:
                entry["how"] = how
            if finished is not None:
                entry["finished"] = finished
            self._set_laid(row, entries)
            self._save(session, row, was, was.get(row.id))
            return self._info_after(session, row.id)

    def unlay(self, method_id: str, entry_id: str) -> MethodInfo:
        with self._database.write() as session:
            rows = self._rows(session)
            row = self._one(rows, method_id)
            was = self._every(rows)
            entries = list(row.options.get("laid", []))
            entries.remove(self._entry(entries, entry_id))
            self._set_laid(row, entries)
            self._save(session, row, was, was.get(row.id))
            return self._info_after(session, row.id)

    # Inside

    @staticmethod
    def _rows(session: Session) -> list[db.Method]:
        query = select(db.Method).order_by(db.Method.position, db.Method.name, db.Method.id)
        return list(session.scalars(query.options(selectinload(db.Method.steps))))

    @staticmethod
    def _row(session: Session, method_id: str) -> db.Method:
        row = session.get(db.Method, method_id) if isinstance(method_id, str) else None
        if row is None:
            raise NotFound("There's no such method")
        return row

    @staticmethod
    def _one(rows: list[db.Method], method_id: str) -> db.Method:
        for row in rows:
            if row.id == method_id:
                return row
        raise NotFound("There's no such method")

    @staticmethod
    def _step(row: db.Method, row_id: str) -> tuple[int, db.MethodStep]:
        for index, step in enumerate(row.steps):
            if step.id == row_id:
                return index, step
        raise NotFound(f"The method has no such {_ROW_NAMES[row.type].lower()}")

    @staticmethod
    def _after(steps: list[db.MethodStep], after: str | None | _Unset) -> int:
        """The place of what comes after the one that's named: 0 for None."""
        if after is None:
            return 0
        for index, step in enumerate(steps):
            if step.id == after:
                return index + 1
        raise NotFound("The one it's to come after isn't one of this method's")

    @staticmethod
    def _arrange(row: db.Method, steps: list[db.MethodStep]) -> None:
        for position, step in enumerate(steps):
            step.position = position
        row.steps = steps

    def _replace(self, row: db.Method, rows: Sequence[Mapping[str, Any]]) -> None:
        """Puts these in the place of a method's points or steps."""
        named = _ROW_NAMES[row.type]
        if len(rows) > MOST_POINTS:
            # Before each is looked at: a million of them aren't read to say so
            raise InvalidMethod(f"It has {len(rows)} {named.lower()}s; the most is {MOST_POINTS}")
        there = {step.id: step for step in row.steps}
        steps: list[db.MethodStep] = []
        for index, given in enumerate(rows):
            about = f"{named} {index + 1}"
            if not isinstance(given, Mapping):
                raise InvalidMethod(f"{about} isn't a {named.lower()}", index + 1)
            options = {key: value for key, value in given.items() if key != "id"}
            checked = _checked(_ROWS[row.type], options, about, index + 1)
            row_id = given.get("id")
            if row_id is None:
                steps.append(db.MethodStep(options=checked))
                continue
            step = there.pop(row_id, None) if isinstance(row_id, str) else None
            if step is None:
                raise InvalidMethod(f"{about} has an ID that isn't one of this method's, or is there twice", index + 1)
            step.options = checked
            steps.append(step)
        self._arrange(row, steps)

    @staticmethod
    def _entry(entries: list[Any], entry_id: str) -> Any:
        for entry in entries:
            if isinstance(entry, Mapping) and entry.get("id") == entry_id:
                return entry
        raise NotFound("Nothing like that is laid over the method")

    @staticmethod
    def _set_laid(row: db.Method, entries: list[Any]) -> None:
        checked = []
        for index, entry in enumerate(entries):
            checked.append(_checked(LaidStored, entry, f"Entry {index + 1}", index + 1))
        row.options = {**row.options, "laid": checked}

    def _settings(self, type: str, stored: Mapping[str, Any], given: Mapping[str, Any]) -> dict[str, Any]:
        if "laid" in given:
            raise InvalidMethod("What's laid over a method is changed by itself, not with its settings")
        checked = _checked(_SETTINGS[type], {**stored, **given})
        if checked["unit"] and not self._shown_in(checked):
            if given.get("unit"):
                raise InvalidMethod("Its values can't be shown in that unit")
            # Values of another kind now: the unit of the one before isn't one of theirs
            checked["unit"] = ""
        for one in checked.get("others", ()):
            if one["unit"] and not self._shown_in(one):
                one["unit"] = ""
        return checked

    def _shown_in(self, values: Mapping[str, Any]) -> bool:
        """Whether values of a kind can be shown in the unit that's set for them."""
        try:
            units = self.units_for(values["kind"], bool(values.get("difference")))
        except UnitError:
            return False
        return not values["on_off"] and values["unit"] in units

    @staticmethod
    def _build(row: db.Method) -> methods.Method:
        return build(row.type, row.id, row.name, row.options, [(step.id, step.options) for step in row.steps])

    def _every(self, rows: list[db.Method]) -> dict[str, methods.Method]:
        """Every method that's stored as one is. One that isn't is left out: to what holds it, it isn't there."""
        every = {}
        for row in rows:
            try:
                every[row.id] = self._build(row)
            except InvalidMethod:
                continue
        return every

    def _fault(self, method: methods.Method, every: Mapping[str, methods.Method]) -> str:
        """Why a method can't be used as it is, with the methods there are, or nothing."""
        try:
            methods.check(method)
            for kind in _kinds(method):
                self._registry.units.kind(kind)
            methods.check_laid(method, every)
        except (MethodError, UnitError) as error:
            return str(error)
        return ""

    def _wrong(self, method: methods.Method, every: Mapping[str, methods.Method]) -> InvalidMethod | None:
        """Why a method can't be saved like that, with the methods there are, or None."""
        try:
            methods.check(method)
            for kind in _kinds(method):
                try:
                    self._registry.units.kind(kind)
                except UnitError:
                    return InvalidMethod("Choose a kind of measurement that there is")
            methods.check_laid(method, every)
        except MethodError as error:
            return InvalidMethod(str(error), error.row)
        return None

    def _save(
        self,
        session: Session,
        row: db.Method,
        was: Mapping[str, methods.Method],
        before: methods.Method | None,
        new: bool = False,
    ) -> None:
        """Checks a method that's been changed, with the others, and writes who it uses.

        One that couldn't be used before the change (a restored database can hold one, wrong in more than
        one place) is saved all the same: its settings and its rows are changed by calls of their own, so
        it's mended a part at a time. What's written was checked by itself, and the answer's ``fault`` says
        what's still wrong.

        :param was: every method as it was before this change
        :param before: this one as it was, or None for a new one or one that couldn't be built
        """
        session.flush()
        mending = not new and (before is None or bool(self._fault(before, was)))
        try:
            now = self._build(row)
        except InvalidMethod:
            if mending:
                return
            raise
        every = {**was, now.id: now}
        wrong_now = self._wrong(now, every)
        if wrong_now is not None and not mending:
            raise wrong_now
        for holder in was.values():
            # Refused only when this change breaks what holds it: one that was unsound already doesn't
            # stop a change to what it holds
            if holder.id == now.id or now.id not in _held(holder) or self._fault(holder, was):
                continue
            wrong = self._fault(holder, every)
            if wrong:
                raise InvalidMethod(f"'{holder.name}' uses it: {wrong}")
        if isinstance(now, Program) and (methods.can_stand(now) or methods.is_told(now) or now.others) and not mending:
            # Steps that wait for the measurement: who runs it has to know that, and hold it close enough. And what
            # goes by one of its other values needs that one.
            had = waiting.program_problems(session, self._registry, now, was.get)
            for device_id, problem in waiting.program_problems(session, self._registry, now, every.get).items():
                if device_id not in had:
                    raise InvalidMethod(problem)
        # Checked always, also while mending: a row that says who uses what has to point at a method
        # that's there, or the database refuses the whole save without a word for the user
        there = set(session.scalars(select(db.Method.id)))
        wanted = {}
        for number, entry in enumerate(now.laid, 1):
            if entry.method not in there:
                raise InvalidMethod(f"Entry {number}: the method isn't there any more", number)
            wanted[f"laid.{entry.id}"] = entry.method
        for number, step in enumerate(now.steps if isinstance(now, Program) else (), 1):
            if step.does is not Does.FOLLOW:
                continue
            if not step.schedule:
                raise InvalidMethod(f"Step {number} follows a schedule, and none is picked", number)
            if step.schedule not in there:
                raise InvalidMethod(f"Step {number}: the schedule isn't there any more", number)
            wanted[f"step.{step.id}"] = step.schedule
        for reference in list(row.references):
            target = wanted.pop(reference.option, None)
            if target is None:
                row.references.remove(reference)
            elif reference.to_method_id != target:
                reference.to_method_id = target
        for option, target in wanted.items():
            row.references.append(db.Reference(option=option, to_method_id=target))
        session.flush()

    @staticmethod
    def _uses(session: Session, row: db.Method) -> list[Use]:
        """What uses a method, other than itself."""
        found = session.scalars(
            select(db.Reference).where(db.Reference.to_method_id == row.id).order_by(db.Reference.id)
        )
        uses = []
        for reference in found:
            if reference.from_method_id == row.id:
                continue
            owner_kind, owner = _owner(reference)
            name = owner.name or f"a {getattr(owner, 'module', owner_kind)} {owner_kind}"
            option = _where(owner, reference.option) if isinstance(owner, db.Method) else reference.option
            uses.append(Use(owner_kind, owner.id, name, option, "method", row.id))
        return uses

    def _info(self, row: db.Method, every: Mapping[str, methods.Method], names: Mapping[str, str]) -> MethodInfo:
        fault = ""
        built = every.get(row.id)
        if built is None:
            try:
                self._build(row)
            except InvalidMethod as error:
                fault = str(error)
        else:
            fault = self._fault(built, every)
        entries = [entry for entry in row.options.get("laid", []) if isinstance(entry, Mapping)]
        return MethodInfo(
            id=row.id,
            type=row.type,
            name=row.name,
            settings={key: value for key, value in row.options.items() if key != "laid"},
            rows=tuple(RowInfo(step.id, dict(step.options)) for step in row.steps),
            laid=tuple(
                LaidInfo(
                    str(entry.get("id", "")),
                    str(entry.get("how", "")),
                    str(entry.get("method", "")),
                    names.get(str(entry.get("method", "")), ""),
                    str(entry.get("finished", "")),
                )
                for entry in entries
            ),
            fault=fault,
        )

    def _info_after(self, session: Session, method_id: str) -> MethodInfo:
        session.flush()
        session.expire_all()
        rows = self._rows(session)
        names = {row.id: row.name for row in rows}
        return self._info(self._one(rows, method_id), self._every(rows), names)


_DEFAULTS: Mapping[str, Any] = {"on_off": False, "kind": "", "difference": False}


def _kinds(method: methods.Method) -> list[str]:
    """The kinds of measurement a method's values are of."""
    others = [one.kind for one in method.others] if isinstance(method, Program) else []
    return [kind for kind in (method.kind, *others) if kind]


def _last(rows: Sequence[db.Method]) -> int:
    """The place after the last: after a delete, the count is a place that's taken."""
    return max((row.position for row in rows), default=-1) + 1


def _where(owner: db.Method, key: str) -> str:
    """Where a method uses another, as a person finds it: the step by its number and name, or that it's
    laid over it. The reference's own key has the row's ID, which nobody reads."""
    part, _, part_id = key.partition(".")
    if part == "step":
        for index, step in enumerate(owner.steps):
            if step.id == part_id:
                name = str(step.options.get("name") or "")
                return f"step {index + 1}" + (f", {name}" if name else "")
    return "laid over it"


def _name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ServiceError("A method needs a name")
    if len(name.strip()) > NAME_MAX:
        raise ServiceError(f"A method's name has at most {NAME_MAX} characters")
    return name.strip()
