"""Setting something whole up with a Blueprint: its questions, what follows from the answers, adding it, and
taking it away again.

A setup is a draft first: the answers are kept while someone goes through the pages, and nothing is there yet.
``look()`` says what would be added, by adding it and taking that back at once: so the summary is what's added then,
with the same checks. What's added are ordinary devices and dashboards, all of them or none.
"""

import contextlib
import copy
import hashlib
import json
import logging
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, NoReturn

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from mycodo.db import Database, DeviceKind, Setup, SetupPiece
from mycodo.db.base import utcnow
from mycodo.registry import InvalidOptions, LoadedModule, Registry
from mycodo.registry import options as option_tools
from mycodo.registry.blueprints import EQUIPMENT, Blueprint, Blueprints, BlueprintWidget, Item, Row, referred
from mycodo.registry.options import REFERENCES
from mycodo.services.dashboards import DashboardInfo, DashboardService
from mycodo.services.devices import NAME_MAX, DeviceInfo, DeviceService, InUse, NotAllowed, NotFound, ServiceError, Use
from mycodo.widgets import COLUMNS

# What becomes of something a Blueprint would add
ADD, USE, OUT, THERE = "add", "use", "leave_out", "there"
# The order they're activated in: what's read and switched is there before what does it
ACTIVATED = (DeviceKind.OUTPUT, DeviceKind.INPUT, DeviceKind.ACTION, DeviceKind.FUNCTION)
SETUPS_MOST = 200

logger = logging.getLogger(__name__)


class CantAdd(ServiceError):
    """Something of it can't be added, so none of it was. ``problems`` says what, by its name in the Blueprint
    ("" for all of it)."""

    def __init__(self, problems: Mapping[str, str]) -> None:
        super().__init__("; ".join(problems.values()))
        self.problems = dict(problems)


@dataclass(frozen=True, slots=True)
class PieceInfo:
    """A device or a dashboard of a setup."""

    part: str
    name: str
    device_id: str | None
    dashboard_id: str | None
    # False for a device that was there before
    added: bool


@dataclass(frozen=True, slots=True)
class SetupInfo:
    id: str
    name: str
    blueprint_id: str
    blueprint_version: str
    group_id: str | None
    answers: Mapping[str, Any]
    draft: Mapping[str, Any] | None
    created_at: datetime
    # None: nothing of it is there yet
    added_at: datetime | None
    pieces: tuple[PieceInfo, ...]

    @property
    def parts(self) -> list[str]:
        """The parts that are there."""
        return list(self.answers.get("parts", ())) if self.added_at else []


@dataclass(frozen=True, slots=True)
class New:
    """A new device that can be what a question asks for: a module, and which of its channels."""

    module: str
    channel: int
    # The module's name, and the channel's where it has several that fit
    name: str


@dataclass
class Planned:
    """One device of a plan."""

    # Its name in the Blueprint's file, or the question that asked for it
    name: str
    part: str
    kind: str
    module_id: str
    module: LoadedModule | None
    title: str
    about: str = ""
    # add, use, leave_out or there, and why it's left out or can't be added
    take: str = ADD
    why: str = ""
    problem: str = ""
    # What its options are set to, with what stands for other devices (Stands). And whether the user changed them
    options: dict[str, Any] = field(default_factory=dict)
    changed: bool = False
    # The same with everything that wasn't set at its default, as a form has it: what isn't there yet is chosen
    # there as "@heat.0". And as it was before the user changed anything. Then what's wrong with an option.
    values: dict[str, Any] = field(default_factory=dict)
    begins: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    period: float | None = None
    parent: str = ""
    action_list: str = ""
    optional: bool = True
    can_be_tried: bool = False
    # What came of trying it with these options: {"works": True, "said": ...}. None: it wasn't tried
    tried: Mapping[str, Any] | None = None
    # The device that's used in its place, and those that could be
    device: DeviceInfo | None = None
    instead: list[DeviceInfo] = field(default_factory=list)
    # Settings it still needs before it can be activated, as its page calls them
    missing: list[str] = field(default_factory=list)

    @property
    def is_there(self) -> bool:
        return self.take != OUT and not self.problem


@dataclass(frozen=True, slots=True)
class PlannedWidget:
    kind: str
    name: str
    place: tuple[int, int, int, int]
    options: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class PlannedDashboard:
    part: str
    name: str
    widgets: tuple[PlannedWidget, ...]


@dataclass
class Plan:
    """What follows from a Blueprint and the answers."""

    blueprint: Blueprint
    name: str
    parts: list[str]
    questions: list[Mapping[str, Any]]
    answers: dict[str, Any]
    devices: list[Planned] = field(default_factory=list)
    dashboards: list[PlannedDashboard] = field(default_factory=list)
    # What's wrong with an answer, by the question. And with all of it
    errors: dict[str, str] = field(default_factory=dict)
    problem: str = ""

    @property
    def problems(self) -> dict[str, str]:
        found = {one.name: f"{one.title}: {one.problem}" for one in self.devices if one.problem}
        labels = {str(one["id"]): str(one.get("label", one["id"])) for one in self.questions}
        found |= {name: f"{labels.get(name, name)}: {wrong}" for name, wrong in self.errors.items()}
        return found | ({"": self.problem} if self.problem else {})

    def device(self, name: str) -> Planned | None:
        return next((one for one in self.devices if one.name == name), None)


