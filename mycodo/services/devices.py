"""Devices: adding one from a module, changing its settings, deleting it, and what uses what.

Every rule about devices is here once. Sessions stay inside: callers get plain objects back
(DeviceInfo), never rows, so nothing outside can change the database by accident.
"""

import contextlib
import copy
import functools
import json
import logging
import math
import re
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, time
from enum import Enum
from pathlib import Path
from typing import Any, Final, Protocol, TypeVar

from pydantic import BaseModel
from sqlalchemy import Select, delete, func, or_, select, update
from sqlalchemy.orm import Session, object_session, selectinload

from mycodo import methods
from mycodo.db import (
    Channel,
    Database,
    Device,
    DeviceGroup,
    DeviceKind,
    DeviceState,
    Interlock,
    LogLevel,
    Measurement,
    Method,
    ProgramRun,
    Reference,
    Widget,
)
from mycodo.db.base import ids_from, new_id, utcnow
from mycodo.hardware.i2c import SYS
from mycodo.hardware.i2c import buses as i2c_buses
from mycodo.hardware.i2c import identity as bus_identity
from mycodo.module import ModuleError
from mycodo.module.program import IN_STEP, PROGRAM, RUN_MODULE, programs_of
from mycodo.registry import InvalidOptions, LoadedModule, Registry, UnknownModule, pre_output
from mycodo.registry import options as option_tools
from mycodo.registry.check import PERIOD_MAX
from mycodo.registry.commands import commands as declared_commands
from mycodo.services import rescale, waiting
from mycodo.services.linked import Link, links, switches_others
from mycodo.units import UnitError, Units
from mycodo.widgets import WIDGETS
from mycodo.zone import system_zone


class ServiceError(Exception):
    """Something that can't be done, with a message for the user."""


class NotFound(ServiceError):
    pass


class NotAllowed(ServiceError):
    pass


class CantCheck(ServiceError):
    """A module that isn't Mycodo's own couldn't be asked about its options: its process couldn't be had, or took
    too long. It isn't known whether anything is wrong with them."""


class Checks(Protocol):
    """Asks modules that aren't Mycodo's own about their options, each in a process of its own. Both raise
    CantCheck when that isn't possible now."""

    def validate(self, module: LoadedModule, options: BaseModel) -> None:
        """The module's own check. Raises InvalidOptions."""

    def upgrade(self, module: LoadedModule, version: int, options: dict[str, Any]) -> Any:
        """What the module makes of options that this older version of it saved. Raises what goes wrong."""


class _ToCheck(Exception):
    """Raised in the middle of a write: the module has to look at these options first. Nothing is written, and the
    database is free while it does."""

    def __init__(self, device_id: str, module: LoadedModule, options: BaseModel, key: str) -> None:
        super().__init__(key)
        self.device_id, self.module, self.options, self.key = device_id, module, options, key


class _OnlyLooked(Exception):
    """Raised at the end of a write that isn't to be saved."""


logger = logging.getLogger(__name__)
T = TypeVar("T")
# How often options are checked anew when others save the same device meanwhile
CHECKS_MOST = 3
# And how many devices of users' modules can be added or changed together
CHECKS_TOGETHER_MOST = 100
# Options that users' modules have looked at already, while several devices are written together (see together())
# each with what was wrong with them
_seen: ContextVar[Mapping[str, Exception | None] | None] = ContextVar("seen", default=None)
# The first channel number of a measurement the user lists. The module's own are below it
LISTED_FROM = 100


class Incomplete(ServiceError):
    """A device can't be activated: these required options have no value."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__(f"Set these options first: {', '.join(missing)}")
        self.missing = missing


@dataclass(frozen=True, slots=True)
class Use:
    """One option of a device, widget or method that uses something."""

    owner_kind: str
    owner_id: str
    owner_name: str
    option: str
    # device, channel, measurement or method
    target: str
    target_id: str


@dataclass(frozen=True, slots=True)
class UsedBy:
    """A line of what uses a device, for a person to read: who, what for, and what of the device."""

    # The device whose page shows it: the user itself, or the device an Action belongs to. None for what
    # has no page of its own (a widget, a method).
    page_kind: str | None
    page_id: str | None
    name: str
    # input, output, function, action, widget or method
    kind: str
    # Whether it's activated. None for what isn't activated or deactivated.
    enabled: bool | None
    # The option that names the device, as its page calls it
    what_for: str
    # The channel or measurement it uses, by name. Nothing for the device as a whole.
    target: str
    interlock: bool = False
    # The channel it uses, where it's one. None for a measurement, and for the device as a whole.
    channel_id: str | None = None
    # The Function that asks for it: the user itself, or the one its Action belongs to. None for the rest.
    function_id: str | None = None
    function_name: str = ""
    # It uses a measurement of the device: it reads it, and asks nothing of the device
    measurement: bool = False


@dataclass(frozen=True, slots=True)
class Uses:
    """A line of what a device uses, for a person to read: what, which part of it, and what for."""

    # The device that's used: the one a channel or a measurement belongs to
    device_id: str
    device_kind: str
    device_name: str
    # The channel or measurement of it, by name. Nothing for the device as a whole, or its only one.
    target: str
    # The option that names it, as its page calls it
    what_for: str
    # The Action that has it chosen, where it isn't the device itself
    action_id: str | None = None
    action_name: str = ""
    # For a channel: the other Functions that use it too, as ID and name. They share it.
    shared_with: tuple[tuple[str, str], ...] = ()


class InUse(ServiceError):
    """Something can't be deleted while these use it."""

    def __init__(self, name: str, uses: list[Use]) -> None:
        owners = sorted({use.owner_name for use in uses})
        super().__init__(f"{name} is used by {', '.join(owners)}")
        self.uses = uses


@dataclass(frozen=True, slots=True)
class ChannelInfo:
    id: str
    number: int
    name: str
    # The options its module declares for each channel
    options: dict[str, Any]
    # on_off, pwm or amount for an Output's channel, as the module declares it. Empty for the others.
    type: str = ""
    # Mycodo's own settings for an Output's channel: what it starts and stops as, its limits
    settings: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class InterlockInfo:
    """Two output channels that are never on together, each with its Output and what it's called."""

    channel_ids: tuple[str, str]
    device_ids: tuple[str, str]
    device_names: tuple[str, str]
    labels: tuple[str, str]
    # Seconds one has to be off before the other goes on
    wait: float


@dataclass(frozen=True, slots=True)
class MeasurementInfo:
    id: str
    # The channel's number
    channel: int | None
    kind: str
    # The unit values are in when they're recorded (after the change below, if there's one), the unit they're stored
    # in, and the unit to show them in (None: the preference)
    source_unit: str
    storage_unit: str
    display_unit: str | None
    name: str
    enabled: bool
    # A change applied to each value before it's stored: {"type": "linear", ...} or {"type": "equation", ...}
    transform: dict[str, Any] | None = None
    # Stored only when it changes (a switch, an Output's state): its value holds until the next one
    on_change: bool = False
    # The lowest and highest value it can have, in the unit the module reports (None: no limit)
    range: tuple[float | None, float | None] | None = None
    # Whether the user can have it rescaled
    can_be_rescaled: bool = False

    @property
    def reported_kind(self) -> str:
        """What the module reports, before it's rescaled."""
        return str(self.transform["of"]["kind"]) if self.transform else self.kind

    @property
    def reported_unit(self) -> str:
        return str(self.transform["of"]["unit"]) if self.transform else self.source_unit


@dataclass(frozen=True, slots=True)
class GroupInfo:
    """A named group of devices."""

    id: str
    name: str
    position: int


@dataclass(frozen=True, slots=True)
class Place:
    """Where a device is listed: its group (None: in none), and the device of its kind that's before it there
    (None: it's the first)."""

    group_id: str | None
    after: str | None
    # For an Action, which is in no group: the list of its parent's that it's in
    action_list: str | None = None


@dataclass(frozen=True, slots=True)
class Moved:
    """A device that was moved, with where it was: moving it there again undoes it."""

    device: "DeviceInfo"
    before: Place
    now: Place


@dataclass(frozen=True, slots=True)
class GroupChanged:
    """A group that was renamed or moved, with what it was called and which group it came after (None: it
    was the first): the same again with these undoes it."""

    group: GroupInfo
    name: str
    after: str | None


@dataclass(frozen=True, slots=True)
class GroupDeleted:
    """What a deleted group was: its name, the group it came after, and the devices it had, kind by kind in
    their order. ``add_group`` with these makes it again."""

    name: str
    after: str | None
    devices: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Arranged:
    """One part of the arrangement: a group (None: what's in no group) with its devices, each kind in its
    order."""

    group: GroupInfo | None
    devices: Mapping[str, Sequence["DeviceInfo"]]


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    id: str
    kind: str
    module: str
    # False when the device's module isn't loaded (a custom module that was removed)
    module_loaded: bool
    name: str
    enabled: bool
    parent_id: str | None
    # The group it's listed under, and its place among the devices there
    group_id: str | None
    position: int
    period: float | None
    start_offset: float | None
    log_level: str
    # What the module declares now, with its defaults for what was never saved. Passwords and
    # keys are None unless they were asked for.
    options: dict[str, Any]
    # False when the saved options don't fit the module any more (the module file was changed
    # without converting them): the device needs its options saved again before it can run
    options_valid: bool
    # The paths of the passwords and keys that have a saved value, so a page can say "saved"
    saved_secrets: tuple[str, ...]
    options_version: int
    channels: tuple[ChannelInfo, ...]
    measurements: tuple[MeasurementInfo, ...]
    created_at: datetime
    updated_at: datetime
    # For an Action: which of its parent's lists it's in, and whether the next one begins without waiting
    # for it. For a Function or an Input: what happens when its Actions are asked for while they still run.
    action_list: str = ""
    no_wait: bool = False
    actions_again: str = "skip"
    # The channels a Function keeps off until it knows that it needn't, also when its options don't fit its module
    keeps_off: tuple[str, ...] = ()


class _Unset(Enum):
    UNSET = "unset"


UNSET: Final = _Unset.UNSET

_LIST_ITEM = re.compile(r"(.*)\.(\d+)")
MEASUREMENT_NAME_MAX = 100
NAME_MAX = 100
# A channel's settings that are Mycodo's own, the same for every output: kept in the channel's
# options under this key, beside the ones its module declares
CHANNEL_SETTINGS: Final = "mycodo"
# What a Function was in the middle of is saved with this before its name: it ends when it's deactivated
RUN_KEY: Final = "run:"
# And in that, the place it has in each method it follows, by the option. The daemon's own: its module
# doesn't see it.
METHOD_KEY: Final = f"{RUN_KEY}method:"
# Under this, whether a device that records what a method gives was ever active with one
RECORDED_KEY: Final = "recorded:method"
# What a Function or an Input does when its Actions are asked for while they still run: leave it, or end
# the run and begin again from the first one
# The command every Input has
MEASURE: Final = "measure"
SKIP: Final = "skip"
START_OVER: Final = "start_over"
# Actions one list can have
ACTIONS_MOST: Final = 50
# A channel's default state is what it's at when Mycodo starts, and whenever no Function controls it.
# The other is what it's set to when its device stops. A PWM channel can have a duty cycle for either.
# "keep" leaves it as it is, for either: nothing is switched. That isn't "as it was" at the start: how long the
# system was off isn't known, so switching something on because it was on then can be dangerous.
DEFAULT_STATES: Final = ("off", "on", "keep")
SHUTDOWN_STATES: Final = ("off", "on", "keep")
# Seconds the limits can be at most: a week
LIMIT_MAX: Final = 7 * 86400.0
# What follows a longest time on: seconds of rest, and what's asked for counts again, or this, until a
# user says so
STAY_OFF: Final = "stay_off"
CHANNEL_DEFAULTS: Final[Mapping[str, Any]] = {
    "default": "off",
    "shutdown": "off",
    # Whether what's asked for is sent each time, though the output is at that already. None: as its module's
    # kind of connection has it (sends_again())
    "force": None,
    # Whether a duty cycle is recorded as 100 minus what it is
    "record_inverted": False,
    # Seconds it stays on at least, stays off at least, and stays on at most. 0 is no limit.
    "min_on": 0.0,
    "min_off": 0.0,
    "max_on": 0.0,
    # To be chosen with a longest time on: it isn't filled in
    "after_max_on": None,
    # The Functions a user put in an order, by their IDs: the first of them that works decides alone, on
    # and off. The ones that aren't in it count together, after these.
    "order": (),
}
# Beside those, and kept in a table of their own: the channels it's never on together with, each as
# {"channel": its ID, "wait": the seconds one of the two has to be off before the other goes on}. It
# holds for both channels, and is shown and changed on either.
INTERLOCKS: Final = "interlocks"
# And what such a use is called, among those of a device
NEVER_WITH: Final = "never on together with"
# The measurement Mycodo records a channel's state in, by the channel's type: a kind and the unit its
# values are in. 1 and 0 for on and off, the duty cycle for PWM, and a negative value for "not known".
STATE_MEASUREMENTS: Final[Mapping[str, tuple[str, str]]] = {
    "on_off": ("boolean", "bool"),
    "pwm": ("duty_cycle", "percent"),
}


def channel_settings(stored: Mapping[str, Any]) -> dict[str, Any]:
    """A channel's own settings from what's saved, with the defaults for what isn't."""
    saved = stored.get(CHANNEL_SETTINGS)
    saved = saved if isinstance(saved, Mapping) else {}
    settings = {key: saved.get(key, default) for key, default in CHANNEL_DEFAULTS.items()}
    settings["order"] = list(settings["order"])
    return settings


def state_of(device: DeviceInfo, channel: ChannelInfo) -> MeasurementInfo | None:
    """The measurement that an Output channel's state is recorded in."""
    kind = STATE_MEASUREMENTS.get(channel.type, ("", ""))[0]
    return next((one for one in device.measurements if one.channel == channel.number and one.kind == kind), None)


def measured_on(device: DeviceInfo, number: int) -> MeasurementInfo | None:
    """What a device measures on a channel. For an Output's that also measures something, that and not its state."""
    of = [one for one in device.measurements if one.channel == number]
    states = {found.id for channel in device.channels if (found := state_of(device, channel)) is not None}
    return next((one for one in of if one.id not in states), of[0] if of else None)


def can_be_left(module: LoadedModule) -> bool:
    """Whether an Output's channel can be left as it is when Mycodo starts. A pin of the board is taken then, and
    what's at it afterwards is only known where the module can read it."""
    return "get" in module.methods or "gpio" not in module.declaration.get("interfaces", ())


