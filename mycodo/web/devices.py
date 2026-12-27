"""The pages for devices: the list, adding one from a module, and a device's own page.

Inputs for now. Outputs and Functions are devices too, and get these same pages when the
daemon runs them: a kind of device is one entry in KINDS.

What a device is set to comes from the service layer. How it's doing, its newest values and
its log lines come from the daemon, and a page keeps those up to date by asking for the part
again when the daemon says something happened to the device (see /live/events and app.js).
"""

import asyncio
import contextlib
import json
import logging
import math
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from mycodo.db import Permission
from mycodo.hardware.i2c import identity
from mycodo.registry import InvalidOptions, LoadedModule, Registry
from mycodo.services import (
    DeviceInfo,
    DeviceService,
    GroupInfo,
    Incomplete,
    InUse,
    LoginInfo,
    MeasurementInfo,
    ServiceError,
)
from mycodo.services.devices import ChannelInfo, channel_label
from mycodo.units import UnitError, Units
from mycodo.web import forms
from mycodo.web.ages import age_of, is_old
from mycodo.web.daemon import DaemonClient, DaemonDown, DaemonRefused

logger = logging.getLogger("mycodo.web")

# Seconds between the lines that keep an idle stream of events open through nginx
KEEPALIVE = 15.0
# Seconds between looks at whether the browser a stream goes to is still logged in
RECHECK = 15.0


@dataclass(frozen=True)
class Kind:
    """A kind of device that has pages."""

    key: str
    # Its pages' address, and what it's called on them: /inputs, "Inputs", "Input"
    path: str
    plural: str
    singular: str


KINDS = (Kind("input", "inputs", "Inputs", "Input"), Kind("output", "outputs", "Outputs", "Output"))


@dataclass(frozen=True)
class Site:
    """What a group of pages needs from the app it's part of."""

    page: Callable[..., Response]
    logged_in: Callable[[Request, Permission | None], LoginInfo]
    checked: Callable[[Request, LoginInfo, str], None]
    refused: type[Exception]
    daemon: DaemonClient
    devices: DeviceService
    registry: Registry


@dataclass
class Value:
    """A measurement with its newest value, as a page shows it."""

    measurement: MeasurementInfo
    # The name it's shown by: its own, or what it measures
    name: str
    kind_name: str
    # The unit it's shown in, and its symbol
    unit: str
    symbol: str
    text: str = ""
    time: str = ""
    # It was measured too long ago to be what it is now
    old: bool = False


@dataclass
class Row:
    """A device as the list and its own page show it."""

    device: DeviceInfo
    module: LoadedModule | None
    # inactive, starting, running, error, stopped, or unknown when the daemon doesn't say
    state: str
    message: str = ""
    errors: int = 0
    values: list[Value] = field(default_factory=list)
    # An Output's channels, each with what the daemon says it's at
    channels: list["ChannelView"] = field(default_factory=list)
    # When an Output that couldn't be set up is tried again
    next_try: str | None = None


@dataclass
class ChannelView:
    """An Output's channel as a page shows it: its settings, and what it's at now."""

    channel: ChannelInfo
    # The daemon's: state, amount, since, until, by, hold, hold_by, reported, problem. None when it isn't running it.
    live: Mapping[str, Any] | None

    @property
    def name(self) -> str:
        return self.channel.name or f"Channel {self.channel.number}"

    @property
    def state(self) -> str:
        return str(self.live.get("state", "unknown")) if self.live else "unknown"


@dataclass
class Section:
    """A part of a list: the devices of a group, or the ones in none (``group`` None)."""

    group: GroupInfo | None
    rows: list[Any]


def sections(groups: list[GroupInfo], items: list[Any], group_of: Callable[[Any], str | None]) -> list[Section]:
    """A list in its parts: what's in no group first, then each group in its place, each in its own order."""
    found = [Section(None, [item for item in items if group_of(item) is None])]
    found += [Section(group, [item for item in items if group_of(item) == group.id]) for group in groups]
    return found


def number(value: float) -> str:
    """A value as text: more decimals the smaller it is, so 0.512 and 1013.2 both read well."""
    size = abs(value)
    if size >= 1000:
        return f"{value:,.0f}"
    if size >= 100:
        return f"{value:.1f}"
    if size >= 1:
        return f"{value:.2f}"
    return f"{value:.3g}" if value else "0"