@dataclass(frozen=True, slots=True)
class Going:
    """What removing a setup, or some of its parts, takes away."""

    devices: tuple[DeviceInfo, ...]
    # Dashboards, each as its ID and its name
    dashboards: tuple[tuple[str, str], ...]
    # Those of its devices that stay: another part uses them, or they were there before
    staying: tuple[DeviceInfo, ...]
    # What else uses what goes
    uses: tuple[Use, ...]


@dataclass(frozen=True, slots=True)
class Stands:
    """In a plan's options: what stands for something of another device of the plan, until that has an ID."""

    target: str
    name: str
    channel: int = 0
    # The kinds of measurement that are meant, where the channel has several
    kinds: tuple[str, ...] = ()


_POINTS = re.compile(r"@(\w+)\.([0-9]{1,4})(?::([\w,]+))?")


class _LeftOut(Exception):
    """What's referred to isn't there, with why."""


class _TakenBack(Exception):
    """Raised at the end of a look: nothing of it is saved."""


class _BadBlueprint(ServiceError):
    """Something in a Blueprint's file that its check let through, and that can't be done."""


@contextlib.contextmanager
def _of_its_file(blueprint_id: str) -> Iterator[None]:
    """What nobody expected while a plan is made comes from the Blueprint's file: it's said, and it's a problem of
    this Blueprint only."""
    try:
        yield
    except (ServiceError, _TakenBack):
        raise
    except (ArithmeticError, AttributeError, LookupError, RecursionError, TypeError, ValueError) as error:
        logger.exception("The Blueprint %s can't be used", blueprint_id)
        said = f"{type(error).__name__}: {error}"[:300]
        raise _BadBlueprint(f"Something in this Blueprint can't be used: {said}") from error