def sends_again(module: LoadedModule) -> bool:
    """Whether an Output's channel is sent a command again, if the user didn't say: one that can have missed it,
    over the network or a radio, and one that switches such others."""
    return switches_others(module) or bool({"network", "bluetooth"} & set(module.declaration.get("interfaces", ())))


GROUPED_KINDS = (DeviceKind.INPUT, DeviceKind.OUTPUT, DeviceKind.FUNCTION)
# The shortest time between two runs of a device. Shorter than this, a device keeps the daemon,
# InfluxDB and every open page busy with itself.
PERIOD_MIN = 0.1
# The largest place in a list that's taken: far more than there are devices, and it can be stored
POSITION_MOST = 2**31 - 1


def runs_are_over(session: Session, device_ids: Sequence[str], when: datetime, how: str) -> None:
    """The runs of a program that these devices still have are over, as the log of runs keeps it
    (``mycodo.services.runs``)."""
    session.execute(
        update(ProgramRun)
        .where(ProgramRun.device_id.in_(device_ids), ProgramRun.ended.is_(None))
        .values(ended=when, how=how)
        .execution_options(synchronize_session=False)
    )


class DeviceService:
    def __init__(self, database: Database, registry: Registry, sys: Path = SYS, checks: Checks | None = None) -> None:
        """
        :param sys: the system's /sys, where a bus's place in the system is read from
        :param checks: what asks users' modules about their options. None: nothing can here
        """
        self._checks = checks
        self._database = database
        self._registry = registry
        self._sys = sys

    def get(self, device_id: str, secrets: bool = False) -> DeviceInfo:
        """A device. Passwords and keys in its options are left out unless ``secrets`` is asked for."""
        with self._database.read() as session:
            return self._info(self._device(session, device_id), secrets)

    def all(self, kind: str | None = None, parent_id: str | None = None, secrets: bool = False) -> list[DeviceInfo]:
        """Devices in their order: all of a kind, or the Actions of a parent."""
        query = select(Device).order_by(Device.kind, Device.position, Device.created_at).options(*_WITH_ITS_PARTS)
        if kind is not None:
            query = query.where(Device.kind == kind)
        if parent_id is not None:
            query = query.where(Device.parent_id == parent_id)
        with self._database.read() as session:
            return [self._info(device, secrets) for device in session.scalars(query)]

    def ids(self, kind: str) -> set[str]:
        """Only which there are, for what asks often."""
        with self._database.read() as session:
            return set(session.scalars(select(Device.id).where(Device.kind == kind)))

    def add(
        self,
        kind: str,
        module_id: str,
        *,
        name: str | None = None,
        parent_id: str | None = None,
        options: Mapping[str, Any] | None = None,
        edit_code: bool = False,
        group_id: str | None = None,
        new_group: str | None = None,
        action_list: str = "",
    ) -> DeviceInfo:
        """Add a device of a module, not active yet, with its channels and measurements as the module declares them.

        Options not given get the module's defaults. ``edit_code`` says whether the user may set
        options that hold Python code. It's listed last among those of its kind in its group (``group_id``),
        or in no group. With ``new_group``, a group of that name is made for it, as the last one: together
        with the device, so no empty group stays when the device can't be added. An Action is the last of
        its parent's, in the list that's named (``action_list``) where its parent has several.
        """
        add = functools.partial(
            self._add, kind, module_id, name, parent_id, options, edit_code, group_id, new_group, action_list
        )
        return self._with_checks(add)

    def _add(
        self,
        kind: str,
        module_id: str,
        name: str | None,
        parent_id: str | None,
        options: Mapping[str, Any] | None,
        edit_code: bool,
        group_id: str | None,
        new_group: str | None,
        action_list: str,
        checked: Collection[str],
    ) -> DeviceInfo:
        module = self._module(kind, module_id)
        declaration = module.declaration
        with self._database.write() as session:
            if (kind == DeviceKind.ACTION) != (parent_id is not None):
                raise NotAllowed("An Action is added to a Function or an Input, and only an Action is")
            if (group_id is not None or new_group is not None) and parent_id is not None:
                raise NotAllowed("An Action is listed under the device it belongs to, not in a group")
            if new_group is not None:
                if group_id is not None:
                    raise NotAllowed("A device is added to a group that's there, or to a new one, not both")
                made = DeviceGroup(name=_group_name(new_group), position=len(self._groups(session)))
                session.add(made)
                session.flush()
                group_id = made.id
            elif group_id is not None:
                self._group(session, group_id)
            if parent_id is not None:
                parent = self._device(session, parent_id)
                parent_module = self._registry.find(parent.kind, parent.module)
                runs_actions = parent.kind == DeviceKind.INPUT or (
                    parent_module is not None and parent_module.declaration.get("actions", False)
                )
                if parent.kind not in declaration["applies_to"] or not runs_actions:
                    raise NotAllowed(f"{module.name} can't be added to {parent.name}")
                self._check_list(session, parent, action_list)
            elif action_list:
                raise NotAllowed("Only an Action is in a list of Actions")
            position = session.scalar(
                select(func.coalesce(func.max(Device.position) + 1, 0)).where(
                    Device.kind == kind,
                    Device.parent_id == parent_id if parent_id else Device.parent_id.is_(None),
                    Device.group_id == group_id if group_id else Device.group_id.is_(None),
                )
            )
            device = Device(
                kind=kind,
                module=module.id,
                module_options_version=module.options_version,
                name=(name or "").strip() or module.name,
                parent_id=parent_id,
                group_id=group_id,
                position=position or 0,
                period=_default_period(module),
                action_list=action_list,
            )
            session.add(device)
            self._declared_channels(session, device, module)
            session.flush()
            self._set_options(session, device, module, options or {}, edit_code, checked)
            self._not_its_functions_own(session, device, module)
            self._commands_there_are(session, device, module)
            session.flush()
            return self._info(device, secrets=False)

    def _declared_channels(self, session: Session, device: Device, module: LoadedModule) -> list[str]:
        """Give a device the channels and measurements its module declares and it doesn't have: all of them when it's
        new, and those of a newer version of its module later. What it has stays as it is, with its history and what
        the user set. Returns what was added, in words."""
        declaration, added = module.declaration, []
        channel_options = option_tools.to_stored(option_tools.validate(module.channel_options_model, {}))
        always = {declared["channel"] for declared in declaration.get("measurements", [])}
        items = (device.options or {}).get(declaration.get("measurements_from") or "") or []
        listed = {str(item.get(option_tools.ITEM_ID)) for item in items if isinstance(item, Mapping)}
        for channel in device.channels:
            if channel.number in always and any(one.id in listed for one in channel.measurements):
                # One the user listed has a number the module uses itself by now: it gets another, and keeps the rest
                channel.number = max(LISTED_FROM - 1, *(other.number for other in device.channels)) + 1
                session.flush()
        channels = {channel.number: channel for channel in device.channels}
        before = set(channels)

        def channel_of(number: int, name: str = "") -> Channel:
            if number not in channels:
                channels[number] = Channel(number=number, name=name, options=dict(channel_options))
                device.channels.append(channels[number])
            return channels[number]

        for declared in declaration.get("channels", []):
            if declared["channel"] not in channels:
                channel_of(declared["channel"], declared.get("name", ""))
                added.append(declared.get("name") or f"channel {declared['channel']}")
        own = []
        for index, declared in enumerate(declaration.get("measurements", [])):
            channel = channel_of(declared["channel"])
            # An Output's channel can have one of the module's beside what it's set to. For the others a value is
            # recorded by its channel, and its measurement can be of another kind by now: the method's it follows
            has = [
                one for one in channel.measurements if device.kind != DeviceKind.OUTPUT or one.kind == declared["kind"]
            ]
            if has:
                own += has
                reported = _reported(has[0])
                if not declared.get("values_of") and reported != (declared["kind"], declared["unit"]):
                    logger.warning(
                        "%s of %s was %s in %s, and %s has it as %s in %s now: what's recorded is still taken for the "
                        "first. In a module, something else that's measured gets a new channel number",
                        declared.get("name") or f"Channel {declared['channel']}",
                        device.name,
                        *reported,
                        module.name,
                        declared["kind"],
                        declared["unit"],
                    )
                continue
            own.append(
                Measurement(
                    device=device,
                    kind=declared["kind"],
                    source_unit=declared["unit"],
                    name=declared.get("name", ""),
                    enabled=declared.get("enabled", True),
                    position=index,
                )
            )
            channel.measurements.append(own[-1])
            added.append(declared.get("name") or declared["kind"])
        if device.kind == DeviceKind.OUTPUT:
            # What a channel is set to is recorded, whatever the module: Mycodo adds the measurement
            # for the channel's type where the module doesn't declare one of that kind for the channel
            for declared in declaration.get("channels", []):
                channel = channels[declared["channel"]]
                state = STATE_MEASUREMENTS.get(declared["type"])
                if state is not None and not any(one.kind == state[0] for one in channel.measurements):
                    channel.measurements.append(
                        Measurement(
                            device=device, kind=state[0], source_unit=state[1], position=len(device.measurements)
                        )
                    )
                    if declared["channel"] in before:
                        # It's of another type now: on or off before, and a duty cycle now
                        added.append(state[0])
        if added:
            # The module's own come first, as it lists them, and then the others: those the user listed, an Output's
            # states, and what the module had once
            rest = sorted((one for one in device.measurements if one not in own), key=lambda one: one.position)
            for index, one in enumerate([*own, *rest]):
                one.position = index
        device.channels.sort(key=lambda channel: channel.number)
        return added

    def add_what_is_new(self, device_ids: Iterable[str] | None = None) -> dict[str, list[str]]:
        """Give the devices that are there the channels and measurements a newer version of their module has.

        Run when Mycodo starts, and for a user's module once its file was read. Returns what was added, by device ID.

        :param device_ids: only these. None: all whose module is there
        """
        only = set(device_ids) if device_ids is not None else None
        with self._database.read() as session:
            has = dict[str, tuple[str, str, set[Any]]]()
            for device_id, kind, module_id, number, *measured in session.execute(
                select(Device.id, Device.kind, Device.module, Channel.number, Measurement.kind, Measurement.source_unit)
                .outerjoin(Channel, Channel.device_id == Device.id)
                .outerjoin(Measurement, Measurement.channel_id == Channel.id)
            ):
                has.setdefault(device_id, (kind, module_id, set()))[2].update(
                    (number, (number, measured[0]), (number, *measured))
                )
        found = {}
        for device_id, (kind, module_id, there) in has.items():
            module = self._registry.find(kind, module_id)
            if module is None or (only is not None and device_id not in only):
                continue
            measures = module.declaration.get("measurements", [])
            wanted: set[Any] = {one["channel"] for one in [*module.declaration.get("channels", []), *measures]}
            # An Output's channel that's there can have gained one, and another kind or unit is worth a warning. One
            # that follows what's picked in the options is what that is
            wanted |= {(one["channel"], one["kind"], one["unit"]) for one in measures if not one.get("values_of")}
            if kind == DeviceKind.OUTPUT:
                wanted |= {
                    (one["channel"], STATE_MEASUREMENTS[one["type"]][0])
                    for one in module.declaration["channels"]
                    if one["type"] in STATE_MEASUREMENTS
                }
            if wanted <= there and not module.declaration.get("measurements_from"):
                continue
            try:
                with self._database.write() as session:
                    device = session.get(Device, device_id)
                    had = {one.id for one in device.measurements} if device is not None else set()
                    added = self._declared_channels(session, device, module) if device is not None else []
                    if device is not None and added:
                        session.flush()
                        gained = [one for one in device.measurements if one.id not in had]
                        self._measures_a_method(session, device, module, device.options, gained)
            except Exception:
                # The device goes on with what it has, and the others get theirs
                logger.exception("Device %s couldn't be given what's new in %s", device_id, module.name)
                continue
            if added:
                found[device_id] = added
        return found

    def _check_list(self, session: Session, parent: Device, action_list: str, but: str = "") -> None:
        """Raises NotAllowed when a parent has no such list of Actions, or the list is full.

        :param but: the ID of an Action that's in it already, and isn't counted
        """
        lists = action_lists(parent.kind, self._registry.find(parent.kind, parent.module))
        if action_list not in lists:
            raise NotAllowed(
                f"{parent.name} has several lists of Actions: say which one it's in"
                if not action_list
                else f"{parent.name} has no list of Actions called {action_list[:40]}"
            )
        there = session.scalar(
            select(func.count())
            .select_from(Device)
            .where(Device.parent_id == parent.id, Device.action_list == action_list, Device.id != but)
        )
        if (there or 0) >= ACTIONS_MOST:
            raise NotAllowed(f"A list has {ACTIONS_MOST} Actions at most")

    def _commands_there_are(self, session: Session, device: Device, module: LoadedModule) -> None:
        """Raises InvalidOptions for an option that names a command (``command_of``) the chosen device hasn't."""
        for option in module.options:
            named, of = device.options.get(option["id"]), device.options.get(option.get("command_of", ""))
            if not option.get("command_of") or not named or not isinstance(of, Mapping):
                continue
            target = session.get(Device, of.get("device"))
            found = self._registry.find(target.kind, target.module) if target is not None else None
            if target is None or found is None:
                # Its module isn't there, or not yet (users' files are still being read at a start): what
                # it has isn't known, and that's no reason not to save
                continue
            known = commands_of(target.kind, found)
            if all(command != named for command, _ in known):
                has = ", ".join(command for command, _ in known)
                raise InvalidOptions(
                    {
                        option["id"]: f"{target.name} has no such command. It has: {has}"
                        if has
                        else f"{target.name} has no commands"
                    }
                )

    def _not_its_functions_own(self, session: Session, device: Device, module: LoadedModule) -> None:
        """Raises InvalidOptions for an Action that switches a channel its own Function controls: there it would
        be the Function's own request, which the Function's next run takes away again."""
        if device.parent_id is None:
            return
        parent = self._device(session, device.parent_id)
        parent_module = self._registry.find(parent.kind, parent.module)
        if parent_module is None:
            return
        controlled = {
            *option_tools.controlled(parent_module.options, parent.options),
            *option_tools.held(parent_module.options, parent.options),
        }
        for used in option_tools.references(module.options, device.options):
            if used.target == "channel" and used.id in controlled:
                raise InvalidOptions(
                    {used.option: f"{parent.name} controls this channel itself: its own Actions can't switch it"}
                )

    def update(
        self,
        device_id: str,
        *,
        name: str | _Unset = UNSET,
        enabled: bool | _Unset = UNSET,
        period: float | None | _Unset = UNSET,
        start_offset: float | None | _Unset = UNSET,
        log_level: str | _Unset = UNSET,
        position: int | _Unset = UNSET,
        options: Mapping[str, Any] | _Unset = UNSET,
        edit_code: bool = False,
        action_list: str | _Unset = UNSET,
        no_wait: bool | _Unset = UNSET,
        actions_again: str | _Unset = UNSET,
    ) -> DeviceInfo:
        """Change what's given and leave the rest.

        ``options`` is all of the device's options. A password or key given as None keeps its
        saved value, since pages never get those to send back. Activating a device needs every
        required option set. ``action_list`` and ``no_wait`` are an Action's, ``actions_again`` is
        for a device that has Actions.
        """
        ran = (action_list, no_wait, actions_again)
        return self._with_checks(
            functools.partial(
                self._update,
                device_id,
                name,
                enabled,
                period,
                start_offset,
                log_level,
                position,
                options,
                edit_code,
                ran,
            )
        )

    def change_options(self, device_id: str, values: Mapping[str, Any]) -> DeviceInfo:
        """Change some of a device's options and leave the others as they are at that moment. For its own
        module. Returns the device with its passwords and keys, as the daemon has it."""
        nothing = (UNSET, UNSET, UNSET, UNSET, UNSET, UNSET)
        self._with_checks(
            functools.partial(self._update, device_id, *nothing, values, False, (UNSET, UNSET, UNSET), some=True)
        )
        return self.get(device_id, secrets=True)

    def _update(
        self,
        device_id: str,
        name: str | _Unset,
        enabled: bool | _Unset,
        period: float | None | _Unset,
        start_offset: float | None | _Unset,
        log_level: str | _Unset,
        position: int | _Unset,
        options: Mapping[str, Any] | _Unset,
        edit_code: bool,
        ran: tuple[str | _Unset, bool | _Unset, str | _Unset],
        checked: Collection[str],
        some: bool = False,
    ) -> DeviceInfo:
        """
        :param some: the options given are some of them, and the others stay
        """
        with self._database.write() as session:
            device = self._device(session, device_id)
            self._set_how_actions_run(session, device, *ran)
            if not isinstance(name, _Unset):
                if not name.strip():
                    raise ServiceError("A device needs a name")
                if len(name.strip()) > NAME_MAX:
                    raise ServiceError(f"A device's name has at most {NAME_MAX} characters")
                device.name = name.strip()
            if not isinstance(period, _Unset):
                if period is not None and not (math.isfinite(period) and period > 0):
                    raise ServiceError("The period is a number of seconds above 0")
                if period is not None and period < PERIOD_MIN:
                    raise ServiceError(f"The period is at least {PERIOD_MIN:g} seconds")
                if period is not None and period > PERIOD_MAX:
                    raise ServiceError("The period is 10 years at most")
                device.period = period
            if not isinstance(start_offset, _Unset):
                if start_offset is not None and not (math.isfinite(start_offset) and start_offset >= 0):
                    raise ServiceError("The start offset can't be below 0")
                if start_offset is not None and start_offset > PERIOD_MAX:
                    # As long as the longest period: a device with more would never run
                    raise ServiceError("The start offset is 10 years at most")
                device.start_offset = start_offset
            if not isinstance(log_level, _Unset):
                if log_level not in tuple(LogLevel):
                    raise ServiceError(f"The log level is one of {', '.join(LogLevel)}")
                device.log_level = log_level
            if not isinstance(position, _Unset):
                if isinstance(position, bool) or not isinstance(position, int) or abs(position) > POSITION_MOST:
                    raise ServiceError("The position is a whole number, such as 0 for the first")
                device.position = position
            module = self._registry.find(device.kind, device.module)
            if not isinstance(options, _Unset):
                if module is None:
                    raise ServiceError(f"The module {device.module} isn't installed, so its options can't be changed")
                was = dict(device.options or {})
                if some:
                    options = {**was, **options}
                self._set_options(session, device, module, options, edit_code, checked, by_itself=some)
                self._take_along(session, device, module, was, checked)
                self._not_its_functions_own(session, device, module)
                self._commands_there_are(session, device, module)
                # All of them, as this version of the module has them
                device.module_options_version = module.options_version
            if not isinstance(enabled, _Unset | bool):
                raise ServiceError("A device is active or not: enabled is true or false")
            activating = enabled is True and not device.enabled
            if enabled is False and device.enabled:
                # It begins anew when it's activated again: a Function, and any device with a method. So do
                # its Actions, which run only while it does.
                ending = select(Device.id).where((Device.id == device.id) | (Device.parent_id == device.id))
                runs_are_over(session, [device.id], utcnow(), "off")
                session.execute(
                    delete(DeviceState).where(
                        DeviceState.device_id.in_(ending), DeviceState.key.startswith(RUN_KEY, autoescape=True)
                    )
                )
            if not isinstance(enabled, _Unset):
                device.enabled = enabled
            # Checked when it's activated and when an active device's options change. Renaming an
            # active device whose module is gone is still possible.
            if device.enabled and (activating or not isinstance(options, _Unset)):
                if module is None:
                    raise ServiceError(f"The module {device.module} isn't installed, so the device can't be activated")
                try:
                    # As they're given out: an option the module no longer has doesn't count
                    missing = _missing(module, device.options)
                except InvalidOptions as error:
                    raise InvalidOptions({"options": f"Save the device's options first: {error}"}) from None
                if missing:
                    raise Incomplete(missing)
            records = device.enabled and module is not None and _measures_methods(module)
            if records and session.get(DeviceState, (device.id, RECORDED_KEY)) is None:
                session.add(DeviceState(device_id=device.id, key=RECORDED_KEY, value=True))
            session.flush()
            return self._info(device, secrets=False)

    def _set_how_actions_run(
        self,
        session: Session,
        device: Device,
        action_list: str | _Unset,
        no_wait: bool | _Unset,
        actions_again: str | _Unset,
    ) -> None:
        if not isinstance(action_list, _Unset) and action_list != device.action_list:
            if device.parent_id is None or not isinstance(action_list, str):
                raise NotAllowed("Only an Action is in a list of Actions")
            self._check_list(session, self._device(session, device.parent_id), action_list, but=device.id)
            device.action_list = action_list
        if not isinstance(no_wait, _Unset):
            if not isinstance(no_wait, bool):
                raise ServiceError("Whether the next Action waits for this one is true or false")
            if no_wait and device.parent_id is None:
                raise NotAllowed("Only an Action can be gone on from without waiting")
            device.action_no_wait = no_wait
        if not isinstance(actions_again, _Unset):
            if actions_again not in (SKIP, START_OVER):
                raise ServiceError(f"Actions asked for while they still run: {SKIP} or {START_OVER}")
            if not action_lists(device.kind, self._registry.find(device.kind, device.module)):
                raise NotAllowed(f"{device.name} has no Actions")
            device.actions_again = actions_again

    def device_of_measurement(self, measurement_id: str) -> DeviceInfo:
        """The device a measurement belongs to."""
        with self._database.read() as session:
            measurement = session.get(Measurement, measurement_id)
            if measurement is None:
                raise NotFound("There's no such measurement")
            return self._info(measurement.device, secrets=False)

    def update_measurement(
        self,
        measurement_id: str,
        *,
        name: str | _Unset = UNSET,
        enabled: bool | _Unset = UNSET,
        display_unit: str | None | _Unset = UNSET,
    ) -> DeviceInfo:
        """Change what's given of a measurement: its name, whether it's recorded, and the unit it's shown in.

        Returns its device. ``display_unit`` None is the user's unit preference.
        """
        changes = {"name": name, "enabled": enabled, "display_unit": display_unit}
        given = {key: value for key, value in changes.items() if not isinstance(value, _Unset)}
        with self._database.write() as session:
            measurement = session.get(Measurement, measurement_id)
            if measurement is None:
                raise NotFound("There's no such measurement")
            self._change_measurement(session, measurement, given)
            session.flush()
            return self._info(measurement.device, secrets=False)

    def device_of_channel(self, channel_id: str) -> DeviceInfo:
        """The device a channel belongs to."""
        with self._database.read() as session:
            channel = session.get(Channel, channel_id)
            if channel is None:
                raise NotFound("There's no such channel")
            return self._info(channel.device, secrets=False)

    def update_channel(
        self,
        channel_id: str,
        *,
        name: str | _Unset = UNSET,
        options: Mapping[str, Any] | _Unset = UNSET,
        settings: Mapping[str, Any] | _Unset = UNSET,
    ) -> DeviceInfo:
        """Change what's given of a channel. Returns its device.

        ``options`` are all of the options its module declares for a channel. ``settings`` are
        the ones of Mycodo's own that change (its default state, what it stops as, its limits,
        what it's never on together with), for an Output's channel.

        The device counts as changed only when ``options`` are given: the daemon takes a name
        and Mycodo's own settings up without starting the device again, which would switch it.
        """
        with self._database.write() as session:
            channel = session.get(Channel, channel_id)
            if channel is None:
                raise NotFound("There's no such channel")
            device = channel.device
            stored = dict(channel.options)
            if not isinstance(name, _Unset):
                if not isinstance(name, str) or len(name.strip()) > NAME_MAX:
                    raise ServiceError(f"A channel's name has at most {NAME_MAX} characters")
                channel.name = name.strip()
            if not isinstance(options, _Unset):
                module = self._registry.find(device.kind, device.module)
                if module is None:
                    raise NotAllowed(f"The module {device.module} isn't installed, so the channel can't be changed")
                checked = option_tools.to_stored(option_tools.validate(module.channel_options_model, dict(options)))
                stored = checked | ({CHANNEL_SETTINGS: stored[CHANNEL_SETTINGS]} if CHANNEL_SETTINGS in stored else {})
                device.updated_at = utcnow()
            if not isinstance(settings, _Unset):
                if device.kind != DeviceKind.OUTPUT:
                    raise NotAllowed("Only an Output's channel has these settings")
                module = self._registry.find(device.kind, device.module)
                declared = module.declaration.get("channels", []) if module is not None else []
                kind = next((one["type"] for one in declared if one["channel"] == channel.number), "")
                if not isinstance(settings, Mapping):
                    raise ServiceError("The settings are given by name")
                merged = channel_settings(stored) | {k: v for k, v in settings.items() if k != INTERLOCKS}
                checked = self._checked_settings(kind, merged)
                if checked["default"] == "keep" and module is not None and not can_be_left(module):
                    raise ServiceError(
                        "This output can't be left as it is when Mycodo starts: a pin is set up then, and it can't be "
                        "read what it's at"
                    )
                are_functions = select(Device.id).where(Device.kind == DeviceKind.FUNCTION, Device.parent_id.is_(None))
                functions = set(session.scalars(are_functions))
                if "order" in settings and (unknown := [one for one in checked["order"] if one not in functions]):
                    raise ServiceError(f"The order has something that isn't a Function: {unknown[0]}")
                # One that was deleted since isn't kept
                checked["order"] = [one for one in checked["order"] if one in functions]
                stored[CHANNEL_SETTINGS] = checked
                if INTERLOCKS in settings:
                    self._set_interlocks(session, channel, settings[INTERLOCKS])
            channel.options = stored
            session.flush()
            return self._info(device, secrets=False)

    @staticmethod
    def _checked_settings(kind: str, given: Mapping[str, Any]) -> dict[str, Any]:
        unknown = set(given) - set(CHANNEL_DEFAULTS)
        if unknown:
            raise ServiceError(f"A channel has no setting called {sorted(unknown)[0]}")
        settings: dict[str, Any] = {}
        for key, states in (("default", DEFAULT_STATES), ("shutdown", SHUTDOWN_STATES)):
            value = given[key]
            if isinstance(value, str):
                if value not in states:
                    raise ServiceError(f"{key} is one of {', '.join(states)}" + (", or a duty cycle" * (kind == "pwm")))
            elif (
                kind != "pwm" or isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 100
            ):
                wanted = f"one of {', '.join(states)}"
                raise ServiceError(
                    f"{key} is {wanted}, or a duty cycle from 0 to 100" if kind == "pwm" else f"{key} is {wanted}"
                )
            else:
                value = float(value)
            settings[key] = value
        if not isinstance(given["force"], bool | None) or not isinstance(given["record_inverted"], bool):
            raise ServiceError("force and record_inverted are true or false")
        settings["force"], settings["record_inverted"] = given["force"], given["record_inverted"]
        if settings["record_inverted"] and kind != "pwm":
            raise ServiceError("Only a duty cycle can be recorded inverted")
        for key, label in (
            ("min_on", "The shortest time on"),
            ("min_off", "The shortest time off"),
            ("max_on", "The longest time on"),
        ):
            settings[key] = _seconds(given[key], label)
        if settings["max_on"] and settings["max_on"] < settings["min_on"]:
            raise ServiceError("The longest time on can't be shorter than the shortest time on")
        after = given["after_max_on"]
        if after is not None and after != STAY_OFF:
            after = _seconds(after, "The rest after the longest time on")
            if not after:
                raise ServiceError("The rest after the longest time on is more than 0 seconds")
        if settings["max_on"] and after is None:
            raise ServiceError(
                "Say what happens after the longest time on: a rest in seconds, or that it stays off until "
                f'someone says so (after_max_on, seconds or "{STAY_OFF}")'
            )
        settings["after_max_on"] = after
        order = given["order"]
        listed = isinstance(order, list | tuple) and all(isinstance(one, str) for one in order)
        if not listed:
            raise ServiceError("The order is a list of Functions, by their IDs")
        if len(set(order)) != len(order):
            raise ServiceError("A Function is in the order once")
        settings["order"] = list(order)
        return settings

    def _set_interlocks(self, session: Session, channel: Channel, given: Any) -> None:
        """Make these the channels it's never on together with, on either side."""
        if isinstance(given, str) or not isinstance(given, list | tuple):
            raise ServiceError("interlocks is a list of channels, each with its wait")
        wanted: dict[tuple[str, str], float] = {}
        for one in given:
            if not isinstance(one, Mapping) or "channel" not in one or set(one) - {"channel", "wait"}:
                raise ServiceError('Each of interlocks is {"channel": a channel\'s ID, "wait": seconds}')
            other = session.get(Channel, str(one["channel"]))
            if other is None or other.device.kind != DeviceKind.OUTPUT:
                raise ServiceError("A channel can only be kept from being on together with channels of Outputs")
            if other.id == channel.id:
                raise ServiceError("A channel can't be kept from being on together with itself")
            for by, of in ((channel, other), (other, channel)):
                if of.id in self._goes_on_with(session, by.id):
                    raise ServiceError(NOT_TOGETHER.format(by=by.device.name, of=_channel_label(of)))
            if (name := self._both_on_by(session, (channel.id, other.id))) is not None:
                both = _channel_label(channel), _channel_label(other)
                raise ServiceError(BOTH_ON.format(by=name, one=both[0], other=both[1]))
            wait = _seconds(one.get("wait") or 0.0, "The wait after the other went off")
            wanted[(min(channel.id, other.id), max(channel.id, other.id))] = wait
        for row in session.scalars(_interlocks_of([channel.id])).all():
            pair = (row.channel_id, row.other_id)
            if pair in wanted:
                row.wait = wanted.pop(pair)
            else:
                session.delete(row)
        session.add_all(Interlock(channel_id=low, other_id=high, wait=wait) for (low, high), wait in wanted.items())

    def interlocks(self) -> list[InterlockInfo]:
        """Every two channels that are never on together, whether or not their Outputs are active."""
        with self._database.read() as session:
            found = []
            for row in session.scalars(select(Interlock).order_by(Interlock.channel_id, Interlock.other_id)):
                one, other = session.get_one(Channel, row.channel_id), session.get_one(Channel, row.other_id)
                found.append(
                    InterlockInfo(
                        (one.id, other.id),
                        (one.device_id, other.device_id),
                        (one.device.name, other.device.name),
                        (_channel_label(one), _channel_label(other)),
                        row.wait,
                    )
                )
            return found

    def update_measurements(self, device_id: str, changes: Mapping[str, Mapping[str, Any]]) -> DeviceInfo:
        """Change several measurements of a device, all of them or none: by measurement ID, the ``name``,
        ``enabled``, ``display_unit`` and ``rescale`` to set. For the last, see ``mycodo.services.rescale``."""
        with self._database.write() as session:
            device = self._device(session, device_id)
            own = {measurement.id: measurement for measurement in device.measurements}
            for measurement_id, given in changes.items():
                if measurement_id not in own:
                    raise NotFound("There's no such measurement")
                self._change_measurement(session, own[measurement_id], given)
            session.flush()
            return self._info(device, secrets=False)

    def _go_by(self, session: Session, measurement: Measurement) -> list[Measurement]:
        """The measurements of other devices that are of this one (``values_of``), such as the setpoints for it."""
        found = []
        rows = select(Reference).where(Reference.to_measurement_id == measurement.id)
        for row in session.scalars(rows.where(Reference.from_device_id.is_not(None))):
            device = session.get_one(Device, row.from_device_id)
            module = self._registry.find(device.kind, device.module)
            declared = module.declaration.get("measurements", ()) if module is not None else ()
            channels = {one["channel"] for one in declared if one.get("values_of") == row.option}
            found += [one for one in device.measurements if one.channel and one.channel.number in channels]
        return found

    def _change_measurement(self, session: Session, measurement: Measurement, given: Mapping[str, Any]) -> None:
        unknown = set(given) - {"name", "enabled", "display_unit", "rescale"}
        if unknown:
            raise ServiceError(f"A measurement has no {', '.join(sorted(unknown))} to set")
        if "name" in given:
            name = given["name"]
            if not isinstance(name, str) or len(name.strip()) > MEASUREMENT_NAME_MAX:
                raise ServiceError(f"A measurement's name has at most {MEASUREMENT_NAME_MAX} characters")
            measurement.name = name.strip()
        if "rescale" in given:
            self._rescale(session, measurement, given["rescale"])
        if "display_unit" in given:
            unit = given["display_unit"]
            stored_in = self._storage_unit(measurement.kind, measurement.source_unit)
            if unit is not None and unit not in self.display_units(measurement.kind, stored_in):
                raise ServiceError(f"Values stored in {stored_in} can't be shown in {unit}")
            for other in self._go_by(session, measurement):
                # One that was given another unit of its own keeps it
                if other.kind == measurement.kind and other.display_unit == measurement.display_unit:
                    other.display_unit = unit
            measurement.display_unit = unit
        if "enabled" in given:
            enabled = given["enabled"]
            if not isinstance(enabled, bool):
                raise ServiceError("A measurement is recorded or not: enabled is true or false")
            if enabled != measurement.enabled:
                measurement.enabled = enabled
                # The daemon runs a device with the measurements it records, and notices a device by
                # when it was changed. A name or the unit it's shown in is nothing the daemon uses.
                measurement.device.updated_at = utcnow()

    def _rescale(self, session: Session, measurement: Measurement, given: Mapping[str, Any]) -> None:
        """Have each value changed before it's recorded, or not any more."""
        device = measurement.device
        if not self._can_be_rescaled(self._registry.find(device.kind, device.module), measurement):
            raise ServiceError("This measurement can't be rescaled")
        if not isinstance(given, Mapping):
            raise ServiceError("rescale is an object with a method")
        kind, unit = reported = _reported(measurement)
        changed = rescale.from_options(given, self._registry.units)
        if changed is not None:
            kind, unit = str(given["kind"]), str(given["unit"])
            changed["of"] = {"kind": reported[0], "unit": reported[1]}
        if changed == measurement.transform and (kind, unit) == (measurement.kind, measurement.source_unit):
            return
        was = (measurement.kind, self._storage_unit(measurement.kind, measurement.source_unit))
        if (kind, self._storage_unit(kind, unit)) != was:
            uses = [use for use in self._uses(session, device, [measurement.id]) if use.owner_kind != "widget"]
            if uses:
                # A setpoint of 7 V isn't one of pH 7
                names = " and ".join(dict.fromkeys(use.owner_name for use in uses))
                raise ServiceError(
                    f"It's used by {names}, and what's set there is for values in {was[1]}. Choose another measurement "
                    "there first, rescale this one, and choose it again"
                )
            for row, _ in self._set_in_its_unit(session, measurement):
                self._empty_its_values(row)
            measurement.display_unit = None
        measurement.kind, measurement.source_unit, measurement.transform = kind, unit, changed
        # The daemon runs the device with it
        device.updated_at = utcnow()

    def dashboards_with_its_values(self, measurement_id: str) -> list[str]:
        """The widgets in which a value of a measurement is set, such as where its axis begins: these are emptied when
        it's rescaled to another unit, for 1.65 V isn't pH 1.65."""
        with self._database.read() as session:
            measurement = session.get(Measurement, measurement_id)
            if measurement is None:
                return []
            return list(dict.fromkeys(name for _, name in self._set_in_its_unit(session, measurement)))

    def _set_in_its_unit(self, session: Session, measurement: Measurement) -> list[tuple[Reference, str]]:
        """Where a widget has the measurement chosen with a value of it beside, and the widget's name."""
        names = {
            (use.owner_id, use.option): use.owner_name
            for use in self._uses(session, measurement.device, [measurement.id])
            if use.owner_kind == "widget"
        }
        rows = session.scalars(
            select(Reference).where(
                Reference.to_measurement_id == measurement.id, Reference.from_widget_id.is_not(None)
            )
        )
        return [(row, names.get((str(row.from_widget_id), row.option), "")) for row in rows if _values_beside(row)]

    @staticmethod
    def _empty_its_values(row: Reference) -> None:
        widget = row.from_widget
        assert widget is not None
        options = copy.deepcopy(widget.options)
        for path in _values_beside(row):
            option_tools.set_path(options, path, None)
        widget.options = options

    def _can_be_rescaled(self, module: LoadedModule | None, measurement: Measurement) -> bool:
        """What a sensor reports, or a Function works out. Not what a channel is set to, or a setpoint in another
        measurement's unit, nor what's stored only when it changes: a door is open or closed."""
        if module is None or module.kind not in (DeviceKind.INPUT, DeviceKind.FUNCTION) or not measurement.channel:
            return False
        number = measurement.channel.number
        declared = [one for one in module.declaration.get("measurements", []) if one["channel"] == number]
        return not any(one.get("values_of") or one.get("on_change") for one in declared)

    def display_units(self, kind: str, stored_in: str) -> list[str]:
        """The units a measurement of a kind can be shown in: the ones its stored values convert to."""
        units = self._registry.units
        try:
            listed = units.kind(kind).units
        except UnitError:
            listed = ()
        found = [unit for unit in listed if unit == stored_in or units.convertible(stored_in, unit)]
        return found if stored_in in found else [stored_in, *found]

    # One arrangement for every kind of device: groups, and each kind's order within a group

    def groups(self) -> list[GroupInfo]:
        """The groups, in their order. Each can hold devices of every kind."""
        with self._database.read() as session:
            return [_group_info(group) for group in self._groups(session)]

    def group(self, group_id: str) -> GroupInfo:
        with self._database.read() as session:
            return _group_info(self._group(session, group_id))

    def arrangement(self, kinds: Iterable[str] = GROUPED_KINDS, secrets: bool = False) -> list[Arranged]:
        """Everything as it's listed: what's in no group first, then each group in its place, each with its
        devices of every kind asked for, in their order.

        The one way the arrangement is read. A list of one kind is this with the other kinds left out, so
        no two lists can disagree, and none keeps an order of its own.
        """
        wanted = set(kinds)
        shown = [str(kind) for kind in GROUPED_KINDS if kind in wanted]
        with self._database.read() as session:
            groups = self._groups(session)
            listed = select(Device).where(Device.kind.in_(shown), Device.parent_id.is_(None))
            listed = listed.options(*_WITH_ITS_PARTS)
            placed: dict[tuple[str | None, str], list[DeviceInfo]] = {}
            for device in session.scalars(listed.order_by(Device.position, Device.created_at, Device.id)):
                placed.setdefault((device.group_id, device.kind), []).append(self._info(device, secrets))
            parts: list[DeviceGroup | None] = [None, *groups]
            return [
                Arranged(
                    None if group is None else _group_info(group),
                    {kind: placed.get((None if group is None else group.id, kind), []) for kind in shown},
                )
                for group in parts
            ]

    def add_group(self, name: str, after: str | None | _Unset = UNSET, devices: Sequence[str] = ()) -> GroupInfo:
        """A new group: the last, or after another one (None: the first; one that isn't there: the last).

        :param devices: put into it in this order, where they're in no group now. With what ``delete_group``
            answered, a deleted group is made again with those of its devices that weren't put elsewhere since.
        """
        with self._database.write() as session:
            groups = self._groups(session)
            group = DeviceGroup(name=_group_name(name), position=len(groups))
            session.add(group)
            session.flush()
            for position, one in enumerate(_put(groups, group, after)):
                one.position = position
            session.flush()
            wanted = list(dict.fromkeys(devices))
            for kind in GROUPED_KINDS:
                loose = {one.id: one for one in self._listed(session, kind, None)}
                its = [loose[device_id] for device_id in wanted if device_id in loose]
                if its:
                    self._place(session, [one for one in loose.values() if one not in its], None)
                    self._place(session, its, group.id)
            return _group_info(group)

    def rename_group(self, group_id: str, name: str, only_from: str | None = None) -> GroupChanged:
        """Give a group another name. The answer has the name it had.

        :param only_from: only when it's called this now. For undoing a rename: when someone else gave it another
            name in between, theirs stays, and this says so.
        """
        with self._database.write() as session:
            group = self._group(session, group_id)
            if only_from is not None and group.name != only_from:
                raise NotAllowed(f"The group was renamed meanwhile: it's called {group.name} now")
            was = GroupChanged(_group_info(group), group.name, _before(self._groups(session), group))
            group.name = _group_name(name)
            session.flush()
            return replace(was, group=_group_info(group))

    def move_group(self, group_id: str, after: str | None | _Unset = UNSET) -> GroupChanged:
        """Put a group after another one (None: first), or last when it isn't said after which. After one
        that isn't there any more, it's the last too: the answer has where it is, and where it was."""
        with self._database.write() as session:
            group = self._group(session, group_id)
            groups = self._groups(session)
            was = _before(groups, group)
            for position, one in enumerate(_put(groups, group, after)):
                one.position = position
            session.flush()
            return GroupChanged(_group_info(group), group.name, was)

    def delete_group(self, group_id: str) -> GroupDeleted:
        """Delete a group. Its devices stay, in no group, after the ones that are in none already. None is
        ever deleted with it."""
        with self._database.write() as session:
            group = self._group(session, group_id)
            had: list[str] = []
            for kind in GROUPED_KINDS:
                its = self._listed(session, kind, group.id)
                had += [one.id for one in its]
                self._place(session, self._listed(session, kind, None) + its, None)
            gone = GroupDeleted(group.name, _before(self._groups(session), group), tuple(had))
            session.delete(group)
            session.flush()
            for position, one in enumerate(self._groups(session)):
                one.position = position
            return gone

    def move(self, device_id: str, group_id: str | None | _Unset = UNSET, after: str | None | _Unset = UNSET) -> Moved:
        """Put a device after another of its kind in a group (``group_id`` None: in no group; not said: the
        group it's in), first there (``after`` None), or last when it isn't said after which. After one that
        isn't there any more, or that was put in another group since, it's the last too. The answer has where
        it is, and where it was.

        Said as "after this one, in this group" and not as a place counted from the top, so two people who
        arrange at once don't undo each other's moves. Where a device is listed is nothing the daemon uses:
        the device doesn't count as changed, and nothing is started again.
        """
        with self._database.write() as session:
            device = self._device(session, device_id)
            if device.kind not in GROUPED_KINDS:
                raise NotAllowed("An Action is ordered under the device it belongs to")
            kind, from_group = device.kind, device.group_id
            if isinstance(group_id, _Unset):
                group_id = from_group
            elif group_id is not None:
                self._group(session, group_id)
            there = self._listed(session, kind, from_group)
            before = Place(from_group, _before(there, device))
            if group_id != from_group:
                self._place(session, [one for one in there if one.id != device.id], from_group)
                there = self._listed(session, kind, group_id)
            placed = _put(there, device, after)
            self._place(session, placed, group_id)
            session.expire(device)
            return Moved(self._info(device, secrets=False), before, Place(group_id, _before(placed, device)))

    @staticmethod
    def _groups(session: Session) -> list[DeviceGroup]:
        return list(session.scalars(select(DeviceGroup).order_by(DeviceGroup.position, DeviceGroup.created_at)))

    @staticmethod
    def _group(session: Session, group_id: str) -> DeviceGroup:
        group = session.get(DeviceGroup, group_id)
        if group is None:
            raise NotFound("There's no such group")
        return group

    @staticmethod
    def _listed(session: Session, kind: str, group_id: str | None) -> list[Device]:
        """The devices of a kind that are listed under a group (None: under none), in their order."""
        under = Device.group_id == group_id if group_id is not None else Device.group_id.is_(None)
        listed = select(Device).where(Device.kind == kind, Device.parent_id.is_(None), under)
        return list(session.scalars(listed.order_by(Device.position, Device.created_at, Device.id)))

    @staticmethod
    def _place(session: Session, devices: list[Device], group_id: str | None) -> None:
        """Write the order of a group's devices of one kind. ``updated_at`` is kept: the daemon takes a
        device up again when that changes, and where a device is listed is nothing it uses."""
        for position, device in enumerate(devices):
            session.execute(
                update(Device)
                .where(Device.id == device.id)
                .values(position=position, group_id=group_id, updated_at=Device.updated_at)
            )

    def move_action(
        self, action_id: str, after: str | None | _Unset = UNSET, action_list: str | _Unset = UNSET
    ) -> Moved:
        """Put an Action after another of its list (``after`` None: first; not said, or after one that isn't
        there: last), in the list that's named where its parent has several (not said: the one it's in).
        The answer has where it is, and where it was.

        The Action doesn't count as changed: the daemon takes the order up, and starts nothing again.
        """
        with self._database.write() as session:
            action = self._device(session, action_id)
            if action.parent_id is None:
                raise NotAllowed("Only an Action is ordered under the device it belongs to")
            parent = self._device(session, action.parent_id)
            to_list = action.action_list if isinstance(action_list, _Unset) else action_list
            if to_list != action.action_list:
                if not isinstance(to_list, str):
                    raise NotAllowed("A list of Actions is named by its ID")
                self._check_list(session, parent, to_list, but=action.id)
            its = select(Device).where(Device.parent_id == parent.id)
            every = list(session.scalars(its.order_by(Device.position, Device.created_at, Device.id)))
            was_in = [one for one in every if one.action_list == action.action_list]
            before = Place(None, _before(was_in, action), action.action_list)
            # With itself where it stays in its list: put after itself, it stays where it is
            placed = _put([one for one in every if one.action_list == to_list], action, after)
            others = [one for one in every if one.action_list != to_list and one.id != action.id]
            # One order for all of a parent's Actions: each list's is what's in it, in this order
            for position, one in enumerate([*others, *placed]):
                session.execute(
                    update(Device).where(Device.id == one.id).values(position=position, updated_at=Device.updated_at)
                )
            session.execute(
                update(Device).where(Device.id == action.id).values(action_list=to_list, updated_at=Device.updated_at)
            )
            session.expire(action)
            return Moved(self._info(action, secrets=False), before, Place(None, _before(placed, action), to_list))

    def uses_lines(self, device_id: str) -> list[Uses]:
        """What a device and its Actions have chosen in their options: a line for each, with the other
        Functions that use the same channel. The reverse of ``used_by_lines``."""
        with self._database.read() as session:
            device = self._device(session, device_id)
            family = [device, *sorted(device.actions, key=lambda one: (one.position, one.created_at))]
            found = []
            for owner in family:
                module = self._registry.find(owner.kind, owner.module)
                if module is None:
                    continue
                for used in option_tools.references(module.options, owner.options):
                    line = self._uses_line(session, device, owner, module, used)
                    if line is not None:
                        found.append(line)
            return found

    def _uses_line(
        self, session: Session, device: Device, owner: Device, module: LoadedModule, used: option_tools.Reference
    ) -> Uses | None:
        target = ""
        shared: tuple[tuple[str, str], ...] = ()
        if used.target == "device":
            of = session.get(Device, used.id)
        elif used.target == "channel":
            channel = session.get(Channel, used.id)
            of = channel.device if channel is not None else None
            if channel is not None and of is not None:
                target = (channel.name or f"Channel {channel.number}") if len(of.channels) > 1 else ""
                if option_tools.part_of(module.options, owner.options, used.option) != option_tools.READS:
                    both = (option_tools.ASKS, option_tools.KEEPS_OFF)
                    shared = tuple(self._others_using(session, [channel.id], device.id, both).get(channel.id, ()))
        elif used.target == "measurement":
            measurement = session.get(Measurement, used.id)
            of = measurement.device if measurement is not None else None
            if measurement is not None and of is not None and len(of.measurements) > 1:
                target = _measurement_name(self._registry.units, measurement)
        else:
            # A method has no page of a device
            return None
        if of is None:
            return None
        declared = option_tools.option_at(module.options, used.option)
        what_for = str(declared["label"]) if declared is not None else used.option
        mine = owner.id == device.id
        return Uses(
            of.id, of.kind, of.name, target, what_for, None if mine else owner.id, "" if mine else owner.name, shared
        )

    def others_using(
        self, channel_ids: Iterable[str], but: str | None = None, part: str = option_tools.ASKS
    ) -> dict[str, list[tuple[str, str]]]:
        """For each of some channels: the Functions that have it chosen, themselves or in one of their
        Actions, as ID and name. They share it, as its Output's page says. Not one that only looks at it.

        :param but: a device that isn't listed, nor are its Actions: the one that asks
        :param part: those that ask for it, or with KEEPS_OFF those that can keep it off
        """
        with self._database.read() as session:
            return self._others_using(session, list(channel_ids), but, (part,))

    def _others_using(
        self, session: Session, channel_ids: list[str], but: str | None, parts: Sequence[str]
    ) -> dict[str, list[tuple[str, str]]]:
        found: dict[str, list[tuple[str, str]]] = {}
        if not channel_ids:
            return found
        rows = session.scalars(
            select(Reference)
            .where(Reference.to_channel_id.in_(channel_ids), Reference.from_device_id.is_not(None))
            .order_by(Reference.id)
        )
        for row in rows:
            owner = row.from_device
            function = owner.parent if owner is not None and owner.parent is not None else owner
            if owner is None or function is None or function.kind != DeviceKind.FUNCTION or function.id == but:
                continue
            if self._part_of(owner, row.option) not in parts:
                continue
            names = found.setdefault(str(row.to_channel_id), [])
            if (function.id, function.name) not in names:
                names.append((function.id, function.name))
        return found

    def _part_of(self, owner: Device, option: str) -> str:
        """What a device does with a channel or a device it has chosen. One whose module isn't there may ask for it."""
        module = self._registry.find(owner.kind, owner.module)
        return option_tools.part_of(module.options, owner.options, option) if module is not None else option_tools.ASKS

    def used_by(self, device_id: str) -> list[Use]:
        """Every option of another device, a widget or a method that uses this device, its channels or
        measurements, and every channel of another Output that's never on together with one of its."""
        with self._database.read() as session:
            device = self._device(session, device_id)
            return self._uses(session, device) + self._interlocked(session, device)

    def not_kept_off_without(self, device_id: str) -> list[tuple[str, list[str]]]:
        """The active Functions that lose a device when it's deleted, each with the channels of other Outputs it
        then can't keep off any more: their names, for a person to read."""
        with self._database.read() as session:
            device = self._device(session, device_id)
            owners = {one.owner_id for one in self._uses(session, device) if one.owner_kind == "device"}
            found = []
            for owner in (self._device(session, one) for one in owners):
                kept = self._keeps_off(self._registry.find(owner.kind, owner.module), owner) if owner.enabled else ()
                channels = [session.get(Channel, one) for one in kept]
                names = [_channel_label(one) for one in channels if one is not None and one.device_id != device.id]
                if names:
                    found.append((owner.name, names))
            return sorted(found)

    def used_by_lines(self, device_id: str) -> list[UsedBy]:
        """What uses a device, a line for each user, option and channel or measurement, deactivated ones too.

        Only what names the device in an option of its own: Python code that reaches a device without
        having it chosen, and programs that use the API, aren't in it.
        """
        with self._database.read() as session:
            device = self._device(session, device_id)
            channels = {channel.id: channel for channel in device.channels}
            measurements = {measurement.id: measurement for measurement in device.measurements}
            lines: dict[tuple[str, str, str, str], UsedBy] = {}
            for use in self._uses(session, device):
                kind, page_kind, page_id, name, enabled = use.owner_kind, None, None, use.owner_name, None
                what_for = use.option.split(".")[0]
                if use.owner_kind == "device":
                    owner = self._device(session, use.owner_id)
                    kind, enabled = owner.kind, owner.enabled
                    module = self._registry.find(owner.kind, owner.module)
                    declared = module.options if module is not None else []
                    what_for = next((str(one["label"]) for one in declared if one["id"] == what_for), what_for)
                    shown_on = owner.parent if owner.parent is not None else owner
                    page_kind, page_id = shown_on.kind, shown_on.id
                    if owner.parent is not None:
                        name, enabled = f"{owner.name} ({owner.parent.name})", owner.enabled and owner.parent.enabled
                    asks = self._part_of(owner, use.option) == option_tools.ASKS
                    function = shown_on if shown_on.kind == DeviceKind.FUNCTION and asks else None
                else:
                    function = None
                target = ""
                if use.target == "channel" and len(channels) > 1 and use.target_id in channels:
                    channel = channels[use.target_id]
                    target = channel.name or f"Channel {channel.number}"
                elif use.target == "measurement" and len(measurements) > 1 and use.target_id in measurements:
                    measurement = measurements[use.target_id]
                    target = _measurement_name(self._registry.units, measurement)
                channel_id = use.target_id if use.target == "channel" else None
                line = UsedBy(page_kind, page_id, name, kind, enabled, what_for, target, False, channel_id)
                line = replace(line, measurement=use.target == "measurement")
                if function is not None:
                    line = replace(line, function_id=function.id, function_name=function.name)
                lines.setdefault((use.owner_kind, use.owner_id, what_for, target), line)
            found = list(lines.values())
            for use in self._interlocked(session, device):
                other = self._device(session, use.owner_id)
                mine = channels[use.target_id]
                target = (mine.name or f"Channel {mine.number}") if len(channels) > 1 else ""
                found.append(
                    UsedBy(other.kind, other.id, use.owner_name, other.kind, other.enabled, use.option, target, True)
                )
            return found

    def delete(self, device_id: str, clear_uses: bool = False) -> None:
        """Delete a device with its channels, measurements, Actions and saved state.

        Raises InUse, listing what uses it, unless nothing does. With ``clear_uses`` those options
        are emptied first, and a device that loses a required option is deactivated. A channel
        that's never on together with one of its has nothing to keep it from going on then.
        """
        with self._database.write() as session:
            device = self._device(session, device_id)
            uses, interlocked = self._uses(session, device), self._interlocked(session, device)
            if (uses or interlocked) and not clear_uses:
                raise InUse(device.name, uses + interlocked)
            self._clear(session, uses)
            session.delete(device)

    def upgrade_options(self, device_ids: Iterable[str] | None = None) -> dict[str, str | None]:
        """Convert the options of devices saved by an older version of their module.

        Run when Mycodo starts, and for a user's module once its file was read. Returns each converted device's
        ID with None, or with what went wrong: such a device is deactivated and its options are left as they were.
        One whose module couldn't be asked is left as it is, and tried again the next time.

        :param device_ids: only these. None: all whose module is Mycodo's own
        """
        only = set(device_ids) if device_ids is not None else None
        with self._database.read() as session:
            query = select(Device.id, Device.kind, Device.module, Device.module_options_version)
            found = [(row[0], row[1], row[2], row[3]) for row in session.execute(query)]
        results: dict[str, str | None] = {}
        for device_id, kind, module_id, saved_by in found:
            module = self._registry.find(kind, module_id)
            if module is None or saved_by == module.options_version:
                continue
            if (device_id not in only) if only is not None else (module.cls is None):
                continue
            if saved_by > module.options_version:
                results[device_id] = (
                    f"Its options were saved by version {saved_by} of the module, which is newer than "
                    f"the installed version {module.options_version}"
                )
                continue
            try:
                self._upgrade(device_id, module)
                results[device_id] = None
            except (CantCheck, NotFound) as error:
                results[device_id] = str(error)
            except Exception as error:
                results[device_id] = (
                    str(error) if isinstance(error, ModuleError) else f"{type(error).__name__}: {error}"
                )
                with self._database.write() as session:
                    device = session.get(Device, device_id)
                    if device is not None and device.module_options_version == saved_by:
                        device.enabled = False
        return results

    def _upgrade(self, device_id: str, module: LoadedModule) -> None:
        """One device's options. On its own, so one that can't be saved doesn't undo the others."""
        for _ in range(CHECKS_MOST):
            with self._database.read() as session:
                device = self._device(session, device_id)
                saved_by, before = device.module_options_version, copy.deepcopy(device.options)
            # Mycodo's own, which a module's upgrade_options() neither gets nor loses
            added = {one: before.pop(one) for one in pre_output.added_to(module.declaration) if one in before}
            if saved_by >= module.options_version:
                # Saved by a user meanwhile, as they are now
                return
            if module.cls is not None:
                upgraded = module.cls.upgrade_options(saved_by, copy.deepcopy(before))
            elif "upgrade_options" not in module.methods:
                upgraded = before
            elif self._checks is None:
                raise CantCheck(f"{module.name} converts its options itself, which can't be done here")
            else:
                upgraded = self._checks.upgrade(module, saved_by, copy.deepcopy(before))
            if isinstance(upgraded, Mapping):
                upgraded = {**upgraded, **added}
            before |= added
            if self._with_checks(functools.partial(self._save_upgraded, device_id, module, before, upgraded)):
                return
        raise CantCheck("Someone else is saving this device's options too")

    def _save_upgraded(
        self, device_id: str, module: LoadedModule, before: dict[str, Any], upgraded: Any, checked: Collection[str]
    ) -> bool:
        """Returns False when its options aren't any more what was converted."""
        with self._database.write() as session:
            device = self._device(session, device_id)
            if device.options != before:
                return False
            self._set_options(session, device, module, upgraded, edit_code=True, checked=checked, keep_secrets=False)
            device.module_options_version = module.options_version
            session.flush()
        return True

    def _with_checks(self, write: Callable[[Collection[str]], T]) -> T:
        """Do a write in which a module that isn't Mycodo's own may have to check options. It does so between two
        tries: what's checked is compared in the write, so nothing is saved that it hasn't seen."""
        if self._database.is_together:
            # The database would be locked while a module looks at them: together() has that done, and begins anew
            return write(())
        # What goes by a run is saved with it, and each of those can be of such a module: how often was each looked at?
        checked, looked = set[str](), Counter[str]()
        for _ in range(CHECKS_TOGETHER_MOST + 1):
            try:
                return write(checked)
            except _ToCheck as wanted:
                if self._checks is None:
                    raise CantCheck(
                        f"{wanted.module.name} checks its options itself, which can't be done here"
                    ) from None
                module, options, key = wanted.module, wanted.options, wanted.key
                looked[wanted.device_id] += 1
            if max(looked.values()) > CHECKS_MOST + 1:
                break
            self._checks.validate(module, options)
            checked.add(key)
        raise ServiceError("Someone else is saving this device's options too: try again")

    def as_added(self, kind: str, module_id: str, options: Mapping[str, Any]) -> DeviceInfo:
        """A device as it would be once it's added, with its passwords and keys. It isn't there afterwards."""
        made: list[DeviceInfo] = []

        def do() -> None:
            made.append(self.get(self.add(kind, module_id, options=options, edit_code=True).id, secrets=True))
            raise _OnlyLooked

        with contextlib.suppress(_OnlyLooked):
            self.together(do)
        return made[-1]

    def together(self, do: Callable[[], T]) -> T:
        """Do several changes as one, by whichever services: all of them are saved, or none if it raises.

        :param do: does them. It's done again from the beginning when a user's module has to look at options first,
            and the first time is taken back then: so it may do nothing but read and write the database
        """
        seed, seen = uuid.uuid4(), dict[str, Exception | None]()
        for _ in range(CHECKS_TOGETHER_MOST + 1):
            before = _seen.set(seen)
            try:
                # With the same IDs: what a module has looked at can have one of a device that's added too
                with ids_from(seed), self._database.together():
                    return do()
            except _ToCheck as wanted:
                module, options, key = wanted.module, wanted.options, wanted.key
            finally:
                _seen.reset(before)
            if self._checks is None:
                raise CantCheck(f"{module.name} checks its options itself, which can't be done here")
            try:
                self._checks.validate(module, options)
                seen[key] = None
            except (InvalidOptions, CantCheck) as error:
                # Raised where the options are set, by whichever of the changes sets them
                seen[key] = error
        raise ServiceError(f"{CHECKS_TOGETHER_MOST} devices of users' modules can be added together at most")

    def _module(self, kind: str, module_id: str) -> LoadedModule:
        try:
            return self._registry.get(kind, module_id)
        except UnknownModule as error:
            raise NotFound(str(error)) from None

    @staticmethod
    def _device(session: Session, device_id: str) -> Device:
        device = session.get(Device, device_id)
        if device is None:
            raise NotFound("There is no such device (it may have been deleted)")
        return device

    def _set_options(
        self,
        session: Session,
        device: Device,
        module: LoadedModule,
        values: Mapping[str, Any],
        edit_code: bool,
        checked: Collection[str],
        keep_secrets: bool = True,
        by_itself: bool = False,
    ) -> None:
        """Check options against the module and what they refer to, save them, and rewrite the index of their uses.

        :param checked: what the module has looked at already, in a process of its own (see ``_ToCheck``)
        :param by_itself: the device's own module changes them, which sees to where a program it picks goes on
        """
        before = device.options or {}
        if not isinstance(values, Mapping):
            raise InvalidOptions({"options": "The options are given by name"})
        values = copy.deepcopy(dict(values))
        if keep_secrets:
            # A password or key that wasn't sent back keeps its saved value. They are only at the
            # top level: the declaration check refuses one inside a group_list.
            for declared in module.options:
                if declared["type"] == "secret" and values.get(declared["id"]) is None:
                    values[declared["id"]] = before.get(declared["id"])
        option_tools.fill_programs(module.options, values, functools.partial(_programs_of, session))
        validated = module.validate(values)
        if module.cls is not None:
            try:
                module.cls.validate(validated)
            except ModuleError as error:
                raise InvalidOptions({"options": str(error)}) from None
            except Exception as error:
                # A mistake in the module's own check: the module's problem, said as one
                raise check_failed(f"{type(error).__name__}: {error}") from None
        stored = option_tools.to_stored(validated)
        if module.id == RUN_MODULE:
            had, has = (_method_of(session, waiting.its_program(module, one)) for one in (before, stored))
            if isinstance(had, methods.Program) and isinstance(has, methods.Program) and had.id != has.id:
                for path, value in waiting.measured_alike(module, before, stored, had, has).items():
                    option_tools.set_path(stored, path, value)
        # What a check in another process was of: the module's file and these values
        key = json.dumps([module.digest, stored], sort_keys=True)
        give_item_ids(module.options, before, stored, module.declaration.get("measurements_from"))
        self._name_buses(module.options, stored, [before])
        if not edit_code:
            defaults = option_tools.to_stored(module.validate({}))
            for declared in module.options:
                if declared["type"] != "code":
                    continue
                unchanged = before.get(declared["id"], defaults[declared["id"]])
                if stored[declared["id"]] != unchanged:
                    raise NotAllowed("Changing Python code needs the permission to edit code")
        found = option_tools.references(module.options, stored)
        errors = {}
        for reference in found:
            declared = option_tools.option_at(module.options, reference.option) or {}
            problem = check_target(session, self._registry, reference.target, reference.id, declared)
            if problem:
                errors[reference.option] = problem
        for path, declared, chosen, measurement_id, which in option_tools.measured_alike(module.options, stored):
            if path not in errors and (
                problem := self._misfit(session, declared["type"], chosen, measurement_id, which)
            ):
                errors[path] = problem
        for path, chosen, unit, which in option_tools.given_in(module.options, stored):
            if path not in errors and (problem := self._not_in(session, chosen, unit, which)):
                errors[path] = problem
        if not errors:
            method_of = functools.partial(_method_of, session)
            errors |= waiting.problems(session, self._registry, device, module, stored, method_of)
        if switches_others(module):
            errors |= self._circles(session, device, found) or self._kept_apart(session, device, stored)
        if errors:
            raise InvalidOptions(errors)
        seen = _seen.get() or {}
        if (refused := seen.get(key)) is not None:
            raise refused
        if module.cls is None and "validate" in module.methods and key not in checked and key not in seen:
            # Only now: a user's code isn't run for what can't be saved anyway
            raise _ToCheck(device.id, module, validated, key)
        if not by_itself:
            self._goes_on(session, device, module, before, stored)
        self._measures_a_method(session, device, module, stored)
        device.options = stored
        self._listed_measurements(session, device, module, before, stored)
        for reference in found:
            if reference.target == "measurement" and session.get(Measurement, reference.id) is None:
                # One of its own that was just taken off its list
                raise InvalidOptions({reference.option: "This measurement doesn't exist any more"})
        index_uses(device, found)

    def _take_along(
        self, session: Session, run: Device, module: LoadedModule, was: Mapping[str, Any], checked: Collection[str]
    ) -> None:
        """A run was saved: what goes by its own program gets the one that it has now. Refused when that has no use
        for it, with why, and when one that something goes by isn't in step with the run any more.

        :param was: the run's options before
        """
        if run.module != RUN_MODULE:
            return
        had, has = waiting.its_program(module, was), waiting.its_program(module, run.options or {})
        before, after = (_method_of(session, one) if one else None for one in (had, has))
        there = programs_of(run.options or {})
        pointing = select(Reference.from_device_id).where(Reference.to_device_id == run.id)
        for reader in session.scalars(select(Device).where(Device.id.in_(pointing)).order_by(Device.name)).all():
            reads = self._registry.find(reader.kind, reader.module)
            if reads is None:
                continue
            options = copy.deepcopy(reader.options or {})
            for path, its in option_tools.goes_by(reads.options, options, run.id).items():
                if its in there or (had and not its):
                    # Its own or one in step, also when those two were exchanged. Or none though the run had one: its
                    # program was deleted, and another isn't taken without a word
                    continue
                if its != had:
                    said = f"{reader.name} goes by one of the programs that were in step with this, and isn't any more"
                    raise InvalidOptions({IN_STEP: said})
                if isinstance(before, methods.Program) and isinstance(after, methods.Program):
                    for beside, value in waiting.same_values(reads, options, path, before, after).items():
                        option_tools.set_path(options, option_tools.by_its_place(options, beside), value)
                if not has and reader.enabled:
                    said = f"{reader.name} is active and goes by this run, so this needs a program"
                    raise InvalidOptions({PROGRAM: said})
                gets = {"method": has} if has else None
                option_tools.set_path(options, option_tools.by_its_place(options, path), gets)
            if options == (reader.options or {}):
                continue
            try:
                self._set_options(session, reader, reads, options, True, checked)
            except InvalidOptions as error:
                why = next(iter(error.errors.values()), str(error))
                said = f"{reader.name} goes by this run, and can't go by that program. {why}"
                raise InvalidOptions({PROGRAM: said}) from None

    def _goes_on(
        self,
        session: Session,
        device: Device,
        module: LoadedModule,
        before: Mapping[str, Any],
        stored: Mapping[str, Any],
    ) -> None:
        """Another program picked for a device that goes on with it at the place of the one before
        (``keeps_place``): refused when it can't, with why."""
        now = option_tools.methods_chosen(module.options, stored)
        for option, was in option_tools.methods_chosen(module.options, before).items():
            to = now.get(option)
            if to is None or to.method == was.method or not to.keeps_place:
                continue
            state = session.get(DeviceState, (device.id, METHOD_KEY + option))
            record = state.value.get("record") if state is not None and isinstance(state.value, dict) else None
            old, new = session.get(Method, was.method), session.get(Method, to.method)
            if not isinstance(record, Mapping) or old is None or new is None:
                # It hasn't started, and begins with this one
                continue
            begins = was.day_begins or (time() if state is not None and state.value.get("starts") else None)
            try:
                had, gets = _method(old), _method(new)
                if isinstance(had, methods.Program) and isinstance(gets, methods.Program):
                    at = datetime.now(system_zone())
                    methods.carried(had, methods.Record.from_plain(record), gets, at, begins)
            except methods.MethodError as error:
                raise InvalidOptions(
                    {option: f"{error}. To begin with that one from its start, deactivate this first"}
                ) from None
            except ServiceError:
                # One of the two can't be used as it's stored: the device says so itself
                continue

    def _measures_a_method(
        self,
        session: Session,
        device: Device,
        module: LoadedModule,
        stored: Mapping[str, Any],
        gained: Collection[Measurement] | None = None,
    ) -> None:
        """A measurement of what a method gives (``values_of``) is of the kind and in the unit of the method
        that's picked. Once the device was active with one, its values are recorded: another kind would mix
        with them. The same for one that's of a measurement: a setpoint is in the unit of what it's for, and is
        shown in the unit that one is.

        :param gained: only these, which the device has got just now and has recorded nothing of
        """
        chosen = option_tools.methods_chosen(module.options, stored)
        for declared in module.declaration.get("measurements", ()):
            of, units = declared.get("values_of", ""), self._registry.units
            picked, measured = chosen.get(of), stored.get(of)
            method = session.get(Method, picked.method) if picked is not None else None
            shown = None
            if isinstance(measured, Mapping) and "measurement" in measured:
                found = session.get(Measurement, measured["measurement"])
                if found is None:
                    continue
                kind, shown = found.kind, found.display_unit
                unit = units.storage_unit(kind, found.source_unit)
            elif method is not None:
                kind = str(method.options.get("kind") or "")
                unit = units.values_in(kind) if kind else declared["unit"]
                if method.options.get("on_off"):
                    kind, unit = STATE_MEASUREMENTS["on_off"]
                kind = kind or declared["kind"]
            else:
                continue
            for measurement in device.measurements if gained is None else gained:
                if measurement.channel is None or measurement.channel.number != declared["channel"]:
                    continue
                same = measurement.kind == kind
                if same and units.storage_unit(kind, measurement.source_unit) == units.storage_unit(kind, unit):
                    continue
                if gained is None and session.get(DeviceState, (device.id, RECORDED_KEY)) is not None:
                    if same:
                        # A kind can have units that don't convert into each other
                        why = f"in {measurement.source_unit}. Add another {module.name} for one in {unit}"
                    else:
                        was, now = (units.kind(one).name.lower() for one in (measurement.kind, kind))
                        why = f"of the kind {was}. Add another {module.name} for one of the kind {now}"
                    raise InvalidOptions({declared["values_of"]: f"{device.name} has recorded values {why}"})
                measurement.kind, measurement.source_unit, measurement.display_unit = kind, unit, shown

    def _listed_measurements(
        self,
        session: Session,
        device: Device,
        module: LoadedModule,
        before: Mapping[str, Any],
        stored: Mapping[str, Any],
    ) -> None:
        """A module whose measurements the user lists: a measurement for each item of the list, with the
        item's ID and kind, unit and name. One whose item is gone goes with it, and its channel (its
        values stay in the store); a new one gets a channel of its own, after the device's others. Those the
        module declares itself stay as they are.
        """
        listed = module.declaration.get("measurements_from")
        if not listed:
            return
        units = self._registry.units
        items = [item for item in stored.get(listed) or [] if isinstance(item, Mapping)]
        errors: dict[str, str] = {}
        for index, item in enumerate(items):
            kind, unit = item.get("kind"), item.get("unit")
            try:
                allowed = units.reported_in(str(kind))
            except UnitError:
                errors[f"{listed}.{index}.kind"] = "Choose a kind of measurement"
                continue
            if unit not in allowed:
                errors[f"{listed}.{index}.unit"] = (
                    f"{units.kind(str(kind)).name} is measured in {', '.join(allowed)}" if allowed else "Choose a unit"
                )
        if errors:
            raise InvalidOptions(errors)
        wanted = {str(item[option_tools.ITEM_ID]): (index, item) for index, item in enumerate(items)}
        always = {declared["channel"] for declared in module.declaration["measurements"]}
        # What was on the list until now
        earlier = {
            str(item.get(option_tools.ITEM_ID)) for item in before.get(listed) or [] if isinstance(item, Mapping)
        }
        gone = [
            measurement
            for measurement in device.measurements
            if measurement.id not in wanted
            and (measurement.id in earlier or measurement.channel is None or measurement.channel.number not in always)
        ]
        # Its own options are written anew after this, and its Actions stay as they are: they count here
        uses = self._uses(session, device, [measurement.id for measurement in gone]) if gone else []
        if uses:
            lost = {use.target_id for use in uses}
            names = [_measurement_name(units, measurement) for measurement in gone if measurement.id in lost]
            raise InUse(" and ".join(names), uses)
        for measurement in gone:
            channel = measurement.channel
            session.delete(measurement)
            if channel is not None and all(other in gone for other in channel.measurements):
                session.delete(channel)
        session.flush()
        session.refresh(device)
        existing = {measurement.id: measurement for measurement in device.measurements}
        defaults = option_tools.to_stored(option_tools.validate(module.channel_options_model, {}))
        # From LISTED_FROM on: an update of the module can bring it more of its own
        taken = {channel.number for channel in device.channels} | always | {LISTED_FROM - 1}
        for measurement_id, (index, item) in wanted.items():
            # After those the module declares itself
            index += len(always)
            kind, unit, name = str(item["kind"]), str(item["unit"]), str(item.get("name") or "")
            found = existing.get(measurement_id)
            if found is None:
                number = max(taken) + 1
                taken.add(number)
                channel = Channel(number=number, options=dict(defaults))
                device.channels.append(channel)
                channel.measurements.append(
                    Measurement(
                        id=measurement_id, device=device, kind=kind, source_unit=unit, name=name, position=index
                    )
                )
                continue
            if found.transform:
                # What it is once it's rescaled is set there
                found.transform = found.transform | {"of": {"kind": kind, "unit": unit}}
                found.name, found.position = name, index
                continue
            if found.kind != kind:
                # Another kind: the unit it was shown in may not be one of its units
                found.display_unit = None
            found.kind, found.source_unit = kind, unit
            found.name, found.position = name, index

    def _name_buses(self, declared: Any, stored: dict[str, Any], before: list[Mapping[str, Any]]) -> None:
        """Put what each I2C bus is beside its number, so the daemon finds the bus when its number changes.

        - **A bus that was chosen before and is still followed** (the same number as saved, and
          the bus that was meant is still on the system, under whatever number) keeps what it was.
          Saving a new name for the device doesn't change which bus it reads.
        - **Anything else** means the number as it is now: a new device, another number, or the
          bus that was meant being gone.

        :param before: what was saved, to compare with. For an item of a list: the items that were
            saved, the one from the same place first. An item is matched by what it says, so it
            keeps its bus when the items before it are removed or put in another order.
        """
        for option in declared:
            value = stored.get(option["id"])
            saved = [old.get(option["id"]) for old in before]
            if option["type"] == "i2c" and isinstance(value, dict):
                value["path"] = self._bus_path(value, [old for old in saved if isinstance(old, Mapping)])
            elif option["type"] == "group_list" and isinstance(value, list):
                lists = [old for old in saved if isinstance(old, list)]
                for place, item in enumerate(value):
                    if not isinstance(item, dict):
                        continue
                    same_place = [items[place] for items in lists if place < len(items)]
                    others = [old for items in lists for index, old in enumerate(items) if index != place]
                    items_before = [old for old in same_place + others if isinstance(old, Mapping)]
                    self._name_buses(option.get("options", []), item, items_before)

    def _bus_path(self, value: Mapping[str, Any], saved: list[Mapping[str, Any]]) -> str | None:
        now = bus_identity(value["bus"], self._sys)
        stated = value.get("path")
        if stated and stated == now:
            return str(stated)
        present = None
        for old in saved:
            known = old.get("path")
            if not known or old.get("bus") != value["bus"] or (stated and stated != known):
                continue
            if present is None:
                present = {bus_identity(other, self._sys) for other in i2c_buses(self._sys)}
            if known in present:
                # The bus that was meant is still here, under this number or another: it's kept
                return str(known)
            if stated:
                # Sent back just as it was saved, and that bus isn't on the system now (an adapter that's
                # unplugged): it's still the one that's meant. Whatever has its number now isn't taken for it.
                return str(stated)
        return now

    def _goes_on_with(
        self, session: Session, channel_id: str, given: tuple[str, Mapping[str, Any]] | None = None
    ) -> set[str]:
        """The channels that are switched on when this one is, also by way of others. An inverted one goes off.

        :param given: an Output's ID and its options that are about to be saved
        """
        return self._on_after(session, [(channel_id, False)], given) - {channel_id}

    def _on_after(
        self, session: Session, switched: list[tuple[str, bool]], given: tuple[str, Mapping[str, Any]] | None
    ) -> set[str]:
        """The channels that are on once these were switched, each with whether it goes off, also by way of others."""
        found, waiting, seen = set[str](), list(switched), set[tuple[str, bool]]()
        while waiting:
            one = waiting.pop()
            channel = session.get(Channel, one[0])
            if channel is None or one in seen:
                continue
            seen.add(one)
            if not one[1]:
                found.add(one[0])
            waiting += [(link.channel_id, link.invert != one[1]) for link in self._links_of(channel.device, given)]
        return found

    def _links_of(self, device: Device, given: tuple[str, Mapping[str, Any]] | None) -> list[Link]:
        """What an Output switches, when it's one that switches others."""
        if not switches_others(self._registry.find(device.kind, device.module)):
            return []
        return links(given[1] if given is not None and given[0] == device.id else device.options or {})

    def _both_on_by(
        self, session: Session, pair: tuple[str, str], given: tuple[str, Mapping[str, Any]] | None = None
    ) -> str | None:
        """The name of an Output that switches both of two channels on at once, as it goes on or off itself."""
        for device in session.scalars(select(Device).where(Device.kind == DeviceKind.OUTPUT)):
            switched = self._links_of(device, given)
            for off in (False, True):
                if set(pair) <= self._on_after(
                    session, [(one.channel_id, one.invert != off) for one in switched], given
                ):
                    return device.name
        return None

    def _kept_apart(self, session: Session, device: Device, stored: Mapping[str, Any]) -> dict[str, str]:
        """What's wrong with an Output that would switch on what it's never on together with, or have another do
        so that switches it."""
        given = (device.id, stored)
        for row in session.scalars(select(Interlock)):
            for by, of in ((row.channel_id, row.other_id), (row.other_id, row.channel_id)):
                if of in self._goes_on_with(session, by, given):
                    names = session.get_one(Channel, by).device.name, _channel_label(session.get_one(Channel, of))
                    return {"outputs": NOT_TOGETHER.format(by=names[0], of=names[1])}
            both = row.channel_id, row.other_id
            if (name := self._both_on_by(session, both, given)) is not None:
                one, other = (_channel_label(session.get_one(Channel, of)) for of in both)
                return {"outputs": BOTH_ON.format(by=name, one=one, other=other)}
        return {}

    def _circles(self, session: Session, device: Device, found: Iterable[option_tools.Reference]) -> dict[str, str]:
        """What's wrong with the channels an Output that switches others was given: its own, or one of another
        such Output that switches this one, also by way of more of them."""
        errors = {}
        for reference in found:
            waiting, seen = [reference.id], set[str]()
            while waiting:
                channel = session.get(Channel, waiting.pop())
                if channel is None or channel.device_id in seen:
                    continue
                seen.add(channel.device_id)
                if channel.device_id == device.id:
                    errors[reference.option] = (
                        "An output can't switch itself"
                        if len(seen) == 1
                        else f"{session.get_one(Channel, reference.id).device.name} switches this output too"
                    )
                    break
                if switches_others(self._registry.find(channel.device.kind, channel.device.module)):
                    waiting += [link.channel_id for link in links(channel.device.options or {})]
        return errors

    def _misfit(
        self, session: Session, chosen: str, chosen_id: str, measurement_id: str, which: str = ""
    ) -> str | None:
        """Why the values of a chosen method or measurement can't be ones of another measurement, or None.

        :param which: which value of a program, by its ID, where that's not its own
        """
        wanted, units = session.get(Measurement, measurement_id), self._registry.units
        if wanted is None:
            return None
        if chosen == "method":
            values = _values_of(session.get_one(Method, chosen_id), which)
            if values is None:
                # The option with that says so
                return None
            if values.get("on_off"):
                return "This method gives on and off, and a number is needed here"
            if values.get("difference"):
                return "This method gives differences, and a value of its own is needed here"
            kind = str(values.get("kind") or "")
            if not kind:
                # Plain numbers are taken as they are
                return None
            what = "method"
        else:
            other = session.get_one(Measurement, chosen_id)
            kind, what = other.kind, "measurement"
        try:
            given = units.values_in(kind) if chosen == "method" else self._storage_unit(kind, other.source_unit)
            if units.convertible(given, self._storage_unit(wanted.kind, wanted.source_unit)):
                return None
            names = units.kind(kind).name, units.kind(wanted.kind).name
        except UnitError:
            # A kind or a unit that was removed: it says so when it's read
            return None
        return f"This {what} is of the kind {names[0]}, which can't be converted to {names[1]}"

    def _not_in(self, session: Session, method_id: str, unit: str, which: str = "") -> str | None:
        """Why a method's values can't be in a unit, or None. On and off can, and so can plain numbers."""
        method, units = session.get(Method, method_id), self._registry.units
        values = _values_of(method, which) if method is not None else None
        if values is None:
            return None
        kind = str(values.get("kind") or "")
        if values.get("difference"):
            return "This method gives differences, and a value of its own is needed here"
        if values.get("on_off") or not kind:
            return None
        try:
            if units.convertible(units.values_in(kind), unit):
                return None
            return f"This method is of the kind {units.kind(kind).name}, and {units.unit(unit).name.lower()} is needed"
        except UnitError:
            return None

    @staticmethod
    def _interlocked(session: Session, device: Device) -> list[Use]:
        """The channels of other Outputs that are never on together with one of the device's."""
        own = {channel.id for channel in device.channels}
        found = []
        for row in session.scalars(_interlocks_of(own)):
            mine, theirs = (row.channel_id, row.other_id) if row.channel_id in own else (row.other_id, row.channel_id)
            if theirs not in own:
                other = session.get_one(Channel, theirs)
                label = _channel_label(other)
                found.append(Use("device", other.device_id, label, NEVER_WITH, "channel", mine))
        return found

    @staticmethod
    def _uses(session: Session, device: Device, measurement_ids: list[str] | None = None) -> list[Use]:
        """What uses the device or anything that's deleted with it, other than the device and its Actions
        themselves. Or, with ``measurement_ids``, what uses these measurements of it, its Actions too."""
        family = [device.id, *(action.id for action in device.actions)]
        if measurement_ids is None:
            targets = or_(
                Reference.to_device_id.in_(family),
                Reference.to_channel_id.in_(select(Channel.id).where(Channel.device_id.in_(family))),
                Reference.to_measurement_id.in_(select(Measurement.id).where(Measurement.device_id.in_(family))),
            )
        else:
            family, targets = [device.id], Reference.to_measurement_id.in_(measurement_ids)
        rows = session.scalars(
            select(Reference)
            .where(targets, or_(Reference.from_device_id.is_(None), Reference.from_device_id.not_in(family)))
            .order_by(Reference.id)
        )
        uses = []
        for row in rows:
            owner_kind, owner = _owner(row)
            target, target_id = next(
                (target, value)
                for target, value in (
                    ("device", row.to_device_id),
                    ("channel", row.to_channel_id),
                    ("measurement", row.to_measurement_id),
                )
                if value is not None
            )
            name = owner.name
            if isinstance(owner, Widget):
                # It can have no name of its own
                kind = WIDGETS.get(owner.module)
                name = f"{name or (kind.name if kind else owner.module)} (dashboard {owner.dashboard.name})"
            uses.append(Use(owner_kind, owner.id, name, row.option, target, target_id))
        return uses

    def _clear(self, session: Session, uses: list[Use]) -> None:
        """Empty the options that use something about to be deleted."""
        owners: dict[tuple[str, str], list[Use]] = {}
        for use in uses:
            owners.setdefault((use.owner_kind, use.owner_id), []).append(use)
        for (owner_kind, owner_id), owner_uses in owners.items():
            column = getattr(Reference, f"from_{owner_kind}_id")
            rows = {row.option: row for row in session.scalars(select(Reference).where(column == owner_id))}
            _, owner = _owner(next(iter(rows.values())))
            options = copy.deepcopy(owner.options)
            # Items of a list from the last one, so the ones before keep their place while these are taken out
            for use in sorted(owner_uses, key=_list_position, reverse=True):
                session.delete(rows.pop(use.option))
                item = _LIST_ITEM.fullmatch(use.option)
                container = option_tools.get_path(options, item.group(1)) if item else None
                if item is None or not isinstance(container, list) or not _is_reference(container[int(item.group(2))]):
                    option_tools.set_path(options, use.option, None)
                    continue
                # One of several measurements: take it out, and renumber the ones after it
                index = int(item.group(2))
                del container[index]
                session.flush()
                for later in range(index + 1, len(container) + 1):
                    rows[f"{item.group(1)}.{later}"].option = f"{item.group(1)}.{later - 1}"
                    rows[f"{item.group(1)}.{later - 1}"] = rows.pop(f"{item.group(1)}.{later}")
                    session.flush()
            owner.options = options
            if isinstance(owner, Device) and owner.enabled:
                module = self._registry.find(owner.kind, owner.module)
                try:
                    ready = module is not None and not _missing(module, options)
                except InvalidOptions:
                    # They didn't fit before either: the daemon says so. Only what's taken out here counts
                    ready = module is not None and not option_tools.missing_required(module.options, options)
                owner.enabled = ready
        session.flush()

    def _info(self, device: Device, secrets: bool) -> DeviceInfo:
        module = self._registry.find(device.kind, device.module)
        interlocks: dict[str, list[dict[str, Any]]] = {}
        if device.kind == DeviceKind.OUTPUT and (session := object_session(device)) is not None:
            rows = session.scalars(
                _interlocks_of([channel.id for channel in device.channels]).order_by(
                    Interlock.channel_id, Interlock.other_id
                )
            )
            for row in rows:
                for mine, other in ((row.channel_id, row.other_id), (row.other_id, row.channel_id)):
                    interlocks.setdefault(mine, []).append({"channel": other, "wait": row.wait})
        options: dict[str, Any] = {}
        options_valid = False
        saved_secrets: list[str] = []
        if module is not None:
            # Only what the module declares now is given out. An option it no longer has stays in
            # the database until the options are saved again, and is never shown: it could be a
            # password the module used to have.
            try:
                options = option_tools.to_stored(module.validate(_declared(module, device.options)))
                options_valid = True
            except InvalidOptions:
                # The saved options don't fit the module any more. The device is listed, without them.
                options = {}
            for option in module.options:
                if option["type"] == "secret" and options.get(option["id"]):
                    saved_secrets.append(option["id"])
                    if not secrets:
                        options[option["id"]] = None
        numbers = {channel.id: channel.number for channel in device.channels}
        types: dict[int, str] = {}
        if module is not None and device.kind == DeviceKind.OUTPUT:
            types = {one["channel"]: one["type"] for one in module.declaration.get("channels", [])}
        ranges = {
            (one["channel"], one["kind"], one["unit"]): (one["range"][0], one["range"][1])
            for one in (module.declaration.get("measurements", []) if module is not None else [])
            if one.get("range")
        }
        # What's stored only when it changes: an Output channel's state, and what the module says is so
        changing = {
            (number, STATE_MEASUREMENTS[kind][0]) for number, kind in types.items() if kind in STATE_MEASUREMENTS
        }
        if module is not None:
            changing |= {
                (one["channel"], one["kind"])
                for one in module.declaration.get("measurements", [])
                if one.get("on_change")
            }
        return DeviceInfo(
            id=device.id,
            kind=device.kind,
            module=device.module,
            module_loaded=module is not None,
            name=device.name,
            enabled=device.enabled,
            parent_id=device.parent_id,
            group_id=device.group_id,
            position=device.position,
            period=device.period,
            start_offset=device.start_offset,
            log_level=device.log_level,
            options=options,
            options_valid=options_valid,
            saved_secrets=tuple(saved_secrets),
            options_version=device.module_options_version,
            channels=tuple(
                ChannelInfo(
                    channel.id,
                    channel.number,
                    channel.name,
                    {key: copy.deepcopy(value) for key, value in channel.options.items() if key != CHANNEL_SETTINGS},
                    types.get(channel.number, ""),
                    self._shown_settings(module, channel) | {INTERLOCKS: interlocks.get(channel.id, [])}
                    if device.kind == DeviceKind.OUTPUT
                    else None,
                )
                for channel in device.channels
            ),
            measurements=tuple(
                MeasurementInfo(
                    id=measurement.id,
                    channel=numbers.get(measurement.channel_id or ""),
                    kind=measurement.kind,
                    source_unit=measurement.source_unit,
                    storage_unit=self._storage_unit(measurement.kind, measurement.source_unit),
                    display_unit=measurement.display_unit,
                    name=measurement.name,
                    enabled=measurement.enabled,
                    transform=copy.deepcopy(measurement.transform),
                    on_change=(numbers.get(measurement.channel_id or ""), measurement.kind) in changing,
                    range=ranges.get((numbers.get(measurement.channel_id or ""), *_reported(measurement))),
                    can_be_rescaled=self._can_be_rescaled(module, measurement),
                )
                for measurement in sorted(device.measurements, key=lambda one: one.position)
            ),
            created_at=device.created_at,
            updated_at=device.updated_at,
            action_list=device.action_list,
            no_wait=device.action_no_wait,
            actions_again=device.actions_again,
            keeps_off=self._keeps_off(module, device),
        )

    @staticmethod
    def _keeps_off(module: LoadedModule | None, device: Device) -> tuple[str, ...]:
        if module is None or device.kind != DeviceKind.FUNCTION:
            return ()
        return tuple(option_tools.kept_off(module.options, device.options))

    @staticmethod
    def _shown_settings(module: LoadedModule | None, channel: Channel) -> dict[str, Any]:
        settings = channel_settings(channel.options)
        if settings["force"] is None:
            settings["force"] = module is not None and sends_again(module)
        return settings

    def _storage_unit(self, kind: str, unit: str) -> str:
        try:
            return self._registry.units.storage_unit(kind, unit)
        except UnitError:
            # A kind or unit the user removed: the values are as the module reports them
            return unit


