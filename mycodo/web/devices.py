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
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from mycodo.db import Permission
from mycodo.registry import InvalidOptions, LoadedModule, Registry
from mycodo.services import DeviceInfo, DeviceService, Incomplete, InUse, LoginInfo, MeasurementInfo, ServiceError
from mycodo.units import UnitError, Units
from mycodo.web import forms
from mycodo.web.daemon import DaemonClient, DaemonDown, DaemonRefused

logger = logging.getLogger("mycodo.web")

# Seconds between the lines that keep an idle stream of events open through nginx
KEEPALIVE = 15.0


@dataclass(frozen=True)
class Kind:
    """A kind of device that has pages."""

    key: str
    # Its pages' address, and what it's called on them: /inputs, "Inputs", "Input"
    path: str
    plural: str
    singular: str


KINDS = (Kind("input", "inputs", "Inputs", "Input"),)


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


def shown_values(units: Units, device: DeviceInfo, latest: Mapping[str, Mapping[str, Any]]) -> list[Value]:
    """Each measurement of a device with its newest value, in the unit it's shown in."""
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
        if point is not None:
            try:
                value.text = number(units.convert(float(point["value"]), measurement.storage_unit, unit))
            except (UnitError, TypeError, ValueError):
                value.text = number(float(point["value"]))
                value.symbol = measurement.storage_unit
            value.time = str(point.get("time", ""))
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
        # nginx passes each line on as it comes, and doesn't keep it for a fuller packet
        headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        return StreamingResponse(_relay(site.daemon, request), media_type="text/event-stream", headers=headers)


async def _relay(daemon: DaemonClient, request: Request) -> AsyncIterator[str]:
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
        while True:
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
            if event.get("type") in ("status", "measurements", "log") and event.get("device"):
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

    async def row(device: DeviceInfo, with_values: bool = True) -> Row:
        module = registry.find(device.kind, device.module)
        if not device.enabled:
            return Row(device, module, "inactive", values=shown_values(registry.units, device, {}))
        status = await daemon.device(device.id)
        latest = await daemon.latest([one.id for one in device.measurements]) if with_values else {}
        values = shown_values(registry.units, device, latest)
        if status is None:
            # Active, and the daemon doesn't know it: the daemon isn't running, or hasn't taken it up yet
            return Row(device, module, "unknown", values=values)
        return Row(device, module, status["state"], status.get("message", ""), status.get("errors", 0), values)

    async def rows(listed: list[DeviceInfo]) -> list[Row]:
        states = await daemon.devices()
        wanted = [one.id for device in listed if device.enabled for one in device.measurements]
        latest = await daemon.latest(wanted)
        found = []
        for device in listed:
            module = registry.find(device.kind, device.module)
            values = shown_values(registry.units, device, latest)
            status = states.get(device.id)
            if not device.enabled:
                found.append(Row(device, module, "inactive", values=values))
            elif status is None:
                found.append(Row(device, module, "unknown", values=values))
            else:
                found.append(
                    Row(device, module, status["state"], status.get("message", ""), status.get("errors", 0), values)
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
        running = await daemon.status() is not None
        found = await rows(listed)
        return site.page(request, "devices.html", login, **context(login, rows=found, daemon_running=running))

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
    ) -> Response:
        """The page, as saved or with what was typed and what's wrong with it."""
        found = await row(device)
        module = found.module
        values = dict(device.options) | dict((typed or {}).get("options", {}))
        option_fields = (
            forms.fields(module.options, values, errors, device.saved_secrets, login.user.may(Permission.EDIT_CODE))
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
                fields=option_fields,
                unit_choices=unit_choices,
                periodic=device.period is not None,
                problem=problem,
                note=note,
                lines=await daemon.log(device.id),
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
                return await device_page(request, login, device, 400, typed, problem=str(error))
        if errors:
            return await device_page(
                request, login, device, 400, typed, errors, problem="Not saved: see what's marked below."
            )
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
            found = forms.fields(module.options, values, None, device.saved_secrets, may_code)
        return site.page(request, "partials/option_fields.html", login, **context(login, fields=found, device=device))

    @app.post(base + "/{device_id}/measurements")
    async def save_measurements(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)

        def change() -> None:
            for one in device.measurements:
                name = _text(form, f"name.{one.id}")
                enabled = f"enabled.{one.id}" in form
                unit = _text(form, f"unit.{one.id}") or None
                if (name, enabled, unit) != (one.name, one.enabled, one.display_unit):
                    devices.update_measurement(one.id, name=name, enabled=enabled, display_unit=unit)

        try:
            await run_in_threadpool(change)
        except ServiceError as error:
            device = await run_in_threadpool(find, device_id)
            return await device_page(request, login, device, 400, problem=str(error))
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

    # The parts of those pages that keep themselves up to date

    @app.get(base + "/{device_id}/row", response_class=HTMLResponse)
    async def row_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find, device_id)
        return site.page(request, "partials/device_row.html", login, **context(login, row=await row(device)))

    @app.get(base + "/{device_id}/state", response_class=HTMLResponse)
    async def state_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find, device_id)
        return site.page(request, "partials/device_state.html", login, **context(login, row=await row(device)))

    @app.get(base + "/{device_id}/log", response_class=HTMLResponse)
    async def log_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find, device_id)
        lines = await daemon.log(device.id)
        return site.page(request, "partials/device_log.html", login, **context(login, lines=lines, device=device))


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


def clock(stamp: str) -> str:
    """A time as a page shows it until its script puts it in the browser's own time: the time of day, in UTC."""
    try:
        return datetime.fromisoformat(stamp).strftime("%H:%M:%S UTC")
    except ValueError:
        return stamp
