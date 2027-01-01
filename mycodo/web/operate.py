"""Switching an Output's channel, running a device's commands and activating it, as a form asked for it: for the
devices' pages and for the widgets of a dashboard. And what a Blueprint's pages and the API do alike.

Each gives what's wrong, or "" when it was done: a page shows it where the button is.
"""

import math
from collections.abc import Iterable, Mapping
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from mycodo.registry import InvalidOptions, Registry
from mycodo.services import DeviceInfo, DeviceService, Incomplete, ServiceError
from mycodo.services.setups import ACTIVATED, ADD, SetupService, to_try, tried_with
from mycodo.units import Units
from mycodo.web import forms
from mycodo.web.daemon import DaemonClient, DaemonDown, DaemonRefused

NOT_RUNNING = "The daemon isn't running, so nothing can be switched."


def text(form: FormData, name: str) -> str:
    typed = form.get(name)
    return typed.strip() if isinstance(typed, str) else ""


def typed_number(typed: str) -> float:
    """A number that was typed. Raises ValueError for anything else."""
    number = float(typed)
    if not math.isfinite(number):
        raise ValueError(typed)
    return number


async def switch(daemon: DaemonClient, channel_id: str, form: FormData, by: str) -> str:
    """On or off, a duty cycle or an amount, and for how many seconds."""
    asked: dict[str, Any] = {"state": text(form, "state") or None}
    try:
        asked |= {name: typed_number(text(form, name)) for name in ("amount", "duration") if text(form, name)}
    except ValueError:
        return "A duty cycle and a time are numbers"
    try:
        await daemon.switch(channel_id, by=by, **asked)
    except DaemonDown:
        return NOT_RUNNING
    except DaemonRefused as error:
        return str(error)
    return ""


async def hold(daemon: DaemonClient, channel_id: str, form: FormData, by: str) -> str:
    """Held on or off, or released."""
    try:
        await daemon.hold(channel_id, text(form, "hold") or None, by=by)
    except DaemonDown:
        return "The daemon isn't running, so nothing can be held."
    except DaemonRefused as error:
        return str(error)
    return ""


async def override(daemon: DaemonClient, channel_id: str, form: FormData, by: str) -> tuple[str, dict[str, Any] | None]:
    """A manual override: what it's switched to, and for how long. Ended with ``end``. Also gives what to ask first,
    where something keeps the channel off that the form doesn't name in ``despite``."""
    state, amount, how_long = text(form, "state"), text(form, "amount"), text(form, "for")
    despite = [one for one in form.getlist("despite") if isinstance(one, str)]
    try:
        if text(form, "end"):
            await daemon.give_back(channel_id)
            return "", None
        asked: dict[str, Any] = {"state": state or None}
        if amount and state != "off":
            asked["amount"] = typed_number(amount)
        minutes = text(form, "minutes")
        if how_long == "minutes" or (how_long == "hour" and minutes):
            # Minutes that were typed count, also when the choice beside them wasn't changed
            asked["duration"] = typed_number(minutes) * 60
        elif how_long == "hour":
            asked["duration"] = 3600.0
        elif how_long != "given_back":
            raise ValueError
        live = (await daemon.channels()).get(channel_id, {})
        keeping = (live.get("wanted") or {}).get("kept_off_by", [])
        if state != "off" and any(one["function"] not in despite for one in keeping):
            again = {"state": state, "amount": amount, "for": how_long, "minutes": minutes}
            return "", {"channel": channel_id, "keeping": keeping, "form": again}
        await daemon.override(channel_id, by=by, despite=despite, **asked)
    except ValueError:
        return "Say for how long, and give a duty cycle and a time as numbers", None
    except DaemonDown:
        return NOT_RUNNING, None
    except DaemonRefused as error:
        return str(error), None
    return "", None


async def allow(daemon: DaemonClient, channel_id: str) -> str:
    """It can go on again, after its longest time on was over."""
    try:
        await daemon.allow(channel_id)
    except DaemonDown:
        return NOT_RUNNING
    except DaemonRefused as error:
        return str(error)
    return ""