def check_target(
    session: Session, registry: Registry, target: str, target_id: str, option: Mapping[str, Any]
) -> str | None:
    """What's wrong with something an option points at, or None."""
    if target == "measurement":
        measurement = session.get(Measurement, target_id)
        if measurement is None:
            return "This measurement doesn't exist any more"
        if "kinds" in option and measurement.kind not in option["kinds"]:
            return f"This option takes a measurement of {' or '.join(option['kinds'])}"
        if "device_kinds" in option and measurement.device.kind not in option["device_kinds"]:
            return f"This option takes a measurement of a device of kind {' or '.join(option['device_kinds'])}"
    elif target == "channel":
        channel = session.get(Channel, target_id)
        if channel is None or channel.device.kind != DeviceKind.OUTPUT:
            return "This output channel doesn't exist any more"
        output = registry.find(channel.device.kind, channel.device.module)
        if "types" in option and output is not None:
            types = {declared["channel"]: declared["type"] for declared in output.declaration["channels"]}
            if types.get(channel.number) not in option["types"]:
                return f"This option takes a channel of type {' or '.join(option['types'])}"
    elif target == "device":
        device = session.get(Device, target_id)
        if device is None:
            return "This device doesn't exist any more"
        if "kinds" in option and device.kind not in option["kinds"]:
            return f"This option takes a device of kind {' or '.join(option['kinds'])}"
        if "modules" in option and device.module not in option["modules"]:
            return f"This option takes a device of the module {' or '.join(option['modules'])}"
    else:
        method = session.get(Method, target_id)
        if method is None:
            return "This method doesn't exist any more"
        if "kinds" in option and method.type not in option["kinds"]:
            return f"This option takes a {' or a '.join(option['kinds'])}"
    return None


