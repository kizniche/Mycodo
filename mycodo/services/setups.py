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
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, NoReturn, TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from mycodo.db import Database, DeviceKind, Setup, SetupFile, SetupPiece
from mycodo.db.base import utcnow
from mycodo.registry import InvalidOptions, LoadedModule, Registry
from mycodo.registry import options as option_tools
from mycodo.registry.blueprints import (
    EQUIPMENT,
    Blueprint,
    Blueprints,
    BlueprintWidget,
    Item,
    MethodItem,
    Part,
    Row,
    referred,
)
from mycodo.registry.options import REFERENCES
from mycodo.services import refill
from mycodo.services.dashboards import DashboardInfo, DashboardService, WidgetInfo
from mycodo.services.devices import (
    INTERLOCKS,
    NAME_MAX,
    NEVER_WITH,
    ChannelInfo,
    DeviceInfo,
    DeviceService,
    InUse,
    NotAllowed,
    NotFound,
    ServiceError,
    Use,
    measured_on,
    state_of,
)
from mycodo.services.methods import MethodInfo, MethodService
from mycodo.widgets import COLUMNS, WIDGETS

# What becomes of something a Blueprint would add
ADD, USE, OUT, THERE = "add", "use", "leave_out", "there"
# The order they're activated in: what's read and switched is there before what does it
ACTIVATED = (DeviceKind.OUTPUT, DeviceKind.INPUT, DeviceKind.ACTION, DeviceKind.FUNCTION)
SETUPS_MOST = 200

# What's there by now of a plan, by its name in the file
Made = Mapping[str, DeviceInfo | MethodInfo]
_ItemT = TypeVar("_ItemT", Item, MethodItem)

logger = logging.getLogger(__name__)


class CantAdd(ServiceError):
    """Something of it can't be added, so none of it was. ``problems`` says what, by its name in the Blueprint
    ("" for all of it)."""

    def __init__(self, problems: Mapping[str, str]) -> None:
        super().__init__("; ".join(problems.values()))
        self.problems = dict(problems)


@dataclass(frozen=True, slots=True)
class PieceInfo:
    """A device, a dashboard or a method of a setup."""

    part: str
    name: str
    device_id: str | None
    dashboard_id: str | None
    # False for a device that was there before
    added: bool
    method_id: str | None = None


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

    @property
    def changing(self) -> str:
        """The question whose piece of equipment is being changed, if one is."""
        return str((self.draft or {}).get("swap", ""))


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
    # What's set of its channels and measurements, by the channel's number
    channels: dict[int, dict[str, Any]] = field(default_factory=dict)
    measurements: dict[int, dict[str, Any]] = field(default_factory=dict)
    # The device that's used in its place, and those that could be
    device: DeviceInfo | None = None
    instead: list[DeviceInfo] = field(default_factory=list)
    # Settings it still needs before it can be activated, as its page calls them
    missing: list[str] = field(default_factory=list)

    @property
    def is_there(self) -> bool:
        return self.take != OUT and not self.problem


@dataclass
class PlannedMethod:
    """One method of a plan."""

    name: str
    part: str
    # program or schedule
    type: str
    title: str
    about: str = ""
    take: str = ADD
    why: str = ""
    problem: str = ""
    optional: bool = False
    # Its settings, and its steps or points
    settings: dict[str, Any] = field(default_factory=dict)
    rows: list[dict[str, Any]] = field(default_factory=list)
    # As it's stored: the one that's there, or what it was when it was looked at
    method: MethodInfo | None = None

    @property
    def is_there(self) -> bool:
        return self.take != OUT and not self.problem


@dataclass(frozen=True, slots=True)
class PlannedWidget:
    kind: str
    name: str
    place: tuple[int, int, int, int]
    options: Mapping[str, Any]
    phone: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class PlannedDashboard:
    part: str
    name: str
    widgets: tuple[PlannedWidget, ...]


@dataclass(frozen=True, slots=True)
class Held:
    """What a question for equipment was answered with, in a setup that's there."""

    question: Mapping[str, Any]
    # {"measurement": id} or {"channel": id}
    value: Mapping[str, str]
    # The device it's of. None: it was deleted
    device: DeviceInfo | None


@dataclass
class Swap:
    """Another piece of equipment for a setup that's there."""

    held: Held
    # What of the setup uses the one there is now, and will use the new one
    uses: list[Use] = field(default_factory=list)
    # What else uses the device there is now: it goes on doing so
    others: list[Use] = field(default_factory=list)
    # The devices of the first list that were there before the setup
    before: set[str] = field(default_factory=set)
    # The names of the Outputs the one there is now is never on together with, and of its Actions: the new one has
    # neither
    apart: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    # When it was deleted: what's empty since, by the kind and id of what it's an option of, and the names of what
    # may be, but can't be told apart
    gaps: dict[tuple[str, str], list[refill.Gap]] = field(default_factory=dict)
    unclear: list[str] = field(default_factory=list)
    # The lists it's put into again, though a user can have taken it out of them before
    put_back: list[str] = field(default_factory=list)
    # Whether that device can be deleted with it, and whether it is
    can_go: bool = False
    goes: bool = False


