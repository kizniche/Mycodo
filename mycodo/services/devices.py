"""Devices: adding one from a module, changing its settings, deleting it, and what uses what.

Every rule about devices is here once. Sessions stay inside: callers get plain objects back
(DeviceInfo), never rows, so nothing outside can change the database by accident.
"""

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Final

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from mycodo.db import Channel, Database, Device, DeviceKind, LogLevel, Measurement, Method, Reference, Widget
from mycodo.module import ModuleError
from mycodo.registry import InvalidOptions, LoadedModule, Registry, UnknownModule
from mycodo.registry import options as option_tools
from mycodo.units import UnitError


class ServiceError(Exception):
    """Something that can't be done, with a message for the user."""


class NotFound(ServiceError):
    pass


class NotAllowed(ServiceError):
    pass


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
    options: dict[str, Any]


@dataclass(frozen=True, slots=True)
class MeasurementInfo:
    id: str
    # The channel's number
    channel: int | None
    kind: str
    # The unit the module reports, the unit values are stored in, and the unit to show them in (None: the preference)
    source_unit: str
    storage_unit: str
    display_unit: str | None
    name: str
    enabled: bool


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
    position: int
    period: float | None
    start_offset: float | None
    log_level: str
    options: dict[str, Any]
    options_version: int
    channels: tuple[ChannelInfo, ...]
    measurements: tuple[MeasurementInfo, ...]
    created_at: datetime
    updated_at: datetime


class _Unset(Enum):
    UNSET = "unset"


UNSET: Final = _Unset.UNSET

_LIST_ITEM = re.compile(r"(.*)\.(\d+)")