def give_item_ids(
    options: Sequence[Mapping[str, Any]], before: Mapping[str, Any], stored: dict[str, Any], listed: str | None = None
) -> None:
    """An item of a list gets its own ID when it's first saved, and keeps it. An ID that isn't one of the owner's
    saved items for the list, or is given twice, isn't taken: the item is new.

    :param listed: the list whose items are measurements: one that measures something else now is a new series,
        with a new ID
    """
    for declared in options:
        if declared["type"] != "group_list":
            continue
        saved = {
            str(item.get(option_tools.ITEM_ID)): item
            for item in before.get(declared["id"]) or []
            if isinstance(item, Mapping) and item.get(option_tools.ITEM_ID)
        }
        seen: set[str] = set()
        for item in stored.get(declared["id"]) or []:
            if not isinstance(item, dict):
                continue
            given = item.get(option_tools.ITEM_ID)
            earlier = saved.get(str(given)) if given else None
            if (
                earlier is None
                or given in seen
                or (declared["id"] == listed and earlier.get("kind") != item.get("kind"))
            ):
                item[option_tools.ITEM_ID] = new_id()
            seen.add(str(item[option_tools.ITEM_ID]))


def index_uses(owner: Device | Widget, found: Iterable[option_tools.Reference]) -> None:
    """Rewrite the index of what an owner's options use. The rows are changed in place: replacing them all would
    add the new ones before the old ones are gone, and an option has one row."""
    rows = {row.option: row for row in owner.references}
    wanted = {reference.option: reference for reference in found}
    for option, old in rows.items():
        if option not in wanted:
            owner.references.remove(old)
    for option, reference in wanted.items():
        if option not in rows:
            rows[option] = Reference(option=option)
            owner.references.append(rows[option])
        for target in ("device", "channel", "measurement", "method"):
            setattr(rows[option], f"to_{target}_id", reference.id if target == reference.target else None)