@dataclass
class Plan:
    """What follows from a Blueprint and the answers."""

    blueprint: Blueprint
    name: str
    parts: list[str]
    questions: list[Mapping[str, Any]]
    answers: dict[str, Any]
    devices: list[Planned] = field(default_factory=list)
    methods: list[PlannedMethod] = field(default_factory=list)
    dashboards: list[PlannedDashboard] = field(default_factory=list)
    # What's wrong with an answer, by the question. And with all of it
    errors: dict[str, str] = field(default_factory=dict)
    problem: str = ""
    # For another piece of equipment only: nothing else is added then
    swap: Swap | None = None

    @property
    def problems(self) -> dict[str, str]:
        every: list[PlannedMethod | Planned] = [*self.methods, *self.devices]
        found = {one.name: f"{one.title}: {one.problem}" for one in every if one.problem}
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
    # Its methods, and those of them that stay as something else goes by them: each as its ID and its name
    methods: tuple[tuple[str, str], ...] = ()
    methods_staying: tuple[tuple[str, str], ...] = ()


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
        methods: MethodService | None = None,
    ) -> None:
        self._database, self._registry, self.blueprints = database, registry, blueprints
        self._devices, self._dashboards = devices, dashboards
        self._methods = methods or MethodService(database, registry)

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

    def other_versions(self, blueprint: Blueprint) -> list[SetupInfo]:
        """What was set up with another version of a Blueprint, and is there."""
        with self._database.read() as session:
            return [_info(row) for row in _others(blueprint, session.scalars(select(Setup).options(*_WHOLE)))]

    def used_already(self, info: SetupInfo, plan: Plan) -> list[tuple[str, list[str]]]:
        """The outputs that were chosen and that Functions switch already which aren't of this setup, each with their
        names."""
        ids = list(self._outputs_chosen(plan))
        own = {one.device_id for one in info.pieces}
        found = []
        for channel_id, others in self._devices.others_using(ids).items():
            names = [name for id, name in others if id not in own]
            if names:
                device = self._devices.device_of_channel(channel_id)
                channel = next(one for one in device.channels if one.id == channel_id)
                many = len(device.channels) > 1
                called = f"{device.name}, {channel.name or f'channel {channel.number}'}" if many else device.name
                found.append((called, names))
        return found

    @staticmethod
    def chosen_twice(plan: Plan) -> list[list[str]]:
        """What's asked for, where the same output was chosen for more than one of them. One that's yet to be added
        can't be."""
        return [labels for labels in SetupService._outputs_chosen(plan).values() if len(labels) > 1]

    @staticmethod
    def _outputs_chosen(plan: Plan) -> dict[str, list[str]]:
        """The outputs that are there and were chosen, each with what for. What was answered to a question that isn't
        asked any more doesn't count."""
        found: dict[str, list[str]] = {}
        shown = option_tools.shown_options(plan.questions, plan.answers)
        for question in plan.questions:
            chosen = plan.answers.get(str(question["id"])) if question["id"] in shown else None
            if question["type"] == "channel" and isinstance(chosen, Mapping) and set(chosen) == {"channel"}:
                found.setdefault(str(chosen["channel"]), []).append(str(question.get("label", question["id"])))
        return found

    # Answering

    def begin(self, blueprint_id: str) -> SetupInfo:
        """A draft with nothing answered. One that was left unanswered is taken again."""
        blueprint = self.blueprint(blueprint_id)
        with self._database.write() as session:
            rows = list(session.scalars(select(Setup).options(*_WHOLE)))
            called = blueprint.name
            if _others(blueprint, rows):
                # Its group, dashboards and methods are called after it: they can be told from those of the other
                called = f"{called} {blueprint.version}"[:NAME_MAX]
            fresh = {"name": _free(called, [row.name for row in rows]), "parts": _chosen(blueprint)}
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

    def equipment(self, info: SetupInfo) -> list[Held]:
        """What the questions for equipment were answered with, of a setup that's there."""
        blueprint = self.blueprints.find(info.blueprint_id)
        if blueprint is None or not info.added_at:
            return []
        answers, by_id = _known(info), dict[str, DeviceInfo]()
        for device in self._devices.all():
            by_id |= dict.fromkeys((one.id for one in device.channels), device)
            by_id |= dict.fromkeys((one.id for one in device.measurements), device)
        return [
            Held(one, value, by_id.get(str(next(iter(value.values())))))
            for one in blueprint.questions_of(info.parts)
            if one["type"] in EQUIPMENT and (value := answers.get(one["id"]))
        ]

    def begin_swap(self, setup_id: str, question: str) -> SetupInfo:
        """Choose another piece of equipment for a setup that's there: a draft with this one question."""
        info = self.get(setup_id)
        if question not in {str(one.question["id"]) for one in self.equipment(info)}:
            raise NotFound("There's nothing here that can be changed")
        with self._database.write() as session:
            row = self._row(session, setup_id)
            if row.draft is not None and row.draft.get("swap") != question:
                raise ServiceError("Something else was begun with this and isn't finished: go on with it or discard it")
            if row.draft is None:
                row.draft = {"swap": question}
            session.flush()
            return _info(row)

    # Trying its outputs

    def tried_outputs(self, info: SetupInfo) -> set[str]:
        """The questions whose output was tried and is the right one, and hasn't been changed since."""
        now = {str(one.question["id"]): one.value.get("channel") for one in self.equipment(info)}
        return {name for name, channel in dict(info.answers.get("tried", {})).items() if now.get(name) == channel}

    def note_tried(self, setup_id: str, question: str) -> None:
        """The output of a question was tried, and it's the right one."""
        held = self._output(self.get(setup_id), question)
        with self._database.write() as session:
            row = self._row(session, setup_id)
            row.answers = {**row.answers, "tried": {**row.answers.get("tried", {}), question: held.value["channel"]}}

    def exchange(self, setup_id: str, one: str, other: str, connected: bool = False) -> tuple[SetupInfo, list[str]]:
        """Have a setup use two of its outputs each in the place of the other. Gives the devices that changed.

        :param one: the question one of them is the answer to, and ``other`` that of the other
        :param connected: what's connected to the two is the other way around: what they're called, their limits and
            what they're never on together with are about that, so these change places too. False: the wrong one was
            chosen for each, and they're as they should be
        """

        def do() -> tuple[SetupInfo, list[str]]:
            info = self.get(setup_id)
            if info.draft is not None:
                raise ServiceError("Something else was begun with this and isn't finished: go on with it or discard it")
            first, second = self._output(info, one), self._output(info, other)
            if first.value == second.value:
                raise ServiceError("Both are the same output")
            if connected and len({self._type_of(held) for held in (first, second)}) > 1:
                raise ServiceError(
                    "One of them has a duty cycle and the other is only on or off, so the limits of one don't fit the "
                    "other. Connect them the other way around instead"
                )
            for held, chosen in ((first, second.value), (second, first.value)):
                if wrong := self._cant_be(Swap(held), chosen):
                    raise ServiceError(f"They can't be exchanged. {held.question.get('label', one)}: {wrong}")
            places = self._places(first, second.value)
            places += [(after, before) for before, after in places]
            uses = [use for held in (first, second) for use in self._swap(info, held, False).uses]
            for use in dict.fromkeys((use.owner_kind, use.owner_id, use.owner_name) for use in uses):
                self._exchanged(use, places)
            if connected:
                self._exchange_settings(str(first.value["channel"]), str(second.value["channel"]))
            with self._database.write() as session:
                row = self._row(session, setup_id)
                row.answers = {**row.answers, "answers": _with(_known(info), places)}
                self._rename_pieces(row, first, second)
            # The Outputs first, whose limits count as soon as they're loaded again
            changed = [held.device.id for held in (first, second) if connected and held.device is not None]
            changed += [use.owner_id for use in uses if use.owner_kind == "device"]
            return self.get(setup_id), list(dict.fromkeys(changed))

        return self._devices.together(do)

    @staticmethod
    def _type_of(held: Held) -> str:
        channels = held.device.channels if held.device is not None else []
        return next((one.type for one in channels if one.id == held.value["channel"]), "")

    def _output(self, info: SetupInfo, question: str) -> Held:
        held = next((one for one in self.equipment(info) if one.question["id"] == question), None)
        if held is None or "channel" not in held.value:
            raise NotFound("This setup has no such output")
        if held.device is None:
            raise ServiceError(f"{held.question.get('label', question)}: its output was deleted")
        return held

    def _exchanged(self, use: tuple[str, str, str], places: Sequence[tuple[dict[str, str], dict[str, str]]]) -> None:
        """Have a device or a widget go by the other output."""
        owner_kind, owner_id, called = use
        try:
            if owner_kind == "device":
                device = self._devices.get(owner_id)
                if not device.options_valid:
                    raise ServiceError("its settings have to be saved on its own page first")
                self._devices.update(owner_id, options=_with(device.options, places))
            else:
                options = _with(self._dashboards.widget(owner_id).options, places)
                self._dashboards.update_widget(owner_id, options=options)
        except InvalidOptions as error:
            raise ServiceError(f"{called} can't use the other one: {'; '.join(error.errors.values())}") from None
        except ServiceError as error:
            raise ServiceError(f"{called} can't use the other one: {error}") from None

    def _exchange_settings(self, one_id: str, other_id: str) -> None:
        """What's about what's connected to two outputs: what they're called, and Mycodo's own settings of them. Those
        of their module are about the output itself, such as its pin, and stay."""
        pair = {one_id: other_id, other_id: one_id}
        apart: dict[str, list[dict[str, Any]]] = {one_id: [], other_id: []}
        for lock in self._devices.interlocks():
            for mine, its in (lock.channel_ids, lock.channel_ids[::-1]):
                if mine in pair:
                    apart[pair[mine]].append({"channel": pair.get(its, its), "wait": lock.wait})
        before = {}
        for channel_id in pair:
            device = self._devices.device_of_channel(channel_id)
            channel = next(each for each in device.channels if each.id == channel_id)
            # The name of an output with one channel is its device's
            before[channel_id] = (device, channel, channel.name or (device.name if len(device.channels) == 1 else ""))
        for channel_id, of_id in pair.items():
            device, channel, _ = before[channel_id]
            _, other, name = before[of_id]
            settings = dict(other.settings or {}) if channel.type == other.type else {}
            self._devices.update_channel(channel_id, settings=settings | {INTERLOCKS: apart[channel_id]})
            if name and len(device.channels) == 1 and not channel.name:
                self._devices.update(device.id, name=name)
            elif name:
                self._devices.update_channel(channel_id, name=name)

    @staticmethod
    def _rename_pieces(row: Setup, first: Held, second: Held) -> None:
        """A device that's there for a question is called after it, in the setup."""
        if first.device is None or second.device is None or first.device.id == second.device.id:
            return
        names = {first.device.id: (first, second), second.device.id: (second, first)}
        for piece in row.pieces:
            of = names.get(piece.device_id or "")
            if of is not None and piece.name == of[0].question["id"]:
                piece.name = str(of[1].question["id"])

    def answer(
        self,
        setup_id: str,
        *,
        name: str | None = None,
        parts: Sequence[str] | None = None,
        answers: Mapping[str, Any] | None = None,
        devices: Mapping[str, Mapping[str, Any] | None] | None = None,
        goes: bool | None = None,
    ) -> SetupInfo:
        """Keep some answers, and leave the rest as it is. They're checked by ``look()``.

        :param answers: by the question. A new device for one that asks for equipment is
            {"new": module, "channel": number}. Another of what that one measures or switches, for a question
            besides: {"with": the question it was chosen for, "channel": number}
        :param goes: for another piece of equipment: whether the one there was is deleted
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
            if goes is not None and "swap" in draft:
                draft["goes"] = goes
            if parts is not None and "swap" not in draft:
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

    def offered_with(self, plan: Plan, question: Mapping[str, Any]) -> list[tuple[str, New]]:
        """What the new devices that were chosen for other questions could be for this one too, each with that
        question: a sensor for the temperature often has the humidity."""
        found = []
        for other in plan.questions:
            answer = plan.answers.get(str(other["id"]))
            if other["id"] == question["id"] or other["type"] != question["type"]:
                continue
            if isinstance(answer, Mapping) and "new" in answer:
                fitting = [one for one in self.offered(question) if one.module == answer["new"]]
                found += [(str(other["id"]), one) for one in fitting if one.channel != answer.get("channel")]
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

        return self.add_or_swap(setup_id, edit_code)[0]

    def add_or_swap(self, setup_id: str, edit_code: bool = False) -> tuple[SetupInfo, list[str]]:
        """The same, or have it use another piece of equipment. Gives the devices that were there and are changed
        or deleted too: the daemon is told of them, those that use something before what they used."""

        def do() -> tuple[SetupInfo, list[str]]:
            info = self.get(setup_id)
            if info.draft is None:
                raise ServiceError("This has been added already")
            plan = self._plan(info)
            with _of_its_file(info.blueprint_id):
                self._add(plan, info, edit_code)
            if plan.problems:
                raise CantAdd(plan.problems)
            changed: list[str] = []
            if plan.swap is not None:
                changed = [use.owner_id for use in plan.swap.uses if use.owner_kind == "device"]
                if plan.swap.goes and plan.swap.held.device is not None:
                    changed.append(plan.swap.held.device.id)
            return self.get(setup_id), list(dict.fromkeys(changed))

        return self._devices.together(do)

    def _plan(self, info: SetupInfo) -> Plan:
        blueprint, draft = self.blueprint(info.blueprint_id), dict(info.draft or {})
        if "swap" in draft:
            return self._plan_swap(info, blueprint, draft)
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

    def _plan_swap(self, info: SetupInfo, blueprint: Blueprint, draft: Mapping[str, Any]) -> Plan:
        name = str(draft["swap"])
        held = next((one for one in self.equipment(info) if one.question["id"] == name), None)
        if held is None:
            raise ServiceError("What was to be changed isn't there any more: discard this")
        question = {key: one for key, one in held.question.items() if key != "show_if"} | {"required": True}
        plan = Plan(blueprint, info.name, [], [question], {}, swap=self._swap(info, held, bool(draft.get("goes"))))
        with _of_its_file(blueprint.id):
            given = {key: one for key, one in draft.get("answers", {}).items() if key == name}
            plan.answers, plan.errors = _answers([question], given)
            return _Planner(self, plan, info, [question], draft.get("devices", {})).make()

    def _swap(self, info: SetupInfo, held: Held, goes: bool) -> Swap:
        """What uses a piece of equipment: what's of the setup, and the rest."""
        swap = Swap(held)
        swap.before = {str(one.device_id) for one in info.pieces if one.device_id and not one.added}
        if held.device is None:
            self._look_for_gaps(info, swap)
            return swap
        family = {str(one.device_id) for one in info.pieces if one.device_id}
        family |= {one.id for one in self._devices.all() if one.parent_id in family}
        widgets = {widget.id for board in self.dashboards_of(info) for widget in self._widgets_of(board.id)}
        held_ids = {next(iter(one.values())) for one, _ in self._places(held, held.value)}
        for use in self._devices.used_by(held.device.id):
            own = use.owner_id in (family if use.owner_kind == "device" else widgets)
            if use.option == NEVER_WITH and use.target_id in held_ids:
                swap.apart += [use.owner_name] if use.owner_name not in swap.apart else []
            else:
                goes_by = own and use.target_id in held_ids and use.option != NEVER_WITH
                (swap.uses if goes_by else swap.others).append(use)
        # They would be deleted with it, and nothing else names them
        swap.actions = [one.name for one in self._devices.all(parent_id=held.device.id)]
        piece = next((one for one in info.pieces if one.device_id == held.device.id), None)
        needed = swap.others or swap.apart or swap.actions
        swap.can_go = piece is not None and piece.added and not needed
        swap.goes = swap.can_go and goes
        return swap

    def _look_for_gaps(self, info: SetupInfo, swap: Swap) -> None:
        """What has nothing chosen since a piece of equipment was deleted, by how the Blueprint's file had it. What
        isn't clear by that is named."""
        blueprint, there = self.blueprint(info.blueprint_id), self.there(info)
        every, questions = self.equipment(info), blueprint.questions_of(info.parts)
        # The same equipment can be the answer to several, and is wanted under the name of the first
        named = [(str(one.question["id"]), one.value) for one in every if one.device is None]
        deleted = {name: next(first for first, of in named if of == value) for name, value in named}
        these = {str(one.question["id"]) for one in every if one.value == swap.held.value}
        target = str(swap.held.question["type"])
        plan = Plan(blueprint, info.name, list(info.parts), questions, _known(info))
        with _of_its_file(blueprint.id):
            items, shown = _Planner(self, plan, info, questions, {}, deleted).as_it_was()

        def note(kind: str, id: str, name: str, said: Any, now: Any) -> list[refill.Gap]:
            found = refill.missing(said, now)
            gaps = [one for one in found.gaps if one.wanted.question in these]
            if gaps:
                swap.gaps[kind, id] = gaps
                swap.uses += [Use(kind, id, name, one.path, target, "") for one in gaps]
            if found.unclear & these:
                swap.unclear.append(name)
            return gaps

        for name, options in items.items():
            device = there[name]
            module = self.module(device.kind, device.module)
            labels = {str(one["id"]): str(one.get("label", one["id"])) for one in module.options} if module else {}
            # The file can have been changed since, and set one that there isn't
            options = {id: one for id, one in options.items() if id in labels}
            for gap in note("device", device.id, device.name, options, device.options):
                if gap.taken_out:
                    option = gap.path.partition(".")[0]
                    swap.put_back.append(f"{device.name}: {labels.get(option, option)}")
        for board in self.dashboards_of(info):
            part = next(one.part for one in info.pieces if one.dashboard_id == board.id)
            widgets = self._widgets_of(board.id)
            now = [{"kind": one.kind, "name": one.name, "options": one.options} for one in widgets]
            pairs, unclear = refill.paired(shown.get(part, []), now, "kind")
            for said, index in pairs:
                widget = widgets[index]
                note("widget", widget.id, _shown_as(widget, board), said["options"], widget.options)
            swap.unclear += [_shown_as(widgets[index], board) for index, of in unclear.items() if of & these]

    def _widgets_of(self, dashboard_id: str) -> Sequence[Any]:
        return self._dashboards.get(dashboard_id).widgets

    # Adding it

    def _add(self, plan: Plan, info: SetupInfo | None, edit_code: bool) -> None:
        """Add what's planned, in a write that's open. What can't be is noted in the plan.

        :param info: the setup it's for. None: it's only looked at
        """
        made: dict[str, DeviceInfo | MethodInfo] = {
            one.name: one.device for one in plan.devices if one.device is not None
        }
        titles = {one.name: one.title for one in plan.methods} | {one.name: one.title for one in plan.devices}
        group = self._group_for(plan, info)
        # Before the devices, which go by them
        for method in plan.methods:
            if method.take == THERE and method.method is not None:
                made[method.name] = method.method
            elif method.take == ADD and not method.problem:
                try:
                    settings, rows = _settled(method.settings, made), _settled(method.rows, made)
                    added_method = self._methods.add(method.type, method.title, settings)
                    made[method.name] = method.method = self._methods.change(added_method.id, rows=rows)
                except (ServiceError, _LeftOut) as error:
                    method.problem = str(error)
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
                made[one.name] = self._settle(device, one, made)
            except InvalidOptions as error:
                one.problem, one.errors = _in_words(error, one.module), dict(error.errors)
            except (ServiceError, _LeftOut) as error:
                one.problem = str(error)
        boards = []
        for board in plan.dashboards:
            try:
                made_board = self._dashboards.add(board.name)
                own: dict[str, Mapping[str, Any]] = {}
                for widget in board.widgets:
                    options = _settled(widget.options, made)
                    place = widget.place
                    added = self._dashboards.add_widget(made_board.id, widget.kind, widget.name, options, place)
                    own[added.id] = widget.phone
                self._for_a_phone(made_board.id, own)
                boards.append((board.part, made_board.id))
            except (InvalidOptions, ServiceError, _LeftOut) as error:
                if not plan.problems:
                    plan.problem = f"The dashboard {board.name} can't be added: {error}"
        if plan.swap is not None and not plan.problems:
            self._have_it_use(plan, plan.swap, info, made)
        elif info is not None and not plan.problems:
            self._keep(plan, info, group, made, boards)

    def _settle(self, device: DeviceInfo, planned: Planned, made: Made) -> DeviceInfo:
        """Set what's to be set of the channels and measurements of a device that was just added."""
        channels = {one.number: one for one in device.channels}
        for number, given in planned.channels.items():
            if number not in channels:
                raise _LeftOut(f"It has no channel {number}")
            changes = _settled(given, made)
            if "options" in changes:
                changes["options"] = {**channels[number].options, **changes["options"]}
            device = self._devices.update_channel(channels[number].id, **changes)
        for number, given in planned.measurements.items():
            measurement = measured_on(device, number)
            if measurement is None:
                raise _LeftOut(f"It measures nothing on channel {number}")
            device = self._devices.update_measurement(measurement.id, **given)
        return device

    def _for_a_phone(self, dashboard_id: str, own: Mapping[str, Mapping[str, Any]]) -> None:
        """Arrange a dashboard for a phone, as its Blueprint has it. Those without a position are after the others.

        :param own: by the widget's ID, in the order of the grid
        """
        if any(own.values()):
            placed = [id for id, one in own.items() if "position" in one]
            self._dashboards.arrange_phone(
                dashboard_id,
                order=sorted(placed, key=lambda id: int(own[id]["position"])),
                heights={id: int(one["height"]) for id, one in own.items() if "height" in one},
                hidden={id: True for id, one in own.items() if one.get("hidden")},
            )

    def _have_it_use(self, plan: Plan, swap: Swap, info: SetupInfo | None, made: Made) -> None:
        """Put the new piece of equipment where the setup has the one before."""
        name, before = str(swap.held.question["id"]), dict(swap.held.value)
        chosen = plan.answers[name]
        if "new" in chosen:
            stands = Stands(swap.held.question["type"], name, int(chosen["channel"]), _kinds(swap.held.question))
            chosen = _settled(stands, made)
        if chosen == before:
            plan.errors[name] = "This is the one it uses now"
            return
        if wrong := self._cant_be(swap, chosen):
            plan.errors[name] = wrong
            return
        places, state = self._places(swap.held, chosen), None
        if swap.gaps and "channel" in chosen:
            new = self._devices.device_of_channel(chosen["channel"])
            recorded = state_of(new, next(one for one in new.channels if one.id == chosen["channel"]))
            state = {"measurement": recorded.id} if recorded is not None else None
        for owner_kind, owner_id in dict.fromkeys((use.owner_kind, use.owner_id) for use in swap.uses):
            called = next(use.owner_name for use in swap.uses if use.owner_id == owner_id)
            try:
                if owner_kind == "device":
                    device = self._devices.get(owner_id)
                    if not device.options_valid:
                        raise ServiceError("its settings have to be saved on its own page first")
                    options = _with(device.options, places)
                    options = refill.fill(options, swap.gaps.get((owner_kind, owner_id), ()), chosen, state)
                    self._devices.update(owner_id, options=options)
                else:
                    options = _with(self._dashboards.widget(owner_id).options, places)
                    options = refill.fill(options, swap.gaps.get((owner_kind, owner_id), ()), chosen, state)
                    # What it lacks for another one that was deleted, it goes on lacking
                    self._dashboards.update_widget(owner_id, options=options, may_lack=bool(swap.gaps))
            except InvalidOptions as error:
                plan.problem = f"{called} can't use it: {'; '.join(error.errors.values())}"
                return
            except ServiceError as error:
                plan.problem = f"{called} can't use it: {error}"
                return
        if info is not None:
            self._keep_swap(plan, swap, info, made, chosen)

    def _places(self, held: Held, chosen: Mapping[str, str]) -> list[tuple[dict[str, str], dict[str, str]]]:
        """What's put in the place of what: with a channel goes the measurement that records its state."""
        found = [(dict(held.value), dict(chosen))]
        if held.device is not None and "channel" in chosen:
            new = self._devices.device_of_channel(chosen["channel"])
            pairs = [
                next((state_of(device, one) for one in device.channels if one.id == channel_id), None)
                for device, channel_id in ((held.device, held.value["channel"]), (new, chosen["channel"]))
            ]
            if pairs[0] is not None and pairs[1] is not None:
                found.append(({"measurement": pairs[0].id}, {"measurement": pairs[1].id}))
        return found

    def _cant_be(self, swap: Swap, chosen: Mapping[str, str]) -> str:
        """Why something can't be in the place of the equipment there is, or nothing."""
        question, now = swap.held.question, swap.held.device
        ((target, chosen_id),) = chosen.items()
        try:
            if target == "channel":
                device = self._devices.device_of_channel(chosen_id)
                channel = next(one for one in device.channels if one.id == chosen_id)
                types = question.get("types") or ()
                if device.kind != DeviceKind.OUTPUT or (types and channel.type not in types):
                    return f"This has to be a channel of the type {' or '.join(types)}"
                return ""
            device = self._devices.device_of_measurement(chosen_id)
        except NotFound:
            return "This isn't there any more: choose another one"
        new = next(one for one in device.measurements if one.id == chosen_id)
        if _kinds(question) and new.kind not in _kinds(question):
            return f"This has to measure {' or '.join(_kinds(question))}"
        held = next((one for one in now.measurements if one.id in swap.held.value.values()), None) if now else None
        if held is not None and (new.kind, new.storage_unit) != (held.kind, held.storage_unit):
            # 24 is a setpoint for the one, and nothing sensible for the other
            return (
                f"Its values are stored as {new.kind} in {new.storage_unit}, and those of the one there is now as "
                f"{held.kind} in {held.storage_unit}. What's set for the one doesn't fit the other"
            )
        return ""

    def _keep_swap(
        self,
        plan: Plan,
        swap: Swap,
        info: SetupInfo,
        made: Made,
        chosen: Mapping[str, str],
    ) -> None:
        name, before = str(swap.held.question["id"]), swap.held.device
        with self._database.write() as session:
            row = self._row(session, info.id)
            answers = {key: dict(chosen) if one == swap.held.value else one for key, one in _known(info).items()}
            row.answers = {**row.answers, "answers": answers}
            row.draft = None
            others = [one for one in self.equipment(info) if one.value != swap.held.value]
            still = [str(one.question["id"]) for one in others if one.device and before and one.device.id == before.id]
            pieces = [piece for piece in row.pieces if before is not None and piece.device_id == before.id]
            for piece in pieces:
                if still:
                    # It's there for another question, and the name of this one is the new one's
                    piece.name = still[0] if piece.name == name else piece.name
                else:
                    # From now on it's a device like any other
                    row.pieces.remove(piece)
            if name in made:
                part = next((one.part for one in plan.devices if one.name == name), "")
                place = max((piece.position for piece in row.pieces), default=-1) + 1
                row.pieces.append(SetupPiece(position=place, part=part, name=name, device_id=made[name].id, added=True))
            session.flush()
        if swap.goes and before is not None:
            self._devices.delete(before.id)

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
        made: Made,
        boards: Sequence[tuple[str, str]],
    ) -> None:
        """Remember what belongs to it, and the answers. Not the settings of its devices: those have them."""
        with self._database.write() as session:
            row = self._row(session, info.id)
            place, new = len(row.pieces), list[SetupPiece]()
            for method in plan.methods:
                if method.take == ADD:
                    piece = SetupPiece(position=place, part=method.part, name=method.name)
                    piece.method_id = made[method.name].id
                    row.pieces.append(piece)
                    new.append(piece)
                    place += 1
            for one in plan.devices:
                if one.take in (ADD, USE):
                    added = one.take == ADD
                    piece = SetupPiece(position=place, part=one.part, name=one.name, added=added)
                    piece.device_id = made[one.name].id
                    row.pieces.append(piece)
                    new += [piece] if added else []
                    place += 1
            for part, dashboard_id in boards:
                piece = SetupPiece(position=place, part=part, name="dashboard", dashboard_id=dashboard_id)
                row.pieces.append(piece)
                new.append(piece)
                place += 1
            session.flush()
            file = json.loads(json.dumps(plan.blueprint.declaration, default=dict))
            kept = next((one for one in row.files if one.file == file), None)
            if kept is None:
                row.files.append(kept := SetupFile(position=len(row.files), file=file, pieces=[]))
            kept.pieces = [*kept.pieces, *(piece.id for piece in new)]
            row.name, row.group_id, row.draft = plan.name, group, None
            row.blueprint_version, row.added_at = plan.blueprint.version, row.added_at or utcnow()
            for question in plan.questions:
                # A new device for a question is one that's there from now on
                answer = plan.answers.get(question["id"])
                if question["type"] not in EQUIPMENT or not isinstance(answer, Mapping) or "channel" not in answer:
                    continue
                if "new" in answer or "with" in answer:
                    of = str(answer.get("with", question["id"]))
                    if of in made:
                        stands = Stands(question["type"], of, int(answer["channel"]), _kinds(question))
                        plan.answers[question["id"]] = _settled(stands, made)
                    else:
                        # It was hidden by another answer
                        plan.answers[question["id"]] = None
            answers = json.loads(json.dumps(plan.answers))
            row.answers = {**row.answers, "parts": [*info.parts, *plan.parts], "answers": answers}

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
        named = {one.id: one.name for one in self._methods.all()}
        methods = {str(one.method_id): named[str(one.method_id)] for one in gone if one.method_id in named}
        # What else goes by one keeps it, and so do the methods that one holds
        kept, before = set[str](), None
        while kept != before:
            before = set(kept)
            kept |= {
                id
                for id in methods
                if any(use.owner_id not in (ids | methods.keys()) - kept for use in self._methods.used_by(id))
            }
        return Going(
            tuple(sorted(going, key=lambda one: order.index(one.id))),
            tuple((board.id, board.name) for board in boards),
            tuple(devices[str(one.device_id)] for one in staying if one.device_id in devices),
            tuple(uses),
            tuple((id, name) for id, name in methods.items() if id not in kept),
            tuple((id, name) for id, name in methods.items() if id in kept),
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
            waiting = [id for id, _ in going.methods]
            while waiting:
                # One that another of them holds goes after that one
                ready = [id for id in waiting if not self._methods.used_by(id)]
                for id in ready or waiting:
                    self._methods.delete(id)
                waiting = [id for id in waiting if ready and id not in ready]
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
                shared = [one for one in info.pieces if not one.part and (one.device_id or one.method_id)]
                gone += [one for one in shared if one.name not in needed]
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

    def methods_of(self, info: SetupInfo) -> dict[str, MethodInfo]:
        """The methods of a setup that are there, by what the Blueprint calls them."""
        every = {one.id: one for one in self._methods.all()} if any(one.method_id for one in info.pieces) else {}
        return {one.name: every[one.method_id] for one in info.pieces if one.method_id and one.method_id in every}

    def added(self, info: SetupInfo) -> list[DeviceInfo]:
        """The devices of a setup that it added, and that are there: not those that were there before."""
        there = self.there(info)
        return [there[one.name] for one in info.pieces if one.added and one.name in there]

    def dashboards_of(self, info: SetupInfo) -> list[DashboardInfo]:
        ids = {one.dashboard_id for one in info.pieces if one.dashboard_id}
        return [one for one in self._dashboards.all() if one.id in ids]

    def module(self, kind: str, module_id: str) -> LoadedModule | None:
        return self._registry.find(kind, module_id)

    def device_of_channel(self, channel_id: str) -> DeviceInfo:
        return self._devices.device_of_channel(channel_id)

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
        deleted: Mapping[str, str] | None = None,
    ) -> None:
        """
        :param deleted: for ``as_it_was``: the questions whose equipment was deleted, each with the one it's wanted as
        """
        self._service, self._plan, self._info, self._deleted = service, plan, info, deleted
        self._questions, self._chosen = {str(one["id"]): one for one in questions}, chosen
        self._shown = option_tools.shown_options(questions, plan.answers)
        self._there, self._methods_there = service.there(info), service.methods_of(info)
        self._by_name: dict[str, Planned] = {}
        self._methods: dict[str, PlannedMethod] = {}

    def make(self) -> Plan:
        plan, blueprint = self._plan, self._plan.blueprint
        for question in plan.questions:
            self._equipment(question)
        for question in plan.questions:
            self._shares(question)
        if plan.swap is not None:
            # What the setup has is there: only the equipment is another
            plan.devices = list(self._by_name.values())
            return plan
        needed = needed_by(blueprint, plan.parts)
        for part, method in _in_order(blueprint.methods_of(plan.parts), plan):
            if part or not blueprint.has_parts or method.name in needed:
                self._method(part, method)
        plan.methods = list(self._methods.values())
        for part, item in _in_order(blueprint.items_of(plan.parts), plan):
            # What's for all parts is there for those that use it. Without parts there's nothing to choose
            if part or not blueprint.has_parts or item.name in needed:
                self._item(part, item)
        for one in blueprint.parts:
            if one.id in plan.parts and one.widgets:
                name = one.dashboard or (one.name if blueprint.has_parts else "")
                called = plan.name if not name else f"{plan.name}: {name}"
                widgets = tuple(self._widgets(one.rows) if one.rows else self._placed(one.placed))
                if widgets:
                    plan.dashboards.append(PlannedDashboard(one.id, called[:NAME_MAX], widgets))
        plan.devices = list(self._by_name.values())
        return plan

    def as_it_was(self) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
        """How the file and the answers had what's there: the options of its devices by their names, and the widgets
        of each part. With refill.Wanted for what was deleted since."""
        blueprint, items = self._plan.blueprint, dict[str, dict[str, Any]]()
        for part, method in blueprint.methods_of(self._plan.parts):
            if method.name in self._methods_there:
                self._method(part, method)
        there = [item for item in blueprint.items_of(self._plan.parts) if item[1].name in self._there]
        for part, item in there:
            self._item(part, item)
        for _, item in there:
            items[item.name] = {}
            for name, value in item.options.items():
                with contextlib.suppress(_LeftOut):
                    if not self._isnt_asked(value):
                        items[item.name][name] = _settled(self._resolved(value), self._all_there)
        shown = dict[str, list[dict[str, Any]]]()
        for one in blueprint.parts:
            for widget, options in self._shown_ones(one.widgets):
                with contextlib.suppress(_LeftOut):
                    found = {"kind": widget.kind, "name": widget.name, "options": _settled(options, self._all_there)}
                    shown.setdefault(one.id, []).append(found)
        return items, shown

    @property
    def _all_there(self) -> Made:
        return {**self._there, **self._methods_there}

    def _method(self, part: str, item: MethodItem) -> None:
        """A program or a schedule."""
        there = self._methods_there.get(item.name)
        if there is not None:
            planned = PlannedMethod(item.name, part, there.type, there.name, item.about, take=THERE, method=there)
            self._methods[item.name] = planned
            return
        if not self._holds(item.only_if):
            return
        name = f"{self._plan.name}: {item.title}" if item.title else self._plan.name
        planned = PlannedMethod(item.name, part, item.type, name[:NAME_MAX], item.about, optional=item.optional)
        self._methods[item.name] = planned
        if item.optional and self._chosen.get(item.name, {}).get("take") == OUT:
            planned.take, planned.why = OUT, "You left it out"
            return
        try:
            planned.settings = self._asked(item.options)
            planned.rows = [self._asked(row) for row in item.rows if self._holds(row.get("if"))]
        except _LeftOut as error:
            planned.take, planned.why = OUT, str(error)
            return
        # A value that isn't there with these answers isn't in any step
        others = [one for one in item.options.get("others", ()) if isinstance(one, Mapping)]
        out = {one.get("id") for one in others} - {one.get("id") for one in planned.settings.get("others", ())}
        for row in planned.rows:
            if isinstance(row.get("others"), dict):
                row["others"] = {id: value for id, value in row["others"].items() if id not in out}
            if isinstance(row.get("schedule"), Stands):
                # That's an ID by itself there
                row["schedule"] = {"id_of": row["schedule"]}

    def _asked(self, options: Mapping[str, Any]) -> dict[str, Any]:
        return {
            name: self._resolved(value)
            for name, value in options.items()
            if name != "if" and not self._isnt_asked(value)
        }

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

    def _shares(self, question: Mapping[str, Any]) -> None:
        """An answer that's another measurement of a device that's chosen for another question."""
        name = str(question["id"])
        answer = self._plan.answers.get(name)
        if question["type"] not in EQUIPMENT or not isinstance(answer, Mapping) or "with" not in answer:
            return
        there = [(of, one.channel) for of, one in self._service.offered_with(self._plan, question)]
        if name in self._shown and (answer["with"], answer.get("channel")) not in there:
            self._plan.errors[name] = "What this was of was chosen differently: choose this again"
            self._plan.answers[name] = None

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
            options = self._asked(item.options)
            for option in module.options:
                if option["id"] in options and option["type"] in ("code", "secret"):
                    planned.problem = f"A Blueprint can't set {option.get('label', option['id'])}: only you can"
                    return
            period = plan.answers.get(item.period["answer"]) if isinstance(item.period, Mapping) else item.period
            planned.period = float(period) if period else None
            # By name: what a channel's options are isn't an answer itself
            planned.channels = {
                number: {
                    name: {key: self._resolved(value) for key, value in one.items()}
                    if isinstance(one, Mapping)
                    else one
                    for name, one in given.items()
                }
                for number, given in item.channels.items()
            }
            planned.measurements = {number: dict(one) for number, one in item.measurements.items()}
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
        # The program of a run is filled in once that's there
        filled = {one["id"] for one in planned.module.options if one.get("by") and planned.options.get(one["by"])}
        missing = [one for one in option_tools.missing_required(planned.module.options, stored) if one not in filled]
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
            method = self._methods.get(value.name)
            there = method.method if method is not None else self._by_name[value.name].device
            if there is not None:
                return _settled(value, {value.name: there})
            kinds = f":{','.join(value.kinds)}" if value.kinds else ""
            target = "measurement" if value.target == "state" else value.target
            return {target: f"@{value.name}.{value.channel}{kinds}"}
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

    def _holds(self, condition: Any) -> bool:
        if condition is None:
            return True
        if isinstance(condition, list):
            return all(self._holds(one) for one in condition)
        name = str(condition["answer"])
        value = self._plan.answers.get(name) if name in self._shown else None
        if "given" in condition:
            return bool((value not in (None, "", [], {})) == condition["given"])
        return bool(value in condition["in"] if "in" in condition else value == condition["equals"])

    def _need(self, name: str) -> None:
        """Something else of the file. Raises _LeftOut when it isn't there."""
        found = self._by_name.get(name) or self._methods.get(name)
        if found is None:
            raise _LeftOut("It needs something that isn't added with these answers")
        if not found.is_there:
            how = "is left out" if found.take == OUT else "can't be added"
            raise _LeftOut(f"It needs {found.title}, which {how}")

    def _was_deleted(self, name: str) -> bool:
        """For ``as_it_was``: whether a device of the file isn't there, though the answers don't leave it out."""
        if self._deleted is None or name in self._by_name:
            return False
        items = self._plan.blueprint.items_of(self._plan.parts)
        return any(item.name == name and self._holds(item.only_if) for _, item in items)

    def _resolved(self, value: Any) -> Any:
        """A value of the file with the answers in it, and Stands for other devices. Raises _LeftOut when it's
        nothing without what's left out."""
        if isinstance(value, Mapping):
            if set(value) == {"answer"}:
                return self._answered(str(value["answer"]))
            if set(value) == {"state"}:
                return self._state(str(value["state"]))
            if set(value) == {"sum"}:
                return self._sum(value["sum"])
            if (named := referred(value)) is not None:
                target, _, channel = named[1].partition(".")
                if self._was_deleted(target):
                    return refill.Wanted("")
                self._need(target)
                return Stands(named[0], target, int(channel or 0))
            return {name: self._resolved(one) for name, one in value.items() if name != "if"}
        if isinstance(value, list | tuple):
            found, why = [], ""
            for one in value:
                if isinstance(one, Mapping) and not self._holds(one.get("if")):
                    continue
                try:
                    found.append(self._resolved(one))
                except _LeftOut as error:
                    why = str(error)
            if why and not found:
                # One line less in a graph is a graph still, and none isn't
                raise _LeftOut(why)
            return found
        return value

    def _sum(self, values: Sequence[Any]) -> Any:
        found = [self._resolved(one) for one in values]
        plain = [one.value if isinstance(one, refill.Given) else one for one in found]
        if any(one is None for one in plain):
            raise _LeftOut("It needs a number that isn't given")
        total = round(sum(plain), 9)
        return total if self._deleted is None else refill.Given(total)

    def _isnt_asked(self, value: Any) -> bool:
        """Whether an option follows a question that the other answers leave out: it's as the module has it then."""
        asked = isinstance(value, Mapping) and set(value) == {"answer"}
        return asked and str(value["answer"]) not in self._shown

    def _state(self, name: str) -> Any:
        """The measurement that records what a channel is at."""
        if name not in self._questions:
            of, _, number = name.partition(".")
            if self._was_deleted(of):
                return refill.Wanted("")
            self._need(of)
            return Stands("state", of, int(number or 0))
        value = self._answered(name)
        if isinstance(value, refill.Wanted):
            return replace(value, state=True)
        if isinstance(value, Stands):
            return replace(value, target="state")
        try:
            device = self._service.device_of_channel(str(value["channel"]))
        except NotFound:
            raise _LeftOut("The output isn't there any more") from None
        return _state_in(device, next(one for one in device.channels if one.id == value["channel"]))

    def _answered(self, name: str) -> Any:
        question = self._questions[name]
        value = self._plan.answers.get(name) if name in self._shown else None
        if question["type"] not in EQUIPMENT:
            return value if self._deleted is None else refill.Given(value)
        if value and self._deleted is not None and name in self._deleted:
            return refill.Wanted(self._deleted[name])
        if not value:
            raise _LeftOut(f"It needs an answer to “{question.get('label', name)}”")
        if "new" not in value and "with" not in value:
            return value
        of = str(value.get("with", name))
        self._need(of)
        return Stands(question["type"], of, int(value.get("channel", 0)), _kinds(question))

    def _shown_ones(self, widgets: Sequence[BlueprintWidget]) -> list[tuple[BlueprintWidget, dict[str, Any]]]:
        """The widgets that have something to show, with their options."""
        there = []
        for widget in widgets:
            with contextlib.suppress(_LeftOut):
                if self._holds(widget.only_if):
                    there.append((widget, {name: self._resolved(one) for name, one in widget.options.items()}))
        return there

    def _placed(self, widgets: Sequence[BlueprintWidget]) -> Iterator[PlannedWidget]:
        """Widgets that each have a place. Rows of the grid that are empty without those left out are closed, and the
        room of the others goes to a widget of the same width above or below, or else of the same height beside it."""
        there = self._shown_ones(widgets)
        kept = [one for one, _ in there]

        def rows_of(listed: Sequence[BlueprintWidget]) -> set[int]:
            return {row for one in listed if one.place for row in range(one.place[1], one.place[1] + one.place[3])}

        empty = rows_of(widgets) - rows_of(kept)

        def closed(place: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
            x, y, wide, high = place
            top, ends = (at - sum(row < at for row in empty) for at in (y, y + high))
            return x, top, wide, ends - top

        places = {id(one): closed(one.place) for one in kept if one.place}

        def taken(room: tuple[int, int, int, int]) -> bool:
            x, y, wide, high = room
            for one, (left, top, width, height) in places.items():
                if (left, width) == (x, wide) and y in (top + height, top - high):
                    places[one] = (left, min(top, y), width, height + high)
                    return True
            for one, (left, top, width, height) in places.items():
                if (top, height) == (y, high) and x in (left + width, left - wide):
                    places[one] = (min(left, x), top, width + wide, height)
                    return True
            return False

        free = [closed(one.place) for one in widgets if one.place and not any(one is other for other in kept)]
        free = [room for room in free if room[3]]
        # One that has taken some room may be beside more of it
        while len(rest := [room for room in free if not taken(room)]) < len(free):
            free = rest
        for widget, options in there:
            yield PlannedWidget(widget.kind, widget.name, places[id(widget)], options, widget.phone)

    def _widgets(self, rows: Sequence[Row]) -> Iterator[PlannedWidget]:
        """Those that have something to show, where the others leave their room to them."""
        y = 0
        for row in rows:
            there = self._shown_ones(row.widgets)
            shares, x = sum(widget.width for widget, _ in there), 0
            for index, (widget, options) in enumerate(there):
                ends = round(COLUMNS * sum(one.width for one, _ in there[: index + 1]) / shares)
                yield PlannedWidget(widget.kind, widget.name, (x, y, ends - x, row.height), options, widget.phone)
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
    shared: dict[str, Item | MethodItem] = {item.name: item for item in blueprint.methods}
    shared |= {item.name: item for item in blueprint.items}
    every = {part.id: _named_in(part) for part in blueprint.parts}
    waiting = {name for part, names in every.items() if part in parts for name in names}
    waiting |= {name for name in shared if not any(name in names for names in every.values())}
    found: set[str] = set()
    while waiting:
        name = waiting.pop()
        if name in shared and name not in found:
            found.add(name)
            waiting |= _names_of(shared[name])
        elif name not in shared:
            # A question's: a new device for it is there while a part asks for it
            found.add(name)
    return found


def _named_in(part: Part) -> set[str]:
    found: set[str] = set()
    for item in part.items:
        found |= _names_of(item)
    for method in part.methods:
        found |= _names_of(method)
    for widget in part.widgets:
        found |= _names(widget.options)
    return found


def _names_of(item: Item | MethodItem) -> set[str]:
    """The other things of the file that a device or a method needs to be there."""
    if isinstance(item, MethodItem):
        return _names(item.options) | _names(item.rows)
    return _names(item.options) | _names(item.channels) | ({item.parent} if item.parent else set())


def _names(value: Any) -> set[str]:
    """The other things of the file that a value names, and the questions."""
    if isinstance(value, Mapping):
        if set(value) == {"answer"}:
            return {str(value["answer"])}
        if set(value) == {"state"}:
            return {str(value["state"]).partition(".")[0]}
        if (named := referred(value)) is not None:
            return {named[1].partition(".")[0]}
        value = list(value.values())
    return {name for one in value for name in _names(one)} if isinstance(value, list | tuple) else set()


def _in_order(items: Sequence[tuple[str, _ItemT]], plan: Plan) -> list[tuple[str, _ItemT]]:
    """Each after what it refers to."""
    waiting, found, done = list(items), list[tuple[str, _ItemT]](), set[str]()
    names = {item.name for _, item in items}
    while waiting:
        ready = [(part, item) for part, item in waiting if not (_names_of(item) & names) - done]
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
        if asked[name]["type"] in EQUIPMENT and isinstance(value, Mapping) and ("new" in value or "with" in value)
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


def _settled(value: Any, made: Made) -> Any:
    """A plan's options with the IDs of what's there by now."""
    if isinstance(value, Stands):
        device = made.get(value.name)
        if device is None:
            raise _LeftOut("What it needs can't be added")
        if isinstance(device, MethodInfo):
            return {"method": device.id}
        if value.target == "device":
            return {"device": device.id}
        if value.target in ("channel", "state"):
            channel = next((one for one in device.channels if one.number == value.channel), None)
            if channel is None:
                raise _LeftOut(f"{device.name} has no channel {value.channel}")
            return {"channel": channel.id} if value.target == "channel" else _state_in(device, channel)
        fitting = [one for one in device.measurements if one.channel == value.channel]
        fitting = [one for one in fitting if one.kind in value.kinds] or fitting
        if not fitting:
            raise _LeftOut(f"{device.name} measures nothing on channel {value.channel}")
        return {"measurement": fitting[0].id}
    if isinstance(value, Mapping):
        if set(value) == {"id_of"}:
            return next(iter(_settled(value["id_of"], made).values()))
        return {name: _settled(one, made) for name, one in value.items()}
    return [_settled(one, made) for one in value] if isinstance(value, list) else value


def _state_in(device: DeviceInfo, channel: ChannelInfo) -> dict[str, str]:
    state = state_of(device, channel)
    if state is None:
        raise _LeftOut(f"The state of {device.name} isn't recorded")
    return {"measurement": state.id}


def _stood_for(value: Any) -> set[str]:
    """The names of what stands in a value for something that's added too."""
    if isinstance(value, Stands):
        return {value.name}
    inside = value.values() if isinstance(value, Mapping) else value if isinstance(value, list) else ()
    return {name for one in inside for name in _stood_for(one)}


def _kinds(question: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(question.get("kinds") or ())


def _shown_as(widget: WidgetInfo, board: DashboardInfo) -> str:
    """What a widget is called where it's one of several things: as when it uses something."""
    kind = WIDGETS.get(widget.kind)
    return f"{widget.name or (kind.name if kind else widget.kind)} (dashboard {board.name})"


def _with(value: Any, places: Sequence[tuple[dict[str, str], dict[str, str]]]) -> Any:
    """Options with another piece of equipment in the place of the one before."""
    if isinstance(value, Mapping):
        new = next((after for before, after in places if value == before), None)
        return dict(new) if new is not None else {name: _with(one, places) for name, one in value.items()}
    return [_with(one, places) for one in value] if isinstance(value, list) else value


def _known(info: SetupInfo) -> dict[str, Any]:
    return dict(info.answers.get("answers", {}))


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


def _others(blueprint: Blueprint, rows: Iterable[Setup]) -> list[Setup]:
    """The setups of another version of a Blueprint that are there."""
    return [
        row
        for row in rows
        if row.added_at is not None and row.blueprint == blueprint.id and row.blueprint_version != blueprint.version
    ]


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
        pieces=tuple(
            PieceInfo(one.part, one.name, one.device_id, one.dashboard_id, one.added, one.method_id)
            for one in row.pieces
        ),
    )