class DeviceService:
    def __init__(self, database: Database, registry: Registry) -> None:
        self._database = database
        self._registry = registry

    def get(self, device_id: str, secrets: bool = False) -> DeviceInfo:
        """A device. Passwords and keys in its options are left out unless ``secrets`` is asked for."""
        with self._database.read() as session:
            return self._info(self._device(session, device_id), secrets)

    def all(self, kind: str | None = None, parent_id: str | None = None, secrets: bool = False) -> list[DeviceInfo]:
        """Devices in their order: all of a kind, or the Actions of a parent."""
        query = select(Device).order_by(Device.kind, Device.position, Device.created_at)
        if kind is not None:
            query = query.where(Device.kind == kind)
        if parent_id is not None:
            query = query.where(Device.parent_id == parent_id)
        with self._database.read() as session:
            return [self._info(device, secrets) for device in session.scalars(query)]

    def add(
        self,
        kind: str,
        module_id: str,
        *,
        name: str | None = None,
        parent_id: str | None = None,
        options: Mapping[str, Any] | None = None,
        edit_code: bool = False,
    ) -> DeviceInfo:
        """Add a device of a module, not active yet, with its channels and measurements as the module declares them.

        Options not given get the module's defaults. ``edit_code`` says whether the user may set
        options that hold Python code.
        """
        module = self._module(kind, module_id)
        declaration = module.declaration
        with self._database.write() as session:
            if (kind == DeviceKind.ACTION) != (parent_id is not None):
                raise NotAllowed("An Action is added to a Function or an Input, and only an Action is")
            if parent_id is not None:
                parent = self._device(session, parent_id)
                parent_module = self._registry.find(parent.kind, parent.module)
                runs_actions = parent.kind == DeviceKind.INPUT or (
                    parent_module is not None and parent_module.declaration.get("actions", False)
                )
                if parent.kind not in declaration["applies_to"] or not runs_actions:
                    raise NotAllowed(f"{module.name} can't be added to {parent.name}")
            position = session.scalar(
                select(func.coalesce(func.max(Device.position) + 1, 0)).where(
                    Device.kind == kind, Device.parent_id == parent_id if parent_id else Device.parent_id.is_(None)
                )
            )
            device = Device(
                kind=kind,
                module=module.id,
                module_options_version=module.options_version,
                name=name or module.name,
                parent_id=parent_id,
                position=position or 0,
                period=_default_period(module),
            )
            session.add(device)
            channel_options = option_tools.to_stored(option_tools.validate(module.channel_options_model, {}))
            channels = {
                channel["channel"]: Channel(
                    number=channel["channel"], name=channel.get("name", ""), options=dict(channel_options)
                )
                for channel in declaration.get("channels", [])
            }
            for index, declared in enumerate(declaration.get("measurements", [])):
                channel = channels.setdefault(
                    declared["channel"], Channel(number=declared["channel"], options=dict(channel_options))
                )
                channel.measurements.append(
                    Measurement(
                        device=device,
                        kind=declared["kind"],
                        source_unit=declared["unit"],
                        name=declared.get("name", ""),
                        enabled=declared.get("enabled", True),
                        position=index,
                    )
                )
            device.channels = [channels[number] for number in sorted(channels)]
            session.flush()
            self._set_options(session, device, module, options or {}, edit_code)
            session.flush()
            return self._info(device, secrets=False)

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
    ) -> DeviceInfo:
        """Change what's given and leave the rest.

        ``options`` is all of the device's options. A password or key given as None keeps its
        saved value, since pages never get those to send back. Activating a device needs every
        required option set.
        """
        with self._database.write() as session:
            device = self._device(session, device_id)
            if not isinstance(name, _Unset):
                if not name.strip():
                    raise ServiceError("A device needs a name")
                device.name = name.strip()
            if not isinstance(period, _Unset):
                if period is not None and period <= 0:
                    raise ServiceError("The period is a number of seconds above 0")
                device.period = period
            if not isinstance(start_offset, _Unset):
                if start_offset is not None and start_offset < 0:
                    raise ServiceError("The start offset can't be below 0")
                device.start_offset = start_offset
            if not isinstance(log_level, _Unset):
                if log_level not in tuple(LogLevel):
                    raise ServiceError(f"The log level is one of {', '.join(LogLevel)}")
                device.log_level = log_level
            if not isinstance(position, _Unset):
                device.position = position
            module = self._registry.find(device.kind, device.module)
            if not isinstance(options, _Unset):
                if module is None:
                    raise ServiceError(f"The module {device.module} isn't installed, so its options can't be changed")
                self._set_options(session, device, module, options, edit_code)
            if not isinstance(enabled, _Unset):
                device.enabled = enabled
            if device.enabled:
                if module is None:
                    raise ServiceError(f"The module {device.module} isn't installed, so the device can't be activated")
                missing = option_tools.missing_required(module.options, device.options)
                if missing:
                    raise Incomplete(missing)
            session.flush()
            return self._info(device, secrets=False)

    def used_by(self, device_id: str) -> list[Use]:
        """Every option of another device, a widget or a method that uses this device, its channels or measurements."""
        with self._database.read() as session:
            return self._uses(session, self._device(session, device_id))

    def delete(self, device_id: str, clear_uses: bool = False) -> None:
        """Delete a device with its channels, measurements, Actions and saved state.

        Raises InUse, listing what uses it, unless nothing does. With ``clear_uses`` those options
        are emptied first, and a device that loses a required option is deactivated.
        """
        with self._database.write() as session:
            device = self._device(session, device_id)
            uses = self._uses(session, device)
            if uses and not clear_uses:
                raise InUse(device.name, uses)
            self._clear(session, uses)
            session.delete(device)

    def upgrade_options(self) -> dict[str, str | None]:
        """Convert the options of devices saved by an older version of their module.

        Run when Mycodo starts. Returns each converted device's ID with None, or with what went
        wrong: such a device is deactivated and its options are left as they were.
        """
        results: dict[str, str | None] = {}
        with self._database.write() as session:
            for device in session.scalars(select(Device)):
                module = self._registry.find(device.kind, device.module)
                if module is None or device.module_options_version >= module.options_version:
                    continue
                try:
                    upgraded = module.cls.upgrade_options(device.module_options_version, copy.deepcopy(device.options))
                    self._set_options(session, device, module, upgraded, edit_code=True, keep_secrets=False)
                    device.module_options_version = module.options_version
                    results[device.id] = None
                except Exception as error:
                    device.enabled = False
                    results[device.id] = f"{type(error).__name__}: {error}"
        return results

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
        keep_secrets: bool = True,
    ) -> None:
        """Check options against the module and what they refer to, save them, and rewrite the index of their uses."""
        values = copy.deepcopy(dict(values))
        before = device.options or {}
        if keep_secrets:
            for path in option_tools.paths_of_type(module.options, values, "secret"):
                if option_tools.get_path(values, path) is None and _has_path(before, path):
                    option_tools.set_path(values, path, option_tools.get_path(before, path))
        validated = module.validate(values)
        try:
            module.cls.validate(validated)
        except ModuleError as error:
            raise InvalidOptions({"options": str(error)}) from None
        stored = option_tools.to_stored(validated)
        if not edit_code:
            defaults = option_tools.to_stored(module.validate({}))
            for path in option_tools.paths_of_type(module.options, stored, "code"):
                unchanged = _value(before, path, _value(defaults, path, None))
                if option_tools.get_path(stored, path) != unchanged:
                    raise NotAllowed("Changing Python code needs the permission to edit code")
        found = option_tools.references(module.options, stored)
        errors = {}
        for reference in found:
            declared = option_tools.option_at(module.options, reference.option) or {}
            problem = self._check_target(session, reference.target, reference.id, declared)
            if problem:
                errors[reference.option] = problem
        if errors:
            raise InvalidOptions(errors)
        device.options = stored
        # The rows are changed in place: replacing them all would add the new ones before the
        # old ones are gone, and an option has one row
        rows = {row.option: row for row in device.references}
        wanted = {reference.option: reference for reference in found}
        for option, old in rows.items():
            if option not in wanted:
                device.references.remove(old)
        for option, reference in wanted.items():
            if option not in rows:
                rows[option] = Reference(option=option)
                device.references.append(rows[option])
            for target in ("device", "channel", "measurement", "method"):
                setattr(rows[option], f"to_{target}_id", reference.id if target == reference.target else None)

    def _check_target(self, session: Session, target: str, target_id: str, option: Mapping[str, Any]) -> str | None:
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
            output = self._registry.find(channel.device.kind, channel.device.module)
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
        elif session.get(Method, target_id) is None:
            return "This method doesn't exist any more"
        return None

    @staticmethod
    def _uses(session: Session, device: Device) -> list[Use]:
        """What uses the device or anything that's deleted with it, other than the device and its Actions themselves."""
        family = [device.id, *(action.id for action in device.actions)]
        rows = session.scalars(
            select(Reference)
            .where(
                or_(
                    Reference.to_device_id.in_(family),
                    Reference.to_channel_id.in_(select(Channel.id).where(Channel.device_id.in_(family))),
                    Reference.to_measurement_id.in_(select(Measurement.id).where(Measurement.device_id.in_(family))),
                ),
                or_(Reference.from_device_id.is_(None), Reference.from_device_id.not_in(family)),
            )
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
            uses.append(Use(owner_kind, owner.id, owner.name, row.option, target, target_id))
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
                if module is None or option_tools.missing_required(module.options, options):
                    owner.enabled = False
        session.flush()

    def _info(self, device: Device, secrets: bool) -> DeviceInfo:
        module = self._registry.find(device.kind, device.module)
        options = copy.deepcopy(device.options)
        if not secrets:
            if module is None:
                # Which options are passwords isn't known without the module
                options = {}
            else:
                for path in option_tools.paths_of_type(module.options, options, "secret"):
                    option_tools.set_path(options, path, None)
        numbers = {channel.id: channel.number for channel in device.channels}
        return DeviceInfo(
            id=device.id,
            kind=device.kind,
            module=device.module,
            module_loaded=module is not None,
            name=device.name,
            enabled=device.enabled,
            parent_id=device.parent_id,
            position=device.position,
            period=device.period,
            start_offset=device.start_offset,
            log_level=device.log_level,
            options=options,
            options_version=device.module_options_version,
            channels=tuple(
                ChannelInfo(channel.id, channel.number, channel.name, copy.deepcopy(channel.options))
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
                )
                for measurement in device.measurements
            ),
            created_at=device.created_at,
            updated_at=device.updated_at,
        )

    def _storage_unit(self, kind: str, unit: str) -> str:
        try:
            return self._registry.units.storage_unit(kind, unit)
        except UnitError:
            # A kind or unit the user removed: the values are as the module reports them
            return unit