def _reported(measurement: Measurement) -> tuple[str, str]:
    """The kind and unit its module reports: those it has, unless it's rescaled."""
    if measurement.transform:
        return str(measurement.transform["of"]["kind"]), str(measurement.transform["of"]["unit"])
    return measurement.kind, measurement.source_unit


def check_failed(said: str) -> InvalidOptions:
    """A mistake in a module's own check of its options: what whoever saves them is told."""
    return InvalidOptions({"options": f"The module's check of the options failed: {said}"})


def _method(row: Method) -> methods.Method:
    """What's stored as a method, as it's worked with. Raises ServiceError for what isn't stored as one is."""
    from mycodo.services.methods import build

    return build(row.type, row.id, row.name, row.options, [(step.id, step.options) for step in row.steps])


def _programs_of(session: Session, run_id: str) -> list[str]:
    run = session.get(Device, run_id)
    return programs_of(run.options or {}) if run is not None and run.module == RUN_MODULE else []


def _values_of(method: Method, which: str) -> Mapping[str, Any] | None:
    """What a method's values are, as its settings say, or one of a program's other values, by its ID. None: it has no
    such value."""
    if not which:
        return method.options
    others = method.options.get("others") or ()
    return next((one for one in others if isinstance(one, Mapping) and one.get("id") == which), None)