def shown_values(
    units: Units, device: DeviceInfo, latest: Mapping[str, Mapping[str, Any]], state: str = "running"
) -> list[Value]:
    """Each measurement of a device with its newest value, in the unit it's shown in, and whether
    that's old.

    :param state: how the device is doing, as the daemon says
    """
    found = []
    for measurement in device.measurements:
        unit = measurement.display_unit or measurement.storage_unit
        try:
            kind_name = units.kind(measurement.kind).name
        except UnitError:
            kind_name = measurement.kind
        try:
            symbol = units.unit(unit).symbol
        except UnitError:
            symbol = unit
        value = Value(measurement, measurement.name or kind_name, kind_name, unit, symbol)
        point = latest.get(measurement.id)
        if point is not None and measurement.on_change and float(point["value"]) < 0:
            # Not known from then on, and not a value to show
            point = None
        if point is not None:
            try:
                value.text = number(units.convert(float(point["value"]), measurement.storage_unit, unit))
            except (UnitError, TypeError, ValueError):
                value.text = number(float(point["value"]))
                value.symbol = measurement.storage_unit
            value.time = str(point.get("time", ""))
            with contextlib.suppress(ValueError, TypeError):
                value.old = is_old(age_of(value.time), state, device.period, measurement.on_change)
        found.append(value)
    return found


def add_pages(app: FastAPI, site: Site) -> None:
    for kind in KINDS:
        _kind_pages(app, site, kind)

    @app.get("/live/events")
    async def events(request: Request) -> Response:
        """What happens in the daemon, as it happens, for the pages that show devices.

        Only which device and what kind of news: the page then asks for the part that shows it,
        which is checked like any other request.
        """
        await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)

        def still_allowed() -> bool:
            try:
                site.logged_in(request, Permission.VIEW_SETTINGS)
            except Exception:
                # Logged out since, or the role was changed: the stream ends
                return False
            return True

        # nginx passes each line on as it comes, and doesn't keep it for a fuller packet
        headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        stream = _relay(site.daemon, request, still_allowed)
        return StreamingResponse(stream, media_type="text/event-stream", headers=headers)


async def _relay(daemon: DaemonClient, request: Request, still_allowed: Callable[[], bool]) -> AsyncIterator[str]:
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=200)

    async def read() -> None:
        with contextlib.suppress(DaemonDown):
            async for event in daemon.events():
                if queue.full():
                    # A browser that doesn't keep up misses the oldest: its page asks again anyway
                    queue.get_nowait()
                queue.put_nowait(event)
        await queue.put(None)

    reader = asyncio.create_task(read())
    try:
        # A browser that lost the stream tries again after this long
        yield "retry: 5000\n\n"
        checked = time.monotonic()
        while True:
            if time.monotonic() - checked >= RECHECK:
                checked = time.monotonic()
                if not await run_in_threadpool(still_allowed):
                    return
            try:
                async with asyncio.timeout(KEEPALIVE):
                    event = await queue.get()
            except TimeoutError:
                if await request.is_disconnected():
                    return
                yield ": still here\n\n"
                continue
            if event is None:
                # The daemon stopped or isn't running: said, and the browser asks again later
                yield 'event: daemon\ndata: {"running": false}\n\n'
                return
            if event.get("type") in ("status", "measurements", "log", "channel") and event.get("device"):
                yield f"event: {event['type']}\ndata: {json.dumps({'device': event['device']})}\n\n"
    finally:
        reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader


def _kind_pages(app: FastAPI, site: Site, kind: Kind) -> None:
    devices, daemon, registry = site.devices, site.daemon, site.registry
    base = f"/{kind.path}"

    def may_see(request: Request) -> LoginInfo:
        return site.logged_in(request, Permission.VIEW_SETTINGS)

    def find(device_id: str) -> DeviceInfo:
        """A device of this kind, or a refusal that reads as a missing page."""
        try:
            device = devices.get(device_id)
        except ServiceError:
            raise site.refused(f"There's no such {kind.singular}", 404) from None
        if device.kind != kind.key:
            raise site.refused(f"There's no such {kind.singular}", 404)
        return device

    async def pins_for(options: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
        """The system's pins, for a module that has a pin to choose: from the daemon, which knows who
        has each. None without such an option, and when the daemon isn't running: a pin is typed then."""
        if not any(option["type"] == "gpio_pin" for option in options):
            return None
        return await daemon.pins()

    async def row(device: DeviceInfo, with_values: bool = True) -> Row:
        module = registry.find(device.kind, device.module)
        channels = await channel_views(device)
        if not device.enabled:
            return Row(device, module, "inactive", values=shown_values(registry.units, device, {}), channels=channels)
        status = await daemon.device(device.id)
        latest = await daemon.latest([one.id for one in device.measurements]) if with_values else {}
        values = shown_values(registry.units, device, latest, status["state"] if status else "unknown")
        if status is None:
            # Active, and the daemon doesn't know it: the daemon isn't running, or hasn't taken it up yet
            return Row(device, module, "unknown", values=values, channels=channels)
        return Row(
            device,
            module,
            status["state"],
            status.get("message", ""),
            status.get("errors", 0),
            values,
            channels,
            status.get("next_try_at"),
        )

    async def channel_views(
        device: DeviceInfo, live: Mapping[str, Mapping[str, Any]] | None = None
    ) -> list[ChannelView]:
        """An Output's channels with what the daemon says each is at. Nothing for another kind."""
        if kind.key != "output":
            return []
        if live is None:
            live = await daemon.channels() if device.enabled else {}
        return [ChannelView(channel, live.get(channel.id)) for channel in device.channels]

    async def rows(listed: list[DeviceInfo]) -> list[Row]:
        states = await daemon.devices()
        live = await daemon.channels() if kind.key == "output" else {}
        wanted = [one.id for device in listed if device.enabled for one in device.measurements]
        latest = await daemon.latest(wanted)
        found = []
        for device in listed:
            module = registry.find(device.kind, device.module)
            status = states.get(device.id)
            values = shown_values(registry.units, device, latest, status["state"] if status else "unknown")
            channels = await channel_views(device, live if device.enabled else {})
            if not device.enabled:
                found.append(Row(device, module, "inactive", values=values, channels=channels))
            elif status is None:
                found.append(Row(device, module, "unknown", values=values, channels=channels))
            else:
                found.append(
                    Row(
                        device,
                        module,
                        status["state"],
                        status.get("message", ""),
                        status.get("errors", 0),
                        values,
                        channels,
                        status.get("next_try_at"),
                    )
                )
        return found

    def context(login: LoginInfo, **more: Any) -> dict[str, Any]:
        user = login.user
        return {
            "active": kind.path,
            "kind": kind,
            "may_edit": user.may(Permission.EDIT_SETTINGS),
            "may_run": user.may(Permission.EDIT_CONTROLLERS),
        } | more

    # The list

    @app.get(base, response_class=HTMLResponse)
    async def device_list(request: Request) -> Response:
        login = await run_in_threadpool(may_see, request)
        listed = await run_in_threadpool(devices.all, kind.key)
        groups = await run_in_threadpool(devices.groups, kind.key)
        running = await daemon.status() is not None
        found = sections(groups, await rows(listed), lambda row: row.device.group_id)
        more = context(login, sections=found, any_rows=bool(listed), daemon_running=running)
        return site.page(request, "devices.html", login, **more)

    # Putting the list in order, and in named groups

    async def arrange_page(request: Request, login: LoginInfo, status: int = 200, problem: str = "") -> Response:
        listed = await run_in_threadpool(devices.all, kind.key)
        groups = await run_in_threadpool(devices.groups, kind.key)
        found = sections(groups, listed, lambda device: device.group_id)
        more = context(login, sections=found, groups=groups, problem=problem)
        return site.page(request, "devices_arrange.html", login, status=status, **more)

    async def arranged(request: Request, change: Callable[[FormData], Any]) -> Response:
        """One change to the order or the groups, then the page again. What can't be done is said on it."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        try:
            await run_in_threadpool(change, form)
        except ServiceError as error:
            return await arrange_page(request, login, 400, str(error))
        return RedirectResponse(f"{base}/arrange", 303)

    @app.get(base + "/arrange", response_class=HTMLResponse)
    async def arrange(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        return await arrange_page(request, login)

    @app.post(base + "/groups/new")
    async def add_group(request: Request) -> Response:
        return await arranged(request, lambda form: devices.add_group(kind.key, _text(form, "name")))

    @app.post(base + "/groups/{group_id}/rename")
    async def rename_group(request: Request, group_id: str) -> Response:
        return await arranged(request, lambda form: devices.rename_group(own_group(group_id), _text(form, "name")))

    @app.post(base + "/groups/{group_id}/move")
    async def move_group(request: Request, group_id: str) -> Response:
        return await arranged(request, lambda form: devices.move_group(own_group(group_id), _steps(form)))

    @app.post(base + "/groups/{group_id}/delete")
    async def delete_group(request: Request, group_id: str) -> Response:
        return await arranged(request, lambda form: devices.delete_group(own_group(group_id)))

    def own_group(group_id: str) -> str:
        """A group of this kind of device, or a refusal that reads as a missing page."""
        if not any(group.id == group_id for group in devices.groups(kind.key)):
            raise site.refused("There's no such group", 404)
        return group_id

    def move_device(device_id: str, form: FormData) -> None:
        device = find(device_id)
        # Dropped somewhere: the place it has there, counted from 0
        to = _place_from(form)
        if "group" in form:
            # No group is a choice too: out of every group
            chosen = _text(form, "group")
            devices.move(device.id, group_id=own_group(chosen) if chosen else None, to=to)
        elif to is not None:
            devices.move(device.id, to=to)
        else:
            devices.move(device.id, by=_steps(form))

    @app.post(base + "/{device_id}/move")
    async def move(request: Request, device_id: str) -> Response:
        return await arranged(request, lambda form: move_device(device_id, form))

    @app.get(base + "/add", response_class=HTMLResponse)
    async def add_page(request: Request, q: str = "") -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        words = q.casefold().split()
        modules = [module for module in registry.all(kind.key) if _matches(module, words)]
        template = "partials/module_list.html" if request.headers.get("HX-Request") else "device_add.html"
        problems = registry.problems if login.user.may(Permission.EDIT_CODE) else {}
        return site.page(request, template, login, **context(login, modules=modules, q=q, problems=problems))

    @app.post(base + "/add")
    async def add(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        try:
            device = await run_in_threadpool(devices.add, kind.key, _text(form, "module"))
        except (ServiceError, LookupError) as error:
            raise site.refused(str(error), 400) from None
        return RedirectResponse(f"{base}/{device.id}?added=1", 303)

    # A device's own page

    async def device_page(
        request: Request,
        login: LoginInfo,
        device: DeviceInfo,
        status: int = 200,
        typed: Mapping[str, Any] | None = None,
        errors: Mapping[str, str] | None = None,
        problem: str = "",
        note: str = "",
        confirm: Mapping[str, Any] | None = None,
    ) -> Response:
        """The page, as saved or with what was typed and what's wrong with it."""
        if not login.user.may(Permission.VIEW_SETTINGS):
            # A role that may run devices and not see their settings: what went wrong, and no page
            raise site.refused(problem or "Your role doesn't allow this page", status if status >= 400 else 403)
        found = await row(device)
        module = found.module
        values = dict(device.options) | dict((typed or {}).get("options", {}))
        option_fields = (
            forms.fields(
                module.options,
                values,
                errors,
                device.saved_secrets,
                login.user.may(Permission.EDIT_CODE),
                typed_again=typed is not None,
                pins=await pins_for(module.options),
                device_id=device.id,
                units=registry.units,
            )
            if module is not None
            else []
        )
        units = registry.units
        unit_choices = {
            one.id: [(unit, _unit_name(units, unit)) for unit in devices.display_units(one.kind, one.storage_unit)]
            for one in device.measurements
        }
        return site.page(
            request,
            "device.html",
            login,
            status=status,
            **context(
                login,
                row=found,
                device=device,
                module=module,
                typed=typed or {},
                errors=errors or {},
                channel_confirm=confirm,
                fields=option_fields,
                unit_choices=unit_choices,
                periodic=device.period is not None,
                problem=problem,
                note=note,
                may_logs=login.user.may(Permission.VIEW_LOGS),
                others=await run_in_threadpool(other_channels, device) if kind.key == "output" else [],
                lines=await daemon.log(device.id) if login.user.may(Permission.VIEW_LOGS) else [],
            ),
        )

    @app.get(base + "/{device_id}", response_class=HTMLResponse)
    async def show(request: Request, device_id: str, added: str = "", saved: str = "") -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find, device_id)
        note = ""
        if added:
            note = f"The {kind.singular} is added. Set it up below, then activate it."
        elif saved:
            note = "Saved."
        return await device_page(request, login, device, note=note)

    @app.post(base + "/{device_id}", response_class=HTMLResponse)
    async def save(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        module = registry.find(device.kind, device.module)
        may_code = login.user.may(Permission.EDIT_CODE)
        typed: dict[str, Any] = {
            "name": _text(form, "name"),
            "period": _text(form, "period"),
            "start_offset": _text(form, "start_offset"),
            "log_level": _text(form, "log_level") or device.log_level,
        }
        errors: dict[str, str] = {}
        changes: dict[str, Any] = {"name": typed["name"], "log_level": typed["log_level"]}
        for name, needed in (("period", device.period is not None), ("start_offset", False)):
            if name not in form:
                continue
            if not typed[name]:
                if needed:
                    errors[name] = "A number of seconds is needed"
                else:
                    changes[name] = None
                continue
            try:
                changes[name] = float(typed[name])
            except ValueError:
                errors[name] = "A number of seconds is needed"
        if module is not None:
            typed["options"] = forms.read(module.options, form, device.options, may_code)
            changes["options"] = typed["options"]
        if not errors:
            try:
                await run_in_threadpool(lambda: devices.update(device.id, edit_code=may_code, **changes))
            except InvalidOptions as error:
                errors = dict(error.errors)
            except Incomplete as error:
                errors = dict.fromkeys(error.missing, "The device is active and can't run without this")
            except ServiceError as error:
                said = str(error)
                at = "period" if "period" in said else "name" if "name" in said else ""
                if not at:
                    return await device_page(request, login, device, 400, typed, problem=said)
                errors = {at: said}
        if errors:
            # What's wrong with the options together, as the module's own check says it, has no field of its own
            together = errors.pop("options", "")
            problem = f"Not saved: {together}" if together else "Not saved: see what's marked below."
            return await device_page(request, login, device, 400, typed, errors, problem=problem)
        await daemon.reload(device.id)
        return RedirectResponse(f"{base}/{device.id}?saved=1", 303)

    @app.post(base + "/{device_id}/form", response_class=HTMLResponse)
    async def redraw(request: Request, device_id: str) -> Response:
        """The options' fields again, for what's typed so far: an option can show or hide others. Nothing is saved."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        module = registry.find(device.kind, device.module)
        may_code = login.user.may(Permission.EDIT_CODE)
        found = []
        if module is not None:
            values = forms.read(module.options, form, device.options, may_code)
            found = forms.fields(
                module.options,
                values,
                None,
                device.saved_secrets,
                may_code,
                pins=await pins_for(module.options),
                device_id=device.id,
                units=registry.units,
            )
        return site.page(request, "partials/option_fields.html", login, **context(login, fields=found, device=device))

    @app.post(base + "/{device_id}/measurements")
    async def save_measurements(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)

        changes = {
            one.id: {
                "name": _text(form, f"name.{one.id}"),
                "enabled": f"enabled.{one.id}" in form,
                "display_unit": _text(form, f"unit.{one.id}") or None,
            }
            for one in device.measurements
        }
        try:
            # All of them or none: one that's wrong doesn't leave the ones before it changed
            await run_in_threadpool(devices.update_measurements, device.id, changes)
        except ServiceError as error:
            return await device_page(request, login, device, 400, problem=str(error))
        if any(changes[one.id]["enabled"] != one.enabled for one in device.measurements):
            # What's recorded is the daemon's business. A name or the unit it's shown in isn't.
            await daemon.reload(device.id)
        return RedirectResponse(f"{base}/{device.id}?saved=1#measurements", 303)

    @app.post(base + "/{device_id}/active")
    async def set_active(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        try:
            await run_in_threadpool(lambda: devices.update(device.id, enabled=_text(form, "active") == "on"))
        except Incomplete as error:
            missing = dict.fromkeys(error.missing, "Needed before the device can be activated")
            return await device_page(
                request, login, device, 400, errors=missing, problem="Not activated: set what's marked below first."
            )
        except (ServiceError, InvalidOptions) as error:
            return await device_page(request, login, device, 400, problem=f"Not activated. {error}")
        await daemon.reload(device.id)
        back = _text(form, "back")
        return RedirectResponse(back if back in (base, f"{base}/{device.id}") else f"{base}/{device.id}", 303)

    @app.post(base + "/{device_id}/measure", response_class=HTMLResponse)
    async def measure_now(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        problem, measured = "", []
        try:
            values = await daemon.measure(device.id)
        except DaemonDown:
            problem = "The daemon isn't running, so nothing can be measured."
        except DaemonRefused as error:
            problem = str(error)
        else:
            measured = _measured(registry.units, device, values)
        return site.page(request, "partials/measured.html", login, **context(login, problem=problem, measured=measured))

    @app.post(base + "/{device_id}/bus/{option_id}", response_class=HTMLResponse)
    async def bus(request: Request, device_id: str, option_id: str) -> Response:
        """What answers on the I2C bus that's chosen in the form, saved or not."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        module = registry.find(device.kind, device.module)
        options = [one for one in module.options if one["id"] == option_id] if module is not None else []
        if not options or options[0]["type"] != "i2c":
            raise site.refused("There's no such option", 404)
        saved: Any = device.options.get(option_id)
        chosen: Mapping[str, Any] = forms.read(options, form, device.options).get(option_id) or {}
        number, address = chosen.get("bus"), str(chosen.get("address") or "")
        # The bus the device was set up on is followed by what it is, under whatever number
        path = chosen.get("path")
        if not path and isinstance(saved, Mapping) and saved.get("bus") == number:
            path = saved.get("path")
        problem, found = "", None
        if not isinstance(number, int) or number < 0:
            problem = "Choose a bus first."
        else:
            try:
                found = await daemon.bus(number, path)
            except DaemonDown:
                problem = "The daemon isn't running, so nothing can be asked."
            except DaemonRefused as error:
                problem = str(error)
        users = await run_in_threadpool(on_bus, found["bus"]) if found else {}
        more = context(login, problem=problem, found=found, address=address, users=users, device=device)
        return site.page(request, "partials/bus.html", login, **more)

    def on_bus(number: int) -> dict[str, list[DeviceInfo]]:
        """Mycodo's own devices on a bus, by address."""
        users: dict[str, list[DeviceInfo]] = {}
        here = identity(number)
        for one in devices.all():
            module = registry.find(one.kind, one.module)
            for option in module.options if module is not None else []:
                value = one.options.get(option["id"]) if option["type"] == "i2c" else None
                if not isinstance(value, Mapping) or not value.get("address"):
                    continue
                # A device follows its bus by what it is, whatever number it was saved with
                if value["path"] == here if value.get("path") else value.get("bus") == number:
                    users.setdefault(str(value["address"]), []).append(one)
        return users

    @app.get(base + "/{device_id}/delete", response_class=HTMLResponse)
    async def delete_page(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        device = await run_in_threadpool(find, device_id)
        uses = await run_in_threadpool(devices.used_by, device.id)
        return site.page(request, "device_delete.html", login, **context(login, device=device, uses=uses))

    @app.post(base + "/{device_id}/delete")
    async def delete(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        try:
            await run_in_threadpool(devices.delete, device.id, "clear" in form)
        except InUse as error:
            # Something started using it since the page that asked was shown: asked again, with it
            page = site.page(
                request, "device_delete.html", login, status=409, **context(login, device=device, uses=error.uses)
            )
            return page
        await daemon.reload(device.id)
        return RedirectResponse(base, 303)

    # An Output's channels: switched, held, and set up

    def other_channels(device: DeviceInfo) -> list[tuple[str, str]]:
        """Every Output's channels, for "never on together with": ID, and what it's called."""
        return [
            (channel.id, channel_label(other.name, len(other.channels), channel.name, channel.number))
            for other in devices.all("output")
            for channel in other.channels
        ]

    def own_channel(device: DeviceInfo, channel_id: str) -> ChannelInfo:
        found = next((channel for channel in device.channels if channel.id == channel_id), None)
        if found is None:
            raise site.refused("There's no such channel", 404)
        return found

    async def channels_answer(
        request: Request,
        login: LoginInfo,
        device: DeviceInfo,
        problem: str = "",
        note: str = "",
        confirm: Mapping[str, Any] | None = None,
    ) -> Response:
        """After a switch or a hold: the channels again where the page asked for them. A form sent without the
        page's script goes back to the page, so reloading it sends nothing again; the page itself only when
        there's a problem to show, or something to ask.

        :param confirm: an override that something keeps off: asked once more, with why"""
        if not request.headers.get("HX-Request") and not problem and confirm is None:
            return RedirectResponse(f"{base}/{device.id}#channels", 303)
        if request.headers.get("HX-Request"):
            views = await channel_views(device)
            return site.page(
                request,
                "partials/channels.html",
                login,
                **context(login, device=device, channels=views, channel_problem=problem, channel_confirm=confirm),
            )
        return await device_page(
            request, login, device, 409 if problem or confirm else 200, problem=problem, note=note, confirm=confirm
        )

    if kind.key == "output":

        @app.get(base + "/{device_id}/channels", response_class=HTMLResponse)
        async def channels_part(request: Request, device_id: str) -> Response:
            login = await run_in_threadpool(may_see, request)
            device = await run_in_threadpool(find_for_part, device_id)
            if device is None:
                return gone(request, login)
            views = await channel_views(device)
            return site.page(request, "partials/channels.html", login, **context(login, device=device, channels=views))

        @app.post(base + "/{device_id}/channels/{channel_id}/set", response_class=HTMLResponse)
        async def switch(request: Request, device_id: str, channel_id: str) -> Response:
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            own_channel(device, channel_id)
            asked: dict[str, Any] = {"state": _text(form, "state") or None}
            problem = ""
            for name in ("amount", "duration"):
                typed = _text(form, name)
                if typed:
                    try:
                        asked[name] = float(typed)
                    except ValueError:
                        problem = "A duty cycle and a time are numbers"
                    else:
                        if not math.isfinite(asked[name]):
                            problem = "A duty cycle and a time are numbers"
            if not problem:
                try:
                    await daemon.switch(channel_id, by=f"the user {login.user.name}", **asked)
                except DaemonDown:
                    problem = "The daemon isn't running, so nothing can be switched."
                except DaemonRefused as error:
                    problem = str(error)
            return await channels_answer(request, login, device, problem)

        @app.post(base + "/{device_id}/channels/{channel_id}/hold", response_class=HTMLResponse)
        async def hold(request: Request, device_id: str, channel_id: str) -> Response:
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            own_channel(device, channel_id)
            wanted = _text(form, "hold") or None
            problem = ""
            try:
                await daemon.hold(channel_id, wanted, by=f"the user {login.user.name}")
            except DaemonDown:
                problem = "The daemon isn't running, so nothing can be held."
            except DaemonRefused as error:
                problem = str(error)
            return await channels_answer(request, login, device, problem)

        @app.post(base + "/{device_id}/channels/{channel_id}/override", response_class=HTMLResponse)
        async def override(request: Request, device_id: str, channel_id: str) -> Response:
            """A manual override: what it's switched to, and for how long. Ended with ``end``."""
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            own_channel(device, channel_id)
            state, amount, how_long = _text(form, "state"), _text(form, "amount"), _text(form, "for")
            despite = [one for one in form.getlist("despite") if isinstance(one, str)]
            confirm: dict[str, Any] | None = None
            problem = ""
            try:
                if _text(form, "end"):
                    await daemon.give_back(channel_id)
                else:
                    asked: dict[str, Any] = {"state": state or None}
                    if amount and state != "off":
                        asked["amount"] = _number(amount)
                    minutes = _text(form, "minutes")
                    if how_long == "minutes" or (how_long == "hour" and minutes):
                        # Minutes that were typed count, also when the choice beside them wasn't changed
                        asked["duration"] = _number(minutes) * 60
                    elif how_long == "hour":
                        asked["duration"] = 3600.0
                    elif how_long != "given_back":
                        raise ValueError
                    live = (await daemon.channels()).get(channel_id, {})
                    keeping = (live.get("wanted") or {}).get("kept_off_by", [])
                    if state != "off" and any(one["function"] not in despite for one in keeping):
                        confirm = {
                            "channel": channel_id,
                            "keeping": keeping,
                            "form": {"state": state, "amount": amount, "for": how_long} | {"minutes": minutes},
                        }
                    else:
                        await daemon.override(channel_id, by=f"the user {login.user.name}", despite=despite, **asked)
            except ValueError:
                problem = "Say for how long, and give a duty cycle and a time as numbers"
            except DaemonDown:
                problem = "The daemon isn't running, so nothing can be switched."
            except DaemonRefused as error:
                problem = str(error)
            return await channels_answer(request, login, device, problem, confirm=confirm)

        @app.post(base + "/{device_id}/channels/{channel_id}/allow", response_class=HTMLResponse)
        async def allow(request: Request, device_id: str, channel_id: str) -> Response:
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            own_channel(device, channel_id)
            problem = ""
            try:
                await daemon.allow(channel_id)
            except DaemonDown:
                problem = "The daemon isn't running, so nothing can be switched."
            except DaemonRefused as error:
                problem = str(error)
            return await channels_answer(request, login, device, problem)

        @app.post(base + "/{device_id}/channels/{channel_id}/settings", response_class=HTMLResponse)
        async def channel_settings(request: Request, device_id: str, channel_id: str) -> Response:
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            channel = own_channel(device, channel_id)
            settings: dict[str, Any] = {}
            problem = ""
            for name in ("default", "shutdown"):
                typed = _text(form, name)
                if typed == "duty":
                    try:
                        settings[name] = float(_text(form, f"{name}_duty"))
                    except ValueError:
                        problem = "A duty cycle is a number from 0 to 100"
                elif typed:
                    settings[name] = typed
            for name in ("min_on", "min_off", "max_on"):
                typed = _text(form, name)
                try:
                    settings[name] = float(typed) if typed else 0.0
                except ValueError:
                    problem = "A time is a number of seconds"
            after = _text(form, "after_max_on")
            if after == "rest":
                try:
                    settings["after_max_on"] = _number(_text(form, "after_max_on_rest"))
                except ValueError:
                    problem = "The rest after the longest time on is a number of seconds"
            else:
                settings["after_max_on"] = after or None
            if settings.get("max_on") and not after:
                problem = "Choose what happens after the longest time on"
            settings["interlocks"] = []
            for other in form.getlist("interlock"):
                if isinstance(other, str) and other:
                    typed = _text(form, f"interlock_wait_{other}")
                    try:
                        settings["interlocks"].append({"channel": other, "wait": float(typed) if typed else 0.0})
                    except ValueError:
                        problem = "A time is a number of seconds"
            if problem:
                return await device_page(request, login, device, 400, problem=f"Not saved: {problem}")
            try:
                # A form without the name field leaves the name as it is
                named: dict[str, Any] = {"name": _text(form, "name")} if "name" in form else {}
                await run_in_threadpool(lambda: devices.update_channel(channel.id, settings=settings, **named))
            except ServiceError as error:
                return await device_page(request, login, device, 400, problem=f"Not saved: {error}")
            # Taken up as the Output runs: nothing is switched
            await daemon.reload(device.id)
            return RedirectResponse(f"{base}/{device.id}?saved=1#channel-{channel.id}", 303)

    # The parts of those pages that keep themselves up to date

    def find_for_part(device_id: str) -> DeviceInfo | None:
        """A device for a part of a page that shows it. None for one that was deleted since the page was
        shown: the part then says so, where an error wouldn't be put into the page."""
        try:
            return find(device_id)
        except site.refused:
            return None

    def gone(request: Request, login: LoginInfo) -> Response:
        """The part for a device that was deleted since the page was shown. It takes the place of the
        part that asked, so nothing asks again."""
        response = site.page(request, "partials/gone.html", login, as_row=False)
        response.headers["HX-Reswap"] = "outerHTML"
        return response

    @app.get(base + "/{device_id}/row", response_class=HTMLResponse)
    async def row_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find_for_part, device_id)
        if device is None:
            return site.page(request, "partials/gone.html", login, as_row=True)
        return site.page(request, "partials/device_row.html", login, **context(login, row=await row(device)))

    @app.get(base + "/{device_id}/state", response_class=HTMLResponse)
    async def state_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find_for_part, device_id)
        if device is None:
            return gone(request, login)
        return site.page(request, "partials/device_state.html", login, **context(login, row=await row(device)))

    @app.get(base + "/{device_id}/log", response_class=HTMLResponse)
    async def log_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_LOGS)
        device = await run_in_threadpool(find_for_part, device_id)
        if device is None:
            return gone(request, login)
        lines = await daemon.log(device.id)
        return site.page(request, "partials/device_log.html", login, **context(login, lines=lines, device=device))