async def command(
    daemon: DaemonClient,
    units: Units,
    device_id: str,
    options: Mapping[str, Any],
    asked: Mapping[str, Any],
    form: FormData,
    measured: Mapping[str, tuple[str, str]],
    by: str,
) -> tuple[str, str, dict[str, str]]:
    """Run a command of a device: what's wrong, what it said, and what's wrong with each field by its label.

    :param options: the device's own
    :param asked: the command as its module declares it
    :param measured: the units of the measurements there are, for fields with values of one
    """
    wrong: dict[str, str] = {}
    fields = asked.get("fields", [])
    given = forms.read(fields, form, {}, units=units, measured=measured, around=options, wrong=wrong)
    problem, said = "", ""
    if asked.get("confirm") and "sure" not in form:
        problem = "Tick the box first: it's asked before this runs."
    elif wrong:
        problem = "Not run. Open the page again: a measurement is shown in another unit now."
    else:
        try:
            said = await daemon.command(device_id, asked["id"], given, by=by)
        except DaemonDown:
            problem = "The daemon isn't running, so nothing can be run."
        except DaemonRefused as error:
            problem, wrong = str(error), dict(error.errors or {})
    labels = {one["id"]: str(one.get("label") or one["id"]) for one in fields}
    return problem, said or "Done.", {labels.get(name.split(".")[0], name): why for name, why in wrong.items()}


async def begin(daemon: DaemonClient, devices: DeviceService, run: DeviceInfo, program_id: str, by: str) -> str:
    """Have a run begin a program, another one or its own again: what's wrong. One that isn't active is activated."""
    if not program_id:
        return "Choose a program first"
    program = {"method": program_id}
    if run.enabled:
        try:
            await daemon.command(run.id, "begin", {"program": program}, by=by)
        except DaemonDown:
            return "The daemon isn't running, so nothing can begin."
        except DaemonRefused as error:
            return str(error)
        return ""
    # It begins now: with a date that's past it would be at a later day of the program at once
    options = {**run.options, "program": program, "starts_on": None}
    try:
        await run_in_threadpool(lambda: devices.update(run.id, options=options, enabled=True))
    except Incomplete:
        return "Not begun: something isn't set yet that it needs. Set it on its own page first."
    except (ServiceError, InvalidOptions) as error:
        return f"Not begun. {error}"
    await daemon.reload(run.id)
    return ""


async def activate(
    daemon: DaemonClient, devices: DeviceService, device_id: str, active: bool
) -> tuple[str, dict[str, str]]:
    """Activate a device, or deactivate it: what's wrong, and which of its settings are missing."""
    try:
        await run_in_threadpool(lambda: devices.update(device_id, enabled=active))
    except Incomplete as error:
        missing = dict.fromkeys(error.missing, "Needed before the device can be activated")
        return "Not activated: set what's marked below first.", missing
    except (ServiceError, InvalidOptions) as error:
        return f"Not activated. {error}", {}
    await daemon.reload(device_id)
    return "", {}


async def activate_all(
    daemon: DaemonClient, devices: DeviceService, registry: Registry, listed: Iterable[DeviceInfo]
) -> dict[str, str]:
    """Activate those that aren't, what's read and switched before what does that. One that can't be doesn't keep
    the others from it: why, by its ID."""
    listed, wrong = list(listed), {}
    for kind in ACTIVATED:
        for one in listed:
            if one.kind != kind or one.enabled:
                continue
            problem, missing = await activate(daemon, devices, one.id, True)
            if missing:
                module = registry.find(one.kind, one.module)
                labels = {each["id"]: str(each.get("label", each["id"])) for each in (module.options if module else ())}
                problem = f"Set first: {', '.join(labels.get(each, each) for each in missing)}"
            if problem:
                wrong[one.id] = problem.removeprefix("Not activated. ")
    return wrong


async def try_planned(daemon: DaemonClient, setups: SetupService, setup_id: str, name: str, edit_code: bool) -> bool:
    """Have an Input that a setup would add measure once, and keep what came of it with the setup. False: it's none
    that can be tried. Raises ServiceError when the setup was added or given up meanwhile."""
    one = (await run_in_threadpool(setups.look, setup_id, edit_code)).device(name)
    if one is None or one.take != ADD or not one.can_be_tried or one.problem:
        return False
    try:
        found = await daemon.try_input(one.module_id, to_try(one))
    except DaemonDown:
        found = {"works": False, "said": "The daemon isn't running, so nothing can be tried.", "values": []}
    except DaemonRefused as error:
        found = {"works": False, "said": str(error), "values": []}
    kept = {name: {"tried": {"of": tried_with(one)} | found}}
    await run_in_threadpool(lambda: setups.answer(setup_id, devices=kept))
    return True