def _method_of(session: Session, method_id: str) -> methods.Method | None:
    """A method by its ID. None: it isn't there, or isn't stored as one is."""
    row = session.get(Method, method_id)
    try:
        return _method(row) if row is not None else None
    except ServiceError:
        return None


def _measures_methods(module: LoadedModule) -> bool:
    return any("values_of" in declared for declared in module.declaration.get("measurements", ()))


def _declared(module: LoadedModule, saved: Mapping[str, Any]) -> dict[str, Any]:
    """The saved options the module still declares."""
    declared = {option["id"] for option in module.options}
    return {key: value for key, value in saved.items() if key in declared}


def _missing(module: LoadedModule, saved: Mapping[str, Any]) -> list[str]:
    """The required options that have no value, of those that are saved. One the module has only since they were
    saved has its default, as the device gets it. Raises InvalidOptions when they don't fit the module any more."""
    given = option_tools.to_stored(module.validate(_declared(module, saved)))
    return option_tools.missing_required(module.options, given)


def _seconds(value: Any, label: str) -> float:
    """A time given as a channel's setting, checked."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ServiceError(f"{label} is a number of seconds")
    if not 0 <= value <= LIMIT_MAX:
        raise ServiceError(f"{label} is from 0 to {LIMIT_MAX:g} seconds (a week)")
    return float(value)


NOT_TOGETHER = "{by} switches {of} on, so they can't be kept from being on together"
BOTH_ON = "{by} switches both {one} and {other} on, and they're never to be on together"


def _interlocks_of(channel_ids: Iterable[str]) -> Select[Interlock]:
    """The rows that say what any of these channels is never on together with."""
    ids = list(channel_ids)
    return select(Interlock).where(or_(Interlock.channel_id.in_(ids), Interlock.other_id.in_(ids)))


def channel_label(device_name: str, channels: int, name: str, number: int) -> str:
    """What an Output's channel is called where it's said: the device's name, and the channel's where
    the device has several."""
    return f"{device_name}: {name or f'channel {number}'}" if channels > 1 else device_name


def _channel_label(channel: Channel) -> str:
    return channel_label(channel.device.name, len(channel.device.channels), channel.name, channel.number)


def _measurement_name(units: Units, measurement: Measurement) -> str:
    if measurement.name:
        return measurement.name
    try:
        return units.kind(measurement.kind).name
    except UnitError:
        return measurement.kind


def _group_info(group: DeviceGroup) -> GroupInfo:
    return GroupInfo(group.id, group.name, group.position)


def _group_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ServiceError("A group needs a name")
    if len(name) > NAME_MAX:
        raise ServiceError(f"A group's name has at most {NAME_MAX} characters")
    return name


# For a list of devices: their channels and measurements are read for all of them at once, not for each
# device when it's looked at. A list of a hundred devices is three questions to the database then, not two
# hundred, which is what a page on a Raspberry Pi waits for.
_WITH_ITS_PARTS = (selectinload(Device.channels), selectinload(Device.measurements))


def _put(listed: Sequence[Any], one: Any, after: str | None | _Unset) -> list[Any]:
    """A list with one item put after another of it (None: first). Last, when that one isn't in it. After
    itself, it stays where it is."""
    if after == one.id and any(item.id == one.id for item in listed):
        return list(listed)
    others = [item for item in listed if item.id != one.id]
    at = 0 if after is None else next((at + 1 for at, item in enumerate(others) if item.id == after), len(others))
    return [*others[:at], one, *others[at:]]


def _before(listed: Sequence[Any], one: Any) -> str | None:
    """What comes before an item of a list: None for the first, and for one that isn't in it."""
    at = next((at for at, item in enumerate(listed) if item.id == one.id), 0)
    return str(listed[at - 1].id) if at else None