def _steps(form: FormData) -> int:
    """How many places to move something: up (below 0) or down."""
    try:
        return max(-1000, min(1000, int(_text(form, "by"))))
    except ValueError:
        return 0


def _place_from(form: FormData) -> int | None:
    try:
        return max(0, min(100000, int(_text(form, "to")))) if "to" in form else None
    except ValueError:
        return None


def _number(typed: str) -> float:
    """A number that was typed. Raises ValueError for anything else."""
    number = float(typed)
    if not math.isfinite(number):
        raise ValueError(typed)
    return number


def _text(form: FormData, name: str) -> str:
    typed = form.get(name)
    return typed.strip() if isinstance(typed, str) else ""


def _matches(module: LoadedModule, words: list[str]) -> bool:
    """Whether a module is one a search is for: every word is in its name, its maker or what it's for."""
    declared = module.declaration
    about = " ".join(
        str(part)
        for part in (
            module.name,
            module.id,
            declared.get("manufacturer", ""),
            declared.get("description", ""),
            " ".join(declared.get("interfaces", [])),
            " ".join(str(one.get("kind", "")) for one in declared.get("measurements", [])),
        )
    ).casefold()
    return all(word in about for word in words)


def _unit_name(units: Units, unit: str) -> str:
    try:
        found = units.unit(unit)
    except UnitError:
        return unit
    return f"{found.name} ({found.symbol})" if found.symbol else found.name


def _measured(units: Units, device: DeviceInfo, values: Mapping[str, float]) -> list[tuple[str, str, str]]:
    """What a device just measured, as the module reported it: name, value and unit, by channel."""
    found = []
    for channel, value in sorted(values.items(), key=lambda item: int(item[0])):
        measurement = next((one for one in device.measurements if str(one.channel) == str(channel)), None)
        name, symbol = f"Channel {channel}", ""
        if measurement is not None:
            with contextlib.suppress(UnitError):
                name = measurement.name or units.kind(measurement.kind).name
            with contextlib.suppress(UnitError):
                symbol = units.unit(measurement.source_unit).symbol
        found.append((name, number(float(value)), symbol))
    return found


def plain(value: float) -> str:
    """A number as it goes into a form's field: every digit it has, and no .0 on a whole one."""
    value = float(value)
    return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)


def clock(stamp: str) -> str:
    """A time as a page shows it until its script puts it in the browser's own time: the time of day, in UTC."""
    try:
        return datetime.fromisoformat(stamp).strftime("%H:%M:%S UTC")
    except ValueError:
        return stamp
