"""Whether something can run a program with steps that wait for the measurement, and whether what goes by the run
holds that close enough to its value for the steps not to wait for ever.

Asked whenever one of the three is saved: the program, what runs it, and what goes by that.
"""

from collections.abc import Callable, Iterator, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mycodo import methods
from mycodo.db import Channel, Device, Measurement, Reference
from mycodo.methods import Method, Other, Program, Side
from mycodo.module.program import IN_STEP, PROGRAM, RUN_MODULE
from mycodo.registry import LoadedModule, Registry
from mycodo.registry import options as option_tools
from mycodo.units import UnitError
from mycodo.units.shown import in_unit

NO_SUCH_VALUE = "The program has no such value: choose another"
NOBODY_MEASURES = "This program has steps that wait for a measurement, which nothing here tells it of."
NOBODY_GOES_ON = 'This program has a step where it can stop until somebody presses "Resume", and here is none.'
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
    found: dict[str, str] = _twice(options, method_of) if module.id == RUN_MODULE else {}
    had = {value for _, value in _listed(module, device.options or {})}
    for path, chosen in option_tools.methods_chosen(module.options, options).items():
        program = method_of(chosen.method)
        for option, value in chosen.values:
            if "." in option and value in had:
                # What's measured for a value that only the program before had: it's of use once that's picked again
                continue
            if program is not None and (not isinstance(program, Program) or not methods.other_of(program, value)):
                found[_beside(path, option)] = NO_SUCH_VALUE
        if isinstance(program, Program):
            found |= _cant_give(session, registry, module, options, path, program)
        if not isinstance(program, Program) or not (methods.can_stand(program) or methods.is_told(program)):
            continue
        waits_for = waited_for(program)
        if chosen.by:
            if _runs(session, registry, chosen.by) == program.id:
                found |= _too_far(session, registry, module, options, path, program)
            continue
        # In a list: the list, its item's ID and the option in it
        parts = path.split(".")
        declared = option_tools.option_at(module.options, ".".join(dict.fromkeys((parts[0], parts[-1])))) or {}
        measured_by, others_by = declared.get("measured_by"), declared.get("others_by")
        if not measured_by or (waits_for - {""} and not others_by):
            why = NOBODY_MEASURES if waits_for else NOBODY_GOES_ON
            found[path] = why
            continue
        if "" in waits_for:
            if not chosen.measured_by:
                if "" in _only_measured(program):
                    found[measured_by] = CHOOSE_IT
            elif why := _of_another_kind(session, registry, chosen.measured_by, program):
                found[measured_by] = why
        if others_by:
            found |= _others(session, registry, others_by, chosen, program)
        if not found.keys() & {measured_by, others_by}:
            for reads, option, reader in read_by(session, registry, device, program.id):
                if wrong := _too_far(session, registry, *reader, option, program):
                    found[path] = f"{reads.name} goes by this. {next(iter(wrong.values()))}"
    return found


def _twice(options: Mapping[str, Any], method_of: MethodOf) -> dict[str, str]:
    """What's wrong with the programs of a run where one is there more than once: what goes by it couldn't be told
    from what goes by the other, when the run gets another program."""
    own, *beside = [
        str(one["method"]) if isinstance(one, Mapping) and one.get("method") else ""
        for one in (options.get(PROGRAM), *(item.get(PROGRAM) for item in options.get(IN_STEP) or ()))
    ]
    if own and own in beside:
        program = method_of(own)
        name = program.name if program is not None else own
        return {PROGRAM: f'"{name}" is in step with this already: take it out of "Programs in step with it" first'}
    return {IN_STEP: "One of these programs is there twice"} if len(set(beside)) < len(beside) else {}


def _beside(path: str, option: str) -> str:
    """The path of an option that's beside another, or in a list that is."""
    return ".".join([*path.split(".")[:-1], option])


def waited_for(program: Program) -> set[str]:
    """The IDs of the values that steps of a program wait for, or that tick off what's to do in them, its own as
    ""."""
    return ticks_off(program) | {step.by for step in program.steps if methods.counts_near(step)}


def ticks_off(program: Program) -> set[str]:
    """The IDs of the values that tick off something to do."""
    return {task.by for step in program.steps for task in step.tasks if task.by is not None}


def _only_measured(program: Program) -> set[str]:
    """Those of them that have to be measured: a step that waits for one can't end in another way by itself or by
    "Done", or it's to tick off something."""
    return ticks_off(program) | {
        step.by
        for step in program.steps
        if methods.counts_near(step)
        and not any(task.ends for task in step.tasks)
        and not (step.longest > 0 and step.then is methods.Overdue.NEXT)
    }