def _values_beside(row: Reference) -> list[str]:
    """The options of a widget that hold a value of the measurement this line is for, by their paths: those declared
    as ``of`` its option, in the same item of a list, or in the items of a list beside it."""
    widget = row.from_widget
    kind = WIDGETS.get(widget.module) if widget is not None else None
    if widget is None or kind is None:
        return []
    within, _, chosen = row.option.rpartition(".")
    item = option_tools.get_path(widget.options, within) if within else widget.options
    found = []

    def look(values: Mapping[str, Any], at: str) -> None:
        for name, value in values.items():
            path = f"{at}{name}"
            declared = option_tools.option_at(kind.options, path) or {}
            if value is not None and declared.get("type") == "measurement_value" and declared.get("of") == chosen:
                found.append(path)
            elif declared.get("type") == "group_list" and all(one["id"] != chosen for one in declared["options"]):
                for place, inside in enumerate(value or []):
                    look(inside, f"{path}.{place}.")

    look(item or {}, f"{within}." if within else "")
    return found


def _owner(row: Reference) -> tuple[str, Device | Widget | Method]:
    """The device, widget or method whose option a reference row is."""
    if row.from_device is not None:
        return "device", row.from_device
    if row.from_widget is not None:
        return "widget", row.from_widget
    assert row.from_method is not None
    return "method", row.from_method