def _owner(row: Reference) -> tuple[str, Device | Widget | Method]:
    """The device, widget or method whose option a reference row is."""
    if row.from_device is not None:
        return "device", row.from_device
    if row.from_widget is not None:
        return "widget", row.from_widget
    assert row.from_method is not None
    return "method", row.from_method


def _default_period(module: LoadedModule) -> float | None:
    """Seconds between runs of a new device: the module's, or a usual one for modules that run periodically."""
    declared = module.declaration.get("period")
    if declared is not None:
        return float(declared)
    if module.kind == DeviceKind.INPUT and not module.declaration.get("listens", False):
        return 15.0
    if module.kind == DeviceKind.FUNCTION and "run" in vars(module.cls):
        return 60.0
    return None


def _has_path(values: Mapping[str, Any], path: str) -> bool:
    try:
        return option_tools.get_path(values, path) is not None
    except (KeyError, IndexError, AttributeError, TypeError):
        return False


def _value(values: Mapping[str, Any], path: str, default: Any) -> Any:
    try:
        found = option_tools.get_path(values, path)
    except (KeyError, IndexError, AttributeError, TypeError):
        return default
    return default if found is None else found


def _list_position(use: Use) -> tuple[str, int]:
    item = _LIST_ITEM.fullmatch(use.option)
    return (item.group(1), int(item.group(2))) if item else (use.option, -1)


def _is_reference(value: Any) -> bool:
    """Whether a list item is a reference (one of several measurements), not a group of options."""
    return isinstance(value, Mapping) and len(value) == 1 and next(iter(value)) in ("measurement",)