def _others(
    session: Session, registry: Registry, listed: str, chosen: option_tools.Chosen, program: Program
) -> dict[str, str]:
    """What's wrong with the measurements for a program's other values."""
    measured, found = dict(chosen.others_by), {}
    for value in sorted(_only_measured(program) - {""} - set(measured)):
        other = methods.other_of(program, value)
        if other is not None and listed not in found:
            does = "something to do that's done by" if value in ticks_off(program) else "steps that wait for"
            found[listed] = f'The program has {does} "{other.name}": add the measurement for that'
    for value, measurement in measured.items():
        other = methods.other_of(program, value)
        if other is not None and other.kind and (why := _of_another_kind(session, registry, measurement, other)):
            found[listed] = f"{other.name}: {why}"
    values = [value for option, value in chosen.values if option.startswith(f"{listed}.")]
    if len(set(values)) < len(values):
        found[listed] = "One of the program's values is there twice"
    return found


def gone_by(session: Session, registry: Registry, method_id: str) -> dict[str, list[str]]:
    """What goes by each of a program's other values: the names of the devices, by the value's ID."""
    found: dict[str, list[str]] = {}
    pointing = select(Reference.from_device_id).where(Reference.to_method_id == method_id)
    for device in session.scalars(select(Device).where(Device.id.in_(pointing)).order_by(Device.name)):
        module = registry.find(device.kind, device.module)
        chosen = option_tools.methods_chosen(module.options, device.options or {}, hidden=True) if module else {}
        for value in sorted({one for each in chosen.values() if each.method == method_id for one in each.other_values}):
            found.setdefault(value, []).append(device.name)
    return found


def _runs(session: Session, registry: Registry, run_id: str) -> str:
    """The ID of the program that a run has."""
    run = session.get(Device, run_id)
    module = registry.find(run.kind, run.module) if run is not None else None
    return its_program(module, run.options or {}) if run is not None and module is not None else ""


def its_program(module: LoadedModule, options: Mapping[str, Any]) -> str:
    """The ID of the program that something has at a place of its own."""
    picked = option_tools.methods_chosen(module.options, options).values()
    return next((chosen.method for chosen in picked if not chosen.by), "")


def read_by(
    session: Session, registry: Registry, run: Device, program_id: str
) -> Iterator[tuple[Device, str, tuple[LoadedModule, Mapping[str, Any]]]]:
    """What goes by a run with the run's own program: the device, the option with that, and its module and options."""
    pointing = select(Reference.from_device_id).where(Reference.to_device_id == run.id)
    for device in session.scalars(select(Device).where(Device.id.in_(pointing)).order_by(Device.name)):
        module = registry.find(device.kind, device.module)
        if module is None:
            continue
        for path, chosen in option_tools.methods_chosen(module.options, device.options or {}).items():
            if chosen.by == run.id and chosen.method == program_id:
                yield device, path, (module, device.options or {})


def same_values(
    module: LoadedModule, options: Mapping[str, Any], path: str, before: Program, after: Program
) -> dict[str, str]:
    """What the options beside a program that say which of its values are gone by are with another program there: the
    ID of the value that has the same name in that, or the same ID when none has. By the path of each option.

    A value that was renamed still has the ID of its first name, so two can be called the same and have other IDs.
    """
    found = {}
    for option, value in option_tools.methods_chosen(module.options, options)[path].values:
        had = methods.other_of(before, value)
        alike = [one.id for one in after.others if had is not None and one.name.casefold() == had.name.casefold()]
        found[_beside(path, option)] = alike[0] if alike else value
    return found


def measured_alike(
    module: LoadedModule, was: Mapping[str, Any], options: Mapping[str, Any], before: Program, after: Program
) -> dict[str, str]:
    """What a run's list of what's measured for a program's other values is with another program: the ID of the value
    of the same name, or the same ID when none has. By the path of the option in the list. In a list that was changed
    along with the program, a value that the new one has by its ID was chosen for that.

    :param was: the run's options before
    """
    listed = list(_listed(module, options))
    changed = listed != list(_listed(module, was))
    alike: dict[str, str] = {}
    for path, value in listed:
        had = methods.other_of(before, value)
        if had is not None and not (changed and methods.other_of(after, value) is not None):
            for one in after.others:
                if one.name.casefold() == had.name.casefold():
                    alike[path] = one.id
    # One that stays is there already
    taken, found = {value for path, value in listed if path not in alike}, {}
    for path, id in alike.items():
        if id not in taken:
            found[path] = id
            taken.add(id)
    return found