class SetupService:
    def __init__(
        self,
        database: Database,
        registry: Registry,
        blueprints: Blueprints,
        devices: DeviceService,
        dashboards: DashboardService,
    ) -> None:
        self._database, self._registry, self.blueprints = database, registry, blueprints
        self._devices, self._dashboards = devices, dashboards

    # What there is

    def all(self) -> list[SetupInfo]:
        with self._database.read() as session:
            rows = session.scalars(select(Setup).order_by(Setup.created_at, Setup.id).options(*_WHOLE))
            return [_info(row) for row in rows]

    def get(self, setup_id: str) -> SetupInfo:
        with self._database.read() as session:
            return _info(self._row(session, setup_id))

    def blueprint(self, blueprint_id: str) -> Blueprint:
        found = self.blueprints.find(blueprint_id)
        if found is None:
            raise NotFound(f"There's no Blueprint {blueprint_id}")
        return found

    # Answering

    def begin(self, blueprint_id: str) -> SetupInfo:
        """A draft with nothing answered. One that was left unanswered is taken again."""
        blueprint = self.blueprint(blueprint_id)
        with self._database.write() as session:
            rows = list(session.scalars(select(Setup).options(*_WHOLE)))
            fresh = {"name": _free(blueprint.name, [row.name for row in rows]), "parts": _chosen(blueprint)}
            for row in rows:
                if row.added_at is None and row.blueprint == blueprint_id and set(row.draft or {}) <= {"name", "parts"}:
                    return _info(row)
            if len(rows) >= SETUPS_MOST:
                raise ServiceError(f"There can be {SETUPS_MOST} setups at most")
            made = Setup(
                name=fresh["name"], blueprint=blueprint_id, blueprint_version=blueprint.version, answers={}, draft=fresh
            )
            session.add(made)
            session.flush()
            return _info(made)

    def begin_more(self, setup_id: str, parts: Sequence[str]) -> SetupInfo:
        """Answer the questions of more parts of a setup that's there."""
        with self._database.write() as session:
            row = self._row(session, setup_id)
            blueprint, there = self.blueprint(row.blueprint), _info(row).parts
            wanted = [part.id for part in blueprint.parts if part.id in parts and part.id not in there]
            if row.added_at is None or not wanted:
                raise ServiceError("Choose a part that isn't there yet")
            row.draft = {"parts": wanted, "answers": copy.deepcopy(row.answers.get("answers", {}))}
            session.flush()
            return _info(row)

    def answer(
        self,
        setup_id: str,
        *,
        name: str | None = None,
        parts: Sequence[str] | None = None,
        answers: Mapping[str, Any] | None = None,
        devices: Mapping[str, Mapping[str, Any] | None] | None = None,
    ) -> SetupInfo:
        """Keep some answers, and leave the rest as it is. They're checked by ``look()``.

        :param answers: by the question. A new device for one that asks for equipment is
            {"new": module, "channel": number}
        :param devices: what's chosen for a device, by its name in the file: "take", "device", "options", "name" and
            "tried", of which those that aren't given stay. None: as it was at the beginning
        """
        with self._database.write() as session:
            row = self._row(session, setup_id)
            if row.draft is None:
                raise ServiceError("This has been added. Its devices are changed on their own pages")
            draft = copy.deepcopy(row.draft)
            blueprint = self.blueprint(row.blueprint)
            if name is not None:
                draft["name"] = _name(name)
                if row.added_at is None:
                    row.name = draft["name"]
            if parts is not None:
                there = _info(row).parts
                draft["parts"] = [part.id for part in blueprint.parts if part.id in parts and part.id not in there]
            if answers is not None:
                asked = {str(one["id"]) for one in blueprint.questions_of([part.id for part in blueprint.parts])}
                before = draft.get("answers", {})
                for question, value in answers.items():
                    new = value.get("new") if isinstance(value, Mapping) else None
                    old = before.get(question)
                    if new != (old.get("new") if isinstance(old, Mapping) else None):
                        # Another device: what was set for the one before isn't for it
                        draft.get("devices", {}).pop(question, None)
                draft["answers"] = before | {key: one for key, one in answers.items() if key in asked}
            for device, chosen in (devices or {}).items():
                kept = draft.setdefault("devices", {})
                if chosen is None:
                    kept.pop(device, None)
                else:
                    kept[device] = kept.get(device, {}) | dict(chosen)
            row.draft = json.loads(json.dumps(draft))
            session.flush()
            return _info(row)

    def set_device(
        self,
        setup_id: str,
        name: str,
        options: Mapping[str, Any],
        title: str | None = None,
        edit_code: bool = False,
    ) -> None:
        """Change the options one of its devices is added with. What's as the Blueprint has it isn't kept: it
        follows when an answer is changed later.

        :param options: all of them, as ``Planned.values`` has them. A password or key that's None stays as it is
        :param title: what it's called. None: as it is
        :param edit_code: whether this user may change Python code. It's refused here, and not only when it's added:
            that can be done by someone else, who doesn't see whose code it is
        """
        planned = self._plan(self.get(setup_id)).device(name)
        if planned is None or planned.module is None:
            raise NotFound("This isn't added with these answers")
        options = dict(options)
        for declared in planned.module.options:
            option = declared["id"]
            if declared["type"] == "secret" and options.get(option) is None:
                options[option] = planned.values.get(option)
            changes = option in options and options[option] != planned.values.get(option)
            if declared["type"] == "code" and changes and not edit_code:
                raise NotAllowed("Changing Python code needs the permission to edit code")
        changed = {key: value for key, value in options.items() if value != planned.begins.get(key)}
        self.answer(setup_id, devices={name: {"options": changed} | ({"name": _name(title)} if title else {})})

    def forget(self, setup_id: str) -> None:
        """End a draft. What's there already stays."""
        with self._database.write() as session:
            row = self._row(session, setup_id)
            if row.added_at is None:
                session.delete(row)
            else:
                row.draft = None

    # What follows from the answers

    def offered(self, question: Mapping[str, Any]) -> list[New]:
        """The new devices that can be what a question for equipment asks for: all modules that measure that, or
        switch that."""
        kind = EQUIPMENT.get(str(question.get("type")))
        found = []
        for module in self._registry.all(kind) if kind is not None else ():
            if kind == DeviceKind.OUTPUT:
                wanted = question.get("types") or ()
                fitting = [one for one in module.declaration.get("channels", ()) if not wanted or one["type"] in wanted]
            else:
                wanted = question.get("kinds") or ()
                declared = module.declaration.get("measurements", ())
                fitting = [one for one in declared if not wanted or one["kind"] in wanted]
            for one in fitting:
                own = one.get("name") or (f"channel {one['channel']}" if len(fitting) > 1 else "")
                found.append(New(module.id, one["channel"], f"{module.name}, {own}" if own else module.name))
        return found

    def look(self, setup_id: str, edit_code: bool = False) -> Plan:
        """What would be added with the answers so far, and what's in the way. Nothing is."""
        plans = []
        info = self.get(setup_id)

        def do() -> NoReturn:
            plans.append(self._plan(self.get(setup_id)))
            with _of_its_file(info.blueprint_id):
                self._add(plans[-1], None, edit_code)
            raise _TakenBack

        try:
            self._devices.together(do)
        except _TakenBack:
            return plans[-1]
        except _BadBlueprint as error:
            blueprint, draft = self.blueprint(info.blueprint_id), info.draft or {}
            parts = [part.id for part in blueprint.parts if part.id in draft.get("parts", ())]
            return Plan(blueprint, info.name, parts, blueprint.questions_of(parts), {}, problem=str(error))

    def add(self, setup_id: str, edit_code: bool = False) -> SetupInfo:
        """Add all of it: its devices, not active yet, and its dashboards. Raises CantAdd, and nothing is then."""

        def do() -> SetupInfo:
            info = self.get(setup_id)
            if info.draft is None:
                raise ServiceError("This has been added already")
            plan = self._plan(info)
            with _of_its_file(info.blueprint_id):
                self._add(plan, info, edit_code)
            if plan.problems:
                raise CantAdd(plan.problems)
            return self.get(setup_id)

        return self._devices.together(do)

    def _plan(self, info: SetupInfo) -> Plan:
        blueprint, draft = self.blueprint(info.blueprint_id), dict(info.draft or {})
        parts = [part.id for part in blueprint.parts if part.id in draft.get("parts", ())]
        known = info.answers.get("answers", {})
        # What's for all parts and was answered isn't asked again. What was left empty is: this part can need it
        questions = [one for one in blueprint.questions_of(parts) if known.get(one["id"]) in (None, "", [])]
        plan = Plan(blueprint, str(draft.get("name") or info.name), parts, questions, {})
        everything = blueprint.questions_of([*info.parts, *parts])
        given = known | draft.get("answers", {})
        with _of_its_file(blueprint.id):
            plan.answers, plan.errors = _answers(everything, given)
            if not parts:
                plan.problem = "Choose at least one of its parts"
            return _Planner(self, plan, info, everything, draft.get("devices", {})).make()

    # Adding it

    def _add(self, plan: Plan, info: SetupInfo | None, edit_code: bool) -> None:
        """Add what's planned, in a write that's open. What can't be is noted in the plan.

        :param info: the setup it's for. None: it's only looked at
        """
        made = {one.name: one.device for one in plan.devices if one.device is not None}
        titles = {one.name: one.title for one in plan.devices}
        group = self._group_for(plan, info)
        for one in plan.devices:
            if one.take != ADD or one.problem:
                continue
            try:
                for name in sorted(_stood_for(one.options) | ({one.parent} if one.parent else set())):
                    if name not in made:
                        raise _LeftOut(f"It needs {titles.get(name, name)}, which can't be added")
                parent = made[one.parent].id if one.parent else None
                options = _settled(one.options, made)
                device = self._devices.add(
                    one.kind,
                    one.module_id,
                    name=one.title,
                    parent_id=parent,
                    options=options,
                    edit_code=edit_code and one.changed,
                    group_id=None if parent else group,
                    action_list=one.action_list,
                )
                if one.period is not None:
                    device = self._devices.update(device.id, period=one.period)
                made[one.name] = device
            except InvalidOptions as error:
                one.problem, one.errors = _in_words(error, one.module), dict(error.errors)
            except (ServiceError, _LeftOut) as error:
                one.problem = str(error)
        boards = []
        for board in plan.dashboards:
            try:
                made_board = self._dashboards.add(board.name)
                for widget in board.widgets:
                    options = _settled(widget.options, made)
                    self._dashboards.add_widget(made_board.id, widget.kind, widget.name, options, widget.place)
                boards.append((board.part, made_board.id))
            except (InvalidOptions, ServiceError, _LeftOut) as error:
                if not plan.problems:
                    plan.problem = f"The dashboard {board.name} can't be added: {error}"
        if info is not None and not plan.problems:
            self._keep(plan, info, group, made, boards)

    def _group_for(self, plan: Plan, info: SetupInfo | None) -> str | None:
        """The group its devices go into: the one it has, or a new one with its name."""
        if not any(one.take == ADD and one.kind != DeviceKind.ACTION for one in plan.devices):
            return info.group_id if info else None
        if info is not None and info.group_id is not None:
            return info.group_id
        return self._devices.add_group(plan.name).id

    def _keep(
        self,
        plan: Plan,
        info: SetupInfo,
        group: str | None,
        made: Mapping[str, DeviceInfo],
        boards: Sequence[tuple[str, str]],
    ) -> None:
        """Remember what belongs to it, and the answers. Not the settings of its devices: those have them."""
        with self._database.write() as session:
            row = self._row(session, info.id)
            place = len(row.pieces)
            for one in plan.devices:
                if one.take in (ADD, USE):
                    device_id = made[one.name].id
                    row.pieces.append(
                        SetupPiece(
                            position=place, part=one.part, name=one.name, device_id=device_id, added=one.take == ADD
                        )
                    )
                    place += 1
            for part, dashboard_id in boards:
                row.pieces.append(SetupPiece(position=place, part=part, name="dashboard", dashboard_id=dashboard_id))
                place += 1
            row.name, row.group_id, row.draft = plan.name, group, None
            row.blueprint_version, row.added_at = plan.blueprint.version, row.added_at or utcnow()
            for one in plan.devices:
                # A new device for a question is one that's there from now on
                if isinstance(plan.answers.get(one.name), Mapping) and "new" in plan.answers[one.name]:
                    stands = Stands(*_target(one.kind), one.name, int(plan.answers[one.name].get("channel", 0)))
                    plan.answers[one.name] = _settled(stands, made)
            row.answers = {"parts": [*info.parts, *plan.parts], "answers": json.loads(json.dumps(plan.answers))}

    # Taking it away

    def going(self, setup_id: str, parts: Collection[str] | None = None) -> Going:
        """What goes when it's removed.

        :param parts: only these, and what's only for them. None: all of it
        """
        info = self.get(setup_id)
        gone, staying = self._parted(info, parts)
        devices = {one.id: one for one in self._devices.all()}
        ids = {str(one.device_id) for one in gone if one.device_id}
        going = [devices[one] for one in ids if one in devices]
        # Its Actions, and those a user added to one of these, go with it
        ids |= {one.id for one in devices.values() if one.parent_id in ids}
        boards = [self._dashboards.get(str(one.dashboard_id)) for one in gone if one.dashboard_id]
        widgets = {widget.id for board in boards for widget in board.widgets}
        uses = [
            use
            for one in going
            for use in self._devices.used_by(one.id)
            if use.owner_id not in (ids if use.owner_kind == "device" else widgets)
        ]
        order = [one.device_id for one in info.pieces]
        return Going(
            tuple(sorted(going, key=lambda one: order.index(one.id))),
            tuple((board.id, board.name) for board in boards),
            tuple(devices[str(one.device_id)] for one in staying if one.device_id in devices),
            tuple(uses),
        )

    def remove(self, setup_id: str, parts: Collection[str] | None = None, clear_uses: bool = False) -> Going:
        """Delete what it added, and the setup when nothing of it is left. Gives what went.

        :param clear_uses: also when something else uses it, whose options are emptied then
        """

        def do() -> Going:
            info, going = self.get(setup_id), self.going(setup_id, parts)
            if going.uses and not clear_uses:
                raise InUse(info.name, list(going.uses))
            for dashboard_id, _ in going.dashboards:
                self._dashboards.delete(dashboard_id)
            for device in sorted(going.devices, key=lambda one: one.kind != DeviceKind.ACTION):
                self._devices.delete(device.id, clear_uses=True)
            left = [part for part in info.parts if parts is not None and part not in parts]
            with self._database.write() as session:
                row = self._row(session, setup_id)
                if left:
                    gone, _ = self._parted(info, parts)
                    went = {(one.part, one.name) for one in gone}
                    row.pieces = [piece for piece in row.pieces if (piece.part, piece.name) not in went]
                    row.answers = {**row.answers, "parts": left}
                    row.draft = None
                else:
                    session.delete(row)
                session.flush()
            if not left and info.group_id is not None:
                group = next(
                    (one for one in self._devices.arrangement() if one.group and one.group.id == info.group_id), None
                )
                if group is not None and not any(group.devices.values()):
                    self._devices.delete_group(info.group_id)
            return going

        return self._devices.together(do)

    def _parted(self, info: SetupInfo, parts: Collection[str] | None) -> tuple[list[PieceInfo], list[PieceInfo]]:
        """What goes with these parts, and what stays."""
        gone = [one for one in info.pieces if parts is None or one.part in parts]
        if parts is not None:
            blueprint, left = self.blueprints.find(info.blueprint_id), [one for one in info.parts if one not in parts]
            if not left:
                gone = list(info.pieces)
            elif blueprint is not None:
                # What's for all parts goes when none that's left uses it. Without the file that isn't known
                needed = needed_by(blueprint, left)
                gone += [one for one in info.pieces if not one.part and one.device_id and one.name not in needed]
        gone = [one for one in gone if one.added]
        return gone, [one for one in info.pieces if one not in gone]

    @staticmethod
    def _row(session: Session, setup_id: str) -> Setup:
        row = session.scalar(select(Setup).where(Setup.id == setup_id).options(*_WHOLE))
        if row is None:
            raise NotFound("There's no such setup")
        return row

    def there(self, info: SetupInfo) -> dict[str, DeviceInfo]:
        """The devices of a setup that are there, by what the Blueprint calls them."""
        devices = {one.id: one for one in self._devices.all()}
        return {one.name: devices[one.device_id] for one in info.pieces if one.device_id and one.device_id in devices}

    def added(self, info: SetupInfo) -> list[DeviceInfo]:
        """The devices of a setup that it added, and that are there: not those that were there before."""
        there = self.there(info)
        return [there[one.name] for one in info.pieces if one.added and one.name in there]

    def dashboards_of(self, info: SetupInfo) -> list[DashboardInfo]:
        ids = {one.dashboard_id for one in info.pieces if one.dashboard_id}
        return [one for one in self._dashboards.all() if one.id in ids]

    def module(self, kind: str, module_id: str) -> LoadedModule | None:
        return self._registry.find(kind, module_id)

    def like(self, module: LoadedModule) -> list[DeviceInfo]:
        """The devices there are of a module."""
        return [one for one in self._devices.all(module.kind) if one.module == module.id]