def commands_of(kind: str, module: LoadedModule | None) -> list[tuple[str, str]]:
    """The commands a device has, each as its ID and what it's called: its module's, "Start over" for one that
    can follow a method, and "Measure now" for an Input that's asked to measure: one that listens can't be."""
    found = [(str(command["id"]), str(command["label"])) for command in declared_commands(module)]
    listens = module is not None and module.declaration.get("listens", False)
    if kind == DeviceKind.INPUT and not listens and all(command != MEASURE for command, _ in found):
        found.insert(0, (MEASURE, "Measure now"))
    return found


def action_lists(kind: str, module: LoadedModule | None) -> tuple[str, ...]:
    """The lists of Actions a device has, by their IDs: "" where it has one, and none for a device that
    runs no Actions."""
    if kind == DeviceKind.INPUT:
        return ("",)
    declared = module.declaration.get("actions", False) if module is not None and kind == DeviceKind.FUNCTION else False
    if isinstance(declared, list):
        return tuple(one["id"] for one in declared)
    return ("",) if declared else ()


def lists_undone(module: LoadedModule | None) -> dict[str, str]:
    """Of a Function's lists of Actions those that undo another, each with that one, by their IDs."""
    declared = module.declaration.get("actions", False) if module is not None else False
    return {one["id"]: one["undoes"] for one in declared if "undoes" in one} if isinstance(declared, list) else {}


def _default_period(module: LoadedModule) -> float | None:
    """Seconds between runs of a new device: the module's, or a usual one for modules that run periodically."""
    declared = module.declaration.get("period")
    if "period" in module.declaration and declared is None:
        return None
    if declared is not None:
        # A module can't ask for less than a user can set
        return max(float(declared), PERIOD_MIN)
    if module.kind == DeviceKind.INPUT and not module.declaration.get("listens", False):
        return 15.0
    if module.kind == DeviceKind.FUNCTION and not module.declaration.get("on_change", False):
        return 60.0
    return None


def _list_position(use: Use) -> tuple[str, int]:
    item = _LIST_ITEM.fullmatch(use.option)
    return (item.group(1), int(item.group(2))) if item else (use.option, -1)


def _is_reference(value: Any) -> bool:
    """Whether a list item is a reference (one of several measurements), not a group of options."""
    return isinstance(value, Mapping) and len(value) == 1 and next(iter(value)) in ("measurement",)