def _listed(module: LoadedModule, options: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """The other values of a program that something is measured for in a list, by the path of the option there."""
    for chosen in option_tools.methods_chosen(module.options, options).values():
        yield from ((option, value) for option, value in chosen.values if "." in option)


def _of_another_kind(session: Session, registry: Registry, measurement_id: str, program: Program | Other) -> str:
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
    further: it does nothing there, and the step waits for ever. For a step that waits until its value is reached or
    passed, nothing before that is close enough. By the option with that distance (``holds_within``)."""
    units, shown = registry.units, option_tools.shown_options(module.options, options)
    found: dict[str, str] = {}
    # Which of the program's values it holds
    value = option_tools.value_of(module.options, options, path)
    of = methods.other_of(program, value) if value else program
    if of is None or not of.kind:
        return found
    # In a step in which the program says how much it gives, it isn't held
    power = {str(options[one["id"]]) for one in _drives(module, options, path)}
    held = [(number, step) for number, step in enumerate(program.steps, 1) if not _given(step, power)]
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
            to_its = units.conversion(units.values_in(of.kind), stored)
        except UnitError:
            continue
        past = option.get("goes_past")
        goes_past = past is not None and option_tools.holds(past, module.options, options)
        for number, step in held:
            if not methods.counts_near(step) or step.by != value:
                continue
            close = methods.close_enough(program, step) * to_its.factor
            how = in_unit(option, units, stored, measurement.display_unit or stored)
            allowed, near = (f"{how.shown(one)} {how.said}".rstrip() for one in (distance, close))
            why = ""
            if step.side is not Side.NEAR:
                short, more = ("below", "more") if step.side is Side.ABOVE else ("above", "less")
                if not goes_past and option.get("side", short) == short:
                    why = (
                        f"waits until it's at its value or {more}. Within that distance nothing is done, so it could "
                        'wait for ever. Set it to 0, or have the step count while the measurement "is near it"'
                    )
            elif to_its.linear and close <= distance:
                why = (
                    f"only counts within {near} of its value, so it could wait for ever. What's close enough in the "
                    "step has to be more than that"
                )
            if why:
                found[option["id"]] = f'"{option["label"]}" is {allowed}, and step {number} of the program {why}'
                break
    return found


def _drives(module: LoadedModule, options: Mapping[str, Any], path: str) -> list[Mapping[str, Any]]:
    """The options with a value of the program at a path that says how much the outputs give, where one is chosen."""
    shown = option_tools.shown_options(module.options, options)
    return [
        one
        for one in module.options
        if one.get("drives") and one.get("value_of") == path and one["id"] in shown and options.get(one["id"])
    ]


def _given(step: methods.Step, values: set[str]) -> bool:
    """Whether a step gives one of these of the program's other values."""
    return any(id in values and value is not None for id, value in step.others)


def _cant_give(
    session: Session,
    registry: Registry,
    module: LoadedModule,
    options: Mapping[str, Any],
    path: str,
    program: Program,
) -> dict[str, str]:
    """What's wrong when a step says that the outputs give what they can't, by the option with that value."""
    found: dict[str, str] = {}
    shown = option_tools.shown_options(module.options, options)
    for option in _drives(module, options, path):
        below, name = option.get("below_0"), options[option["id"]]
        there = {one: options.get(one) for one in option["drives"] if one in shown}
        for number, step in enumerate(program.steps, 1):
            value = dict(step.others).get(name)
            if value is None or isinstance(value, bool):
                continue
            its = there.get(below) if value < 0 else None
            its = its or next((chosen for one, chosen in there.items() if one != below or len(there) == 1), None)
            why = ""
            if abs(value) > 100:
                why = "the most is 100 %"
            elif value < 0 and there and below not in there:
                why = "below 0 is for an output that lowers, and there's none here"
            elif option.get("only_on_off") and abs(value) not in (0, 100) and _only_on_off(session, registry, its):
                why = "this output is only switched on or off here: 100 % is on, and 0 % is off"
            if why:
                found[option["id"]] = f"Step {number} of the program gives {value:.4g} %, and {why}"
                break
    return found


def _only_on_off(session: Session, registry: Registry, chosen: Any) -> bool:
    channel = session.get(Channel, chosen["channel"]) if isinstance(chosen, Mapping) else None
    output = registry.find(channel.device.kind, channel.device.module) if channel is not None else None
    if channel is None or output is None:
        return False
    return any(one["channel"] == channel.number and one["type"] == "on_off" for one in output.declaration["channels"])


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