_WHOLE = (selectinload(Setup.pieces),)


class _Planner:
    """Works out one plan. Reads only."""

    def __init__(
        self,
        service: SetupService,
        plan: Plan,
        info: SetupInfo,
        questions: Sequence[Mapping[str, Any]],
        chosen: Mapping[str, Mapping[str, Any]],
    ) -> None:
        self._service, self._plan, self._info = service, plan, info
        self._questions, self._chosen = {str(one["id"]): one for one in questions}, chosen
        self._shown = option_tools.shown_options(questions, plan.answers)
        self._there = service.there(info)
        self._by_name: dict[str, Planned] = {}

    def make(self) -> Plan:
        plan, blueprint = self._plan, self._plan.blueprint
        needed = needed_by(blueprint, plan.parts)
        for question in plan.questions:
            self._equipment(question)
        for part, item in _in_order(blueprint.items_of(plan.parts), plan):
            if part or item.name in needed:
                self._item(part, item)
        for one in blueprint.parts:
            if one.id in plan.parts and one.rows:
                name = one.dashboard or (one.name if blueprint.has_parts else "")
                called = plan.name if not name else f"{plan.name}: {name}"
                widgets = tuple(self._widgets(one.rows))
                if widgets:
                    plan.dashboards.append(PlannedDashboard(one.id, called[:NAME_MAX], widgets))
        plan.devices = list(self._by_name.values())
        return plan

    def _equipment(self, question: Mapping[str, Any]) -> None:
        """A new device that was chosen for a question."""
        name = str(question["id"])
        answer, kind = self._plan.answers.get(name), EQUIPMENT.get(question["type"])
        if kind is None or not isinstance(answer, Mapping) or "new" not in answer or name not in self._shown:
            return
        module, channel = self._service.module(kind, str(answer["new"])), answer.get("channel", 0)
        title = str(self._chosen.get(name, {}).get("name") or (module.name if module else answer["new"]))
        planned = Planned(name, "", kind, str(answer["new"]), module, title, optional=False)
        planned.about = f"For “{question.get('label', name)}”"
        part = next((part for part in self._plan.blueprint.parts if question in part.questions), None)
        planned.part = part.id if part else ""
        self._by_name[name] = planned
        fitting = {(one.module, one.channel) for one in self._service.offered(question)}
        if module is None or not isinstance(channel, int) or (module.id, channel) not in fitting:
            planned.problem = "This can't be what's asked for: choose another one"
            return
        self._set(planned, {})
        planned.can_be_tried = kind == DeviceKind.INPUT

    def _item(self, part: str, item: Item) -> None:
        plan = self._plan
        if item.name in self._there:
            device = self._there[item.name]
            module = self._service.module(device.kind, device.module)
            self._by_name[item.name] = Planned(
                item.name, part, device.kind, device.module, module, device.name, item.about, take=THERE, device=device
            )
            return
        if not self._holds(item.only_if):
            return
        chosen, module = self._chosen.get(item.name, {}), self._service.module(item.kind, item.module)
        title = str(chosen.get("name") or item.title or (module.name if module else item.module))
        planned = Planned(item.name, part, item.kind, item.module, module, title, item.about)
        planned.optional, planned.parent, planned.action_list = item.optional, item.parent, item.action_list
        self._by_name[item.name] = planned
        if item.optional and chosen.get("take") == OUT:
            planned.take, planned.why = OUT, "You left it out"
        elif module is None:
            planned.problem = f"The module {item.module} isn't installed"
            if item.optional:
                planned.take, planned.why, planned.problem = OUT, planned.problem, ""
        if module is None:
            return
        try:
            if item.parent:
                self._need(item.parent)
            options = {name: self._resolved(value) for name, value in item.options.items()}
            for option in module.options:
                if option["id"] in options and option["type"] in ("code", "secret"):
                    planned.problem = f"A Blueprint can't set {option.get('label', option['id'])}: only you can"
                    return
            period = plan.answers.get(item.period["answer"]) if isinstance(item.period, Mapping) else item.period
            planned.period = float(period) if period else None
            self._set(planned, options)
        except _LeftOut as error:
            planned.take, planned.why = OUT, str(error)
            return
        planned.can_be_tried = item.tried and not _stands_in(planned.options)
        if item.kind != DeviceKind.ACTION and planned.take != OUT:
            self._instead(planned, chosen)

    def _instead(self, planned: Planned, chosen: Mapping[str, Any]) -> None:
        """A device that's there already can be used in its place."""
        assert planned.module is not None
        used = {device.id for device in self._there.values()}
        planned.instead = [one for one in self._service.like(planned.module) if one.id not in used]
        wanted = chosen.get("device")
        if chosen.get("take") == USE:
            planned.device = next((one for one in planned.instead if one.id == wanted), None)
        elif "take" not in chosen and not planned.changed and not _stands_in(planned.options):
            # The same is there already: it isn't measured twice
            planned.device = next((one for one in planned.instead if _alike(planned, one)), None)
        if planned.device is not None:
            planned.take = USE

    def _set(self, planned: Planned, options: dict[str, Any]) -> None:
        """Its options: as the file has them, with what the user changed."""
        assert planned.module is not None
        chosen = self._chosen.get(planned.name, {})
        changed = chosen.get("options") or {}
        planned.changed, planned.begins = bool(changed), self._as_typed(planned.module, options)
        planned.options = options | {name: self._pointed(value) for name, value in changed.items()}
        planned.values = self._as_typed(planned.module, planned.options)
        tried = chosen.get("tried")
        if isinstance(tried, Mapping) and tried.get("of") == tried_with(planned):
            planned.tried = tried
        given = {name: value for name, value in planned.options.items() if not _stands_in(value)}
        try:
            stored = option_tools.to_stored(planned.module.validate(given))
        except InvalidOptions as error:
            planned.problem, planned.errors = _in_words(error, planned.module), dict(error.errors)
            return
        labels = {str(one["id"]): str(one.get("label", one["id"])) for one in planned.module.options}
        missing = option_tools.missing_required(planned.module.options, stored)
        planned.missing = [labels.get(one, one) for one in missing if one not in planned.options or one in given]

    def _as_typed(self, module: LoadedModule, options: Mapping[str, Any]) -> dict[str, Any]:
        """Options as a form has them: all of them, with what isn't there yet as text."""
        given = {name: value for name, value in options.items() if not _stands_in(value)}
        try:
            whole = option_tools.to_stored(module.validate(given))
        except InvalidOptions:
            whole = given
        return whole | {name: self._typed(value) for name, value in options.items() if name not in given}

    def _typed(self, value: Any) -> Any:
        if isinstance(value, Stands):
            device = self._by_name[value.name].device
            if device is not None:
                return _settled(value, {value.name: device})
            kinds = f":{','.join(value.kinds)}" if value.kinds else ""
            return {value.target: f"@{value.name}.{value.channel}{kinds}"}
        if isinstance(value, Mapping):
            return {name: self._typed(one) for name, one in value.items()}
        return [self._typed(one) for one in value] if isinstance(value, list) else value

    def _pointed(self, value: Any) -> Any:
        """The other way: what a form has, with Stands. Raises _LeftOut when it's not there any more."""
        if isinstance(value, Mapping):
            if len(value) == 1:
                ((target, name),) = value.items()
                if target in REFERENCES and isinstance(name, str) and (found := _POINTS.fullmatch(name)):
                    self._need(found[1])
                    return Stands(target, found[1], int(found[2]), tuple(found[3].split(",")) if found[3] else ())
            return {name: self._pointed(one) for name, one in value.items()}
        return [self._pointed(one) for one in value] if isinstance(value, list) else copy.deepcopy(value)

    def _holds(self, condition: Mapping[str, Any] | None) -> bool:
        if condition is None:
            return True
        name = str(condition["answer"])
        value = self._plan.answers.get(name) if name in self._shown else None
        return bool(value in condition["in"] if "in" in condition else value == condition["equals"])

    def _need(self, name: str) -> Planned:
        """Something else of the file. Raises _LeftOut when it isn't there."""
        found = self._by_name.get(name)
        if found is None:
            raise _LeftOut("It needs something that isn't added with these answers")
        if not found.is_there:
            how = "is left out" if found.take == OUT else "can't be added"
            raise _LeftOut(f"It needs {found.title}, which {how}")
        return found

    def _resolved(self, value: Any) -> Any:
        """A value of the file with the answers in it, and Stands for other devices. Raises _LeftOut when it's
        nothing without what's left out."""
        if isinstance(value, Mapping):
            if set(value) == {"answer"}:
                return self._answered(str(value["answer"]))
            if (named := referred(value)) is not None:
                target, _, channel = named[1].partition(".")
                self._need(target)
                return Stands(named[0], target, int(channel or 0))
            return {name: self._resolved(one) for name, one in value.items()}
        if isinstance(value, list | tuple):
            found, why = [], ""
            for one in value:
                try:
                    found.append(self._resolved(one))
                except _LeftOut as error:
                    why = str(error)
            if why and not found:
                # One line less in a graph is a graph still, and none isn't
                raise _LeftOut(why)
            return found
        return value

    def _answered(self, name: str) -> Any:
        question = self._questions[name]
        value = self._plan.answers.get(name) if name in self._shown else None
        if question["type"] not in EQUIPMENT:
            return value
        if not value:
            raise _LeftOut(f"It needs an answer to “{question.get('label', name)}”")
        if "new" not in value:
            return value
        self._need(name)
        return Stands(question["type"], name, int(value.get("channel", 0)), tuple(question.get("kinds", ())))

    def _widgets(self, rows: Sequence[Row]) -> Iterator[PlannedWidget]:
        """Those that have something to show, where the others leave their room to them."""
        y = 0
        for row in rows:
            there: list[tuple[BlueprintWidget, dict[str, Any]]] = []
            for widget in row.widgets:
                try:
                    if self._holds(widget.only_if):
                        there.append((widget, {name: self._resolved(one) for name, one in widget.options.items()}))
                except _LeftOut:
                    continue
            shares, x = sum(widget.width for widget, _ in there), 0
            for index, (widget, options) in enumerate(there):
                ends = round(COLUMNS * sum(one.width for one, _ in there[: index + 1]) / shares)
                yield PlannedWidget(widget.kind, widget.name, (x, y, ends - x, row.height), options)
                x = ends
            y += row.height if there else 0


