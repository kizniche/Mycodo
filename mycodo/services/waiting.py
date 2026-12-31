"""Whether something can run a program with steps that wait for the measurement, and whether what goes by the run
holds that close enough to its value for the steps not to wait for ever.

Asked whenever one of the three is saved: the program, what runs it, and what goes by that.
"""

from collections.abc import Callable, Iterator, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mycodo import methods
from mycodo.db import Device, Measurement, Reference
from mycodo.methods import Method, Program
from mycodo.registry import LoadedModule, Registry
from mycodo.registry import options as option_tools
from mycodo.units import UnitError
from mycodo.units.shown import in_unit

NOBODY_MEASURES = "This program has steps that wait for a measurement, which nothing here tells it of."
RUN_IT = 'Add a "Run a Program" Function for it, with the measurement, and choose that under "Goes by the run"'
CHOOSE_IT = "The program has steps that wait for a measurement: choose which one"

# A method by its ID, as it is or as it's about to be saved. None: it isn't there, or can't be read
MethodOf = Callable[[str], Method | None]


def problems(
    session: Session,
    registry: Registry,
    device: Device,
    module: LoadedModule,
    options: Mapping[str, Any],
    method_of: MethodOf,
) -> dict[str, str]:
    """What's wrong with a device that has such a program, by its option.

    :param options: its options, as they are or as they're about to be saved
    """
    found: dict[str, str] = {}
    for path, chosen in option_tools.methods_chosen(module.options, options).items():
        program = method_of(chosen.method)
        if not isinstance(program, Program) or not methods.by_measurement(program):
            continue
        if chosen.by:
            if _runs(session, registry, chosen.by) == program.id:
                found |= _too_far(session, registry, module, options, path, program)
            continue
        # In a list: the list, its item's ID and the option in it
        parts = path.split(".")
        declared = option_tools.option_at(module.options, ".".join(dict.fromkeys((parts[0], parts[-1])))) or {}
        measured_by = declared.get("measured_by")
        if not measured_by:
            found[path] = f"{NOBODY_MEASURES} {RUN_IT}" if declared.get("by") else NOBODY_MEASURES
        elif not chosen.measured_by:
            found[measured_by] = CHOOSE_IT
        elif why := _of_another_kind(session, registry, chosen.measured_by, program):
            found[measured_by] = why
        else:
            for name, option, reader in _readers(session, registry, device, program):
                if wrong := _too_far(session, registry, *reader, option, program):
                    found[path] = f"{name} goes by this. {next(iter(wrong.values()))}"
    return found


def _runs(session: Session, registry: Registry, run_id: str) -> str:
    """The ID of the program that a run has."""
    run = session.get(Device, run_id)
    module = registry.find(run.kind, run.module) if run is not None else None
    if run is None or module is None:
        return ""
    picked = option_tools.methods_chosen(module.options, run.options or {}).values()
    return next((chosen.method for chosen in picked if not chosen.by), "")


def _readers(
    session: Session, registry: Registry, run: Device, program: Program
) -> Iterator[tuple[str, str, tuple[LoadedModule, Mapping[str, Any]]]]:
    """What goes by a run with the run's own program: its name, the option with that, and its module and options."""
    pointing = select(Reference.from_device_id).where(Reference.to_device_id == run.id)
    for device in session.scalars(select(Device).where(Device.id.in_(pointing)).order_by(Device.name)):
        module = registry.find(device.kind, device.module)
        if module is None:
            continue
        for path, chosen in option_tools.methods_chosen(module.options, device.options or {}).items():
            if chosen.by == run.id and chosen.method == program.id:
                yield device.name, path, (module, device.options or {})


def _of_another_kind(session: Session, registry: Registry, measurement_id: str, program: Program) -> str:
    measurement, units = session.get(Measurement, measurement_id), registry.units
    if measurement is None:
        return ""
    try:
        stored = units.storage_unit(measurement.kind, measurement.source_unit)
        if units.convertible(stored, units.values_in(program.kind)):
            return ""
        names = units.kind(measurement.kind).name, units.kind(program.kind).name
    except UnitError:
        return ""
    return f"This is of the kind {names[0]}, and the program's values are of the kind {names[1]}"


def _too_far(
    session: Session,
    registry: Registry,
    module: LoadedModule,
    options: Mapping[str, Any],
    path: str,
    program: Program,
) -> dict[str, str]:
    """What's wrong when a controller lets the measurement be as far from the program's value as is close enough, or
    further: it does nothing there, and the step waits for ever. By the option with that distance
    (``holds_within``)."""
    units, shown = registry.units, option_tools.shown_options(module.options, options)
    found = {}
    for option in module.options:
        distance = options.get(option["id"])
        if option.get("holds_within") != path or option["id"] not in shown or not distance:
            continue
        chosen = options.get(option["of"])
        measurement = session.get(Measurement, chosen["measurement"]) if isinstance(chosen, Mapping) else None
        if measurement is None:
            continue
        try:
            stored = units.storage_unit(measurement.kind, measurement.source_unit)
            to_its = units.conversion(units.values_in(program.kind), stored)
        except UnitError:
            continue
        for number, step in enumerate(program.steps, 1):
            close = methods.close_enough(program, step) * to_its.factor
            if not methods.counts_near(step) or not to_its.linear or close > distance:
                continue
            how = in_unit(option, units, stored, measurement.display_unit or stored)
            allowed, near = (f"{how.shown(one)} {how.said}".rstrip() for one in (distance, close))
            found[option["id"]] = (
                f'"{option["label"]}" is {allowed}, and step {number} of the program only counts within {near} of its '
                f"value, so it could wait for ever. What's close enough in the step has to be more than that"
            )
            break
    return found


def program_problems(session: Session, registry: Registry, program: Program, method_of: MethodOf) -> dict[str, str]:
    """What's wrong with the devices that have a program picked, by the device's ID: the first thing, in a sentence."""
    found: dict[str, str] = {}
    pointing = select(Reference.from_device_id).where(Reference.to_method_id == program.id)
    for device in session.scalars(select(Device).where(Device.id.in_(pointing)).order_by(Device.name)):
        module = registry.find(device.kind, device.module)
        if module is None:
            continue
        for problem in problems(session, registry, device, module, device.options or {}, method_of).values():
            found.setdefault(device.id, f"{device.name}: {problem}")
    return found