def to_try(planned: Planned) -> dict[str, Any]:
    """The options an Input is tried with: what it would use that isn't there yet is left out."""

    def kept(value: Any) -> Any:
        if isinstance(value, Mapping):
            if any(isinstance(value.get(one), str) and value[one].startswith("@") for one in REFERENCES):
                return None
            return {key: kept(one) for key, one in value.items()}
        return [kept(one) for one in value] if isinstance(value, list) else value

    return {key: kept(value) for key, value in planned.values.items()}


def tried_with(planned: Planned) -> str:
    """What a try was of: when it's another, what came of it doesn't count any more. A password isn't in it."""
    said = json.dumps([planned.module_id, planned.values], sort_keys=True, default=str)
    return hashlib.sha256(said.encode()).hexdigest()


def needed_by(blueprint: Blueprint, parts: Collection[str]) -> set[str]:
    """What's for all parts and is there for these: what they refer to, and what no part refers to."""
    shared = {item.name: item for item in blueprint.items}
    every = {part.id: _named_in(part) for part in blueprint.parts}
    waiting = {name for part, names in every.items() if part in parts for name in names}
    waiting |= {name for name in shared if not any(name in names for names in every.values())}
    found: set[str] = set()
    while waiting:
        name = waiting.pop()
        if name in shared and name not in found:
            found.add(name)
            waiting |= _names(shared[name].options) | {shared[name].parent}
        elif name not in shared:
            # A question's: a new device for it is there while a part asks for it
            found.add(name)
    return found


def _named_in(part: Any) -> set[str]:
    found: set[str] = set()
    for item in part.items:
        found |= _names(item.options) | {item.parent}
    for row in part.rows:
        for widget in row.widgets:
            found |= _names(widget.options)
    return found


def _names(value: Any) -> set[str]:
    """The other things of the file that a value names, and the questions."""
    if isinstance(value, Mapping):
        if set(value) == {"answer"}:
            return {str(value["answer"])}
        if (named := referred(value)) is not None:
            return {named[1].partition(".")[0]}
        value = list(value.values())
    return {name for one in value for name in _names(one)} if isinstance(value, list | tuple) else set()


def _in_order(items: Sequence[tuple[str, Item]], plan: Plan) -> list[tuple[str, Item]]:
    """Each after what it refers to."""
    waiting, found, done = list(items), [], set[str]()
    names = {item.name for _, item in items}
    while waiting:
        ready = [
            (part, item)
            for part, item in waiting
            if not ((_names(item.options) | ({item.parent} if item.parent else set())) & names) - done
        ]
        if not ready:
            plan.problem = "Things in this Blueprint need each other in a circle: " + ", ".join(
                item.name for _, item in waiting
            )
            break
        found += ready
        done |= {item.name for _, item in ready}
        waiting = [one for one in waiting if one[1].name not in done]
    return found


def _answers(questions: Sequence[Mapping[str, Any]], given: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """The answers with the defaults of what wasn't answered, and what's wrong with them."""
    asked = {str(one["id"]): one for one in questions}
    given = {name: value for name, value in given.items() if name in asked}
    new = {
        name: dict(value)
        for name, value in given.items()
        if asked[name]["type"] in EQUIPMENT and isinstance(value, Mapping) and "new" in value
    }
    model = option_tools.build_model("answers", questions)
    errors: dict[str, str] = {}
    rest = {name: value for name, value in given.items() if name not in new}
    try:
        found = option_tools.to_stored(option_tools.validate(model, rest))
    except InvalidOptions as error:
        errors = {path.partition(".")[0]: message for path, message in error.errors.items()}
        kept = {name: value for name, value in rest.items() if name not in errors}
        found = option_tools.to_stored(option_tools.validate(model, kept))
    found |= new
    for name in option_tools.missing_required(questions, found):
        errors.setdefault(name, "This needs an answer")
    return found, errors


def _settled(value: Any, made: Mapping[str, DeviceInfo]) -> Any:
    """A plan's options with the IDs of what's there by now."""
    if isinstance(value, Stands):
        device = made.get(value.name)
        if device is None:
            raise _LeftOut("What it needs can't be added")
        if value.target == "device":
            return {"device": device.id}
        if value.target == "channel":
            channel = next((one for one in device.channels if one.number == value.channel), None)
            if channel is None:
                raise _LeftOut(f"{device.name} has no channel {value.channel}")
            return {"channel": channel.id}
        fitting = [one for one in device.measurements if one.channel == value.channel]
        fitting = [one for one in fitting if one.kind in value.kinds] or fitting
        if not fitting:
            raise _LeftOut(f"{device.name} measures nothing on channel {value.channel}")
        return {"measurement": fitting[0].id}
    if isinstance(value, Mapping):
        return {name: _settled(one, made) for name, one in value.items()}
    return [_settled(one, made) for one in value] if isinstance(value, list) else value


def _stood_for(value: Any) -> set[str]:
    """The names of what stands in a value for something that's added too."""
    if isinstance(value, Stands):
        return {value.name}
    inside = value.values() if isinstance(value, Mapping) else value if isinstance(value, list) else ()
    return {name for one in inside for name in _stood_for(one)}


def _target(kind: str) -> tuple[str]:
    return ("channel" if kind == DeviceKind.OUTPUT else "measurement",)


def _stands_in(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(_stands_in(one) for one in value.values())
    return isinstance(value, Stands) or (isinstance(value, list) and any(_stands_in(one) for one in value))


def _alike(planned: Planned, device: DeviceInfo) -> bool:
    """Whether a device that's there is just what would be added."""
    assert planned.module is not None
    try:
        return option_tools.to_stored(planned.module.validate(planned.options)) == device.options
    except InvalidOptions:
        return False


def _in_words(error: InvalidOptions, module: LoadedModule | None) -> str:
    labels = {str(one["id"]): str(one.get("label", one["id"])) for one in (module.options if module else ())}
    return "; ".join(
        message if path == "options" else f"{labels.get(path.split('.')[0], path)}: {message}"
        for path, message in error.errors.items()
    )


def _chosen(blueprint: Blueprint) -> list[str]:
    return [part.id for part in blueprint.parts if part.chosen]


def _free(name: str, taken: Collection[str]) -> str:
    """A name that no other setup has: System, System 2."""
    number, found = 1, name
    while found in taken:
        number += 1
        found = f"{name} {number}"
    return found


def _name(name: str) -> str:
    name = name.strip()
    if not name or len(name) > NAME_MAX:
        raise ServiceError(f"It needs a name, of {NAME_MAX} characters at most")
    return name


def _info(row: Setup) -> SetupInfo:
    return SetupInfo(
        id=row.id,
        name=row.name,
        blueprint_id=row.blueprint,
        blueprint_version=row.blueprint_version,
        group_id=row.group_id,
        answers=copy.deepcopy(row.answers or {}),
        draft=copy.deepcopy(row.draft),
        created_at=row.created_at,
        added_at=row.added_at,
        pieces=tuple(PieceInfo(one.part, one.name, one.device_id, one.dashboard_id, one.added) for one in row.pieces),
    )
