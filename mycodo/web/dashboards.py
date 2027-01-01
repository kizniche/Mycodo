"""The pages for dashboards: one to look at, changing its widgets, and the list that says which there are.

Looking and changing are apart. Without Edit a dashboard is only looked at, by anyone whose role may see
measurements. With it the widgets are moved and resized (dashboard.js, on a wide screen), and each has its own
page for its settings, whose form is drawn from what its kind declares (see ``mycodo.widgets``).

A widget's values keep themselves up to date like the parts of the other pages. A graph asks for its values as
JSON and draws them itself.
"""

import json
import logging
import secrets
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from mycodo.db import Permission
from mycodo.measurements import MeasurementStore, StoreError
from mycodo.registry import InvalidOptions
from mycodo.registry.commands import offered
from mycodo.services import DashboardInfo, DashboardService, DeviceInfo, LoginInfo, NotFound, ServiceError, WidgetInfo
from mycodo.services.dashboards import PHONE_HEIGHTS, ROW_HEIGHTS
from mycodo.services.methods import MethodInfo
from mycodo.services.places import RunNow
from mycodo.units import Units
from mycodo.web import forms, graphs, operate, programs
from mycodo.web.devices import Site, device_picks, ways
from mycodo.web.histories import Histories
from mycodo.web.operate import text as _text
from mycodo.web.trends import Trends
from mycodo.web.widget_views import ShownWidget, Views, chosen, nameless
from mycodo.widgets import COLUMNS, SPAN_MOST, WIDGETS, span_of

logger = logging.getLogger("mycodo.web")
PATH = "/dashboards"
# What all graphs of a dashboard can be made to show at once, in seconds
SPANS = [
    (3600, "The last hour"),
    (6 * 3600, "The last 6 hours"),
    (12 * 3600, "The last 12 hours"),
    (86400, "The last 24 hours"),
    (3 * 86400, "The last 3 days"),
    (7 * 86400, "The last 7 days"),
    (30 * 86400, "The last 30 days"),
    (90 * 86400, "The last 90 days"),
    (365 * 86400, "The last year"),
]
# Widgets that were removed can be put back while the web server runs: the newest this many
UNDONE_KEPT = 50
# How wide a graph is taken to be: what a browser says, within reason
WIDTH_LEAST, WIDTH_MOST, WIDTH = 50, 8000, 1000
# The lists of a widget's settings that have an empty box to fill in from the start
READY = ("lines", "values", "lights", "things")
# The commands that a kind of widget has buttons for
COMMANDS = {
    "pid": ("hold", "pause", "resume", "set_setpoint", "by_hand", "more_time", "start_time_over"),
    "program": ("freeze", "stop", "resume", "previous_step", "next_step", "more_time"),
    "to_do": ("done",),
}
NO_STORE = "InfluxDB isn't set up, so there are no past values to show."


def look(info: WidgetInfo) -> dict[str, Any]:
    """What a graph's script needs of its settings, beside the values."""
    names = ("legend", "buttons", "slider", "axis_size", "axis_titles", "title_font", "legend_size")
    return {"name": info.name, "title": bool(info.options.get("show_title", True)), "span": span_of(info.options)} | {
        name: info.options.get(name) for name in names
    }


async def values_of(
    store: MeasurementStore,
    units: Units,
    known: Mapping[str, graphs.Measured],
    info: WidgetInfo,
    start: float | None,
    end: float | None,
    span: float | None,
    width: int,
) -> dict[str, Any]:
    """A graph's values: from ``start`` to ``end`` (seconds since 1970), or up to now for as long as it's set to, or
    for ``span`` seconds. Raises NotATime and StoreError."""
    now = datetime.now(UTC)
    try:
        until = now if end is None else datetime.fromtimestamp(end, UTC)
        length = min(span or span_of(info.options), SPAN_MOST)
        since = datetime.fromtimestamp(until.timestamp() - length if start is None else start, UTC)
    except (OverflowError, OSError, ValueError):
        raise graphs.NotATime from None
    width = min(WIDTH_MOST, max(WIDTH_LEAST, width))
    found = await graphs.graph(store, units, known, info.options, since, until, width, now)
    return found


def add_pages(
    app: FastAPI, site: Site, dashboards: DashboardService, past_values: Callable[[], MeasurementStore | None]
) -> None:
    units = site.registry.units
    # What can be undone: a widget that was removed, and what a phone showed of a dashboard before it was automatic
    undone: OrderedDict[str, WidgetInfo | DashboardInfo] = OrderedDict()
    looked_back = Histories()
    small_drawings = Trends()

    def undoable(was: WidgetInfo | DashboardInfo) -> str:
        token = secrets.token_urlsafe(12)
        undone[token] = was
        while len(undone) > UNDONE_KEPT:
            undone.popitem(last=False)
        return token

    def editing(dashboard_id: str, form: Mapping[str, Any], more: str = "") -> Response:
        """Back to a dashboard that's being edited, in the view the form came from."""
        view = "phone" if form.get("edit") == "phone" else "1"
        return RedirectResponse(f"{PATH}/{dashboard_id}?edit={view}{more}", 303)

    def looks(request: Request) -> LoginInfo:
        return site.logged_in(request, Permission.VIEW_STATS)

    def edits(request: Request) -> LoginInfo:
        # What's on them is shown while they're changed
        looks(request)
        return site.logged_in(request, Permission.EDIT_SETTINGS)

    async def sent(request: Request) -> tuple[LoginInfo, FormData]:
        """A form of someone who may change dashboards."""
        login = await run_in_threadpool(edits, request)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        return login, form

    def find(dashboard_id: str) -> DashboardInfo:
        try:
            return dashboards.get(dashboard_id)
        except NotFound:
            raise site.refused("There's no such dashboard. It may have been deleted", 404) from None

    def find_widget(widget_id: str) -> WidgetInfo:
        try:
            return dashboards.widget(widget_id)
        except NotFound:
            raise site.refused("There's no such widget. It may have been removed", 404) from None

    def known() -> dict[str, graphs.Measured]:
        return graphs.measured_by_id(site.devices.all())

    async def shown(login: LoginInfo, widgets: Sequence[WidgetInfo]) -> list[ShownWidget]:
        views = await views_of(login)
        await views.ask(site.daemon, widgets)
        return [views.show(one) for one in widgets]

    async def views_of(login: LoginInfo) -> Views:
        devices = await run_in_threadpool(site.devices.all)
        names = login.user.may(Permission.VIEW_SETTINGS)
        return Views(site.registry, devices, site.methods, site.places, names=names)

    def context(login: LoginInfo, **more: Any) -> dict[str, Any]:
        user = login.user
        may = {"may_edit": user.may(Permission.EDIT_SETTINGS), "may_run": user.may(Permission.EDIT_CONTROLLERS)}
        # A widget leads to its device's page for those who may open that
        may["may_open"] = user.may(Permission.VIEW_SETTINGS)
        may["may_blueprints"] = may["may_open"] and may["may_edit"]
        return {"active": "dashboards", "path": PATH} | may | more

    # The list of them

    @app.get(PATH, response_class=HTMLResponse)
    async def first(request: Request) -> Response:
        """The dashboard that opens for this user, or the first."""
        login = await run_in_threadpool(looks, request)
        listed = await run_in_threadpool(dashboards.all)
        ids = [one.id for one in listed]
        for one in ids:
            if one == login.user.landing_page:
                return RedirectResponse(f"{PATH}/{one}", 303)
        if ids:
            return RedirectResponse(f"{PATH}/{ids[0]}", 303)
        return site.page(request, "dashboards.html", login, **context(login, dashboards=[], ways={}))

    async def list_page(request: Request, login: LoginInfo, status: int = 200, **more: Any) -> Response:
        listed = await run_in_threadpool(dashboards.all)
        found = {"dashboards": listed, "ways": ways([one.id for one in listed]), "note": "", "problem": "", "typed": ""}
        return site.page(request, "dashboards.html", login, status=status, **context(login, **found | more))

    @app.get(PATH + "/manage", response_class=HTMLResponse)
    async def manage(request: Request, deleted: str = "") -> Response:
        login = await run_in_threadpool(edits, request)
        return await list_page(request, login, note="The dashboard was deleted." if deleted else "")

    @app.post(PATH + "/new", response_class=HTMLResponse)
    async def add(request: Request) -> Response:
        login, form = await sent(request)
        name = _text(form, "name")
        try:
            made = await run_in_threadpool(dashboards.add, name)
        except ServiceError as error:
            return await list_page(request, login, 400, problem=f"Not added. {error}", typed=name)
        return RedirectResponse(f"{PATH}/{made.id}?edit=1", 303)

    @app.post(PATH + "/{dashboard_id}/rename", response_class=HTMLResponse)
    async def rename(request: Request, dashboard_id: str) -> Response:
        login, form = await sent(request)
        await run_in_threadpool(find, dashboard_id)
        try:
            await run_in_threadpool(lambda: dashboards.update(dashboard_id, name=_text(form, "name")))
        except ServiceError as error:
            return await list_page(request, login, 400, problem=f"Not renamed. {error}")
        return RedirectResponse(f"{PATH}/manage", 303)

    @app.post(PATH + "/{dashboard_id}/copy", response_class=HTMLResponse)
    async def copy(request: Request, dashboard_id: str) -> Response:
        login, _ = await sent(request)
        await run_in_threadpool(find, dashboard_id)
        try:
            await run_in_threadpool(dashboards.copy, dashboard_id)
        except ServiceError as error:
            return await list_page(request, login, 400, problem=f"Not copied. {error}")
        return RedirectResponse(f"{PATH}/manage", 303)

    @app.post(PATH + "/{dashboard_id}/move", response_class=HTMLResponse)
    async def move(request: Request, dashboard_id: str) -> Response:
        _, form = await sent(request)
        await run_in_threadpool(find, dashboard_id)
        await run_in_threadpool(dashboards.move, dashboard_id, _text(form, "after") or None)
        return RedirectResponse(f"{PATH}/manage", 303)

    @app.get(PATH + "/{dashboard_id}/delete", response_class=HTMLResponse)
    async def delete_page(request: Request, dashboard_id: str) -> Response:
        login = await run_in_threadpool(edits, request)
        info = await run_in_threadpool(find, dashboard_id)
        return site.page(request, "dashboard_delete.html", login, **context(login, dashboard=info))

    @app.post(PATH + "/{dashboard_id}/delete", response_class=HTMLResponse)
    async def delete(request: Request, dashboard_id: str) -> Response:
        await sent(request)
        await run_in_threadpool(find, dashboard_id)
        await run_in_threadpool(dashboards.delete, dashboard_id)
        return RedirectResponse(f"{PATH}/manage?deleted=1", 303)

    # A widget

    async def widget_page(
        request: Request,
        login: LoginInfo,
        info: WidgetInfo,
        status: int = 200,
        typed: Mapping[str, Any] | None = None,
        errors: Mapping[str, str] | None = None,
        view: str = "1",
        **more: Any,
    ) -> Response:
        kind, typed, errors = WIDGETS.get(info.kind), typed or {}, errors or {}
        dashboard = await run_in_threadpool(find, info.dashboard_id)
        found = []
        if kind is not None:
            options = typed.get("options", info.options)
            picks = await run_in_threadpool(picks_of)
            found = forms.fields(
                kind.options, options, errors, units=units, picks=picks, saved=info.options, ready=READY
            )
        details = {
            "widget": info,
            "kind": kind,
            "dashboard": dashboard,
            "fields": found,
            "errors": errors,
            "typed": typed,
            "place": typed.get("place") or [info.x + 1, info.y + 1, info.width, info.height],
            "phone": typed.get("phone") or {"height": info.phone_height or "", "hidden": info.phone_hidden},
            "phone_heights": PHONE_HEIGHTS,
            "view": view,
            "columns": COLUMNS,
            "form_at": f"{PATH}/widgets/{info.id}",
            "note": "",
            "problem": "",
        }
        return site.page(request, "widget.html", login, status=status, **context(login, **details | more))

    def picks_of() -> forms.Picks:
        return device_picks(units, site.devices.all())

    @app.get(PATH + "/widgets/{widget_id}", response_class=HTMLResponse)
    async def widget_settings(request: Request, widget_id: str, added: str = "", edit: str = "") -> Response:
        login = await run_in_threadpool(edits, request)
        info = await run_in_threadpool(find_widget, widget_id)
        note = "Added. Set it up here and save it." if added else ""
        return await widget_page(request, login, info, view="phone" if edit == "phone" else "1", note=note)

    @app.post(PATH + "/widgets/{widget_id}", response_class=HTMLResponse)
    async def save_widget(request: Request, widget_id: str) -> Response:
        login, form = await sent(request)
        info = await run_in_threadpool(find_widget, widget_id)
        kind = WIDGETS.get(info.kind)
        typed: dict[str, Any] = {"name": _text(form, "name")}
        errors: dict[str, str] = {}
        if kind is not None:
            picks = await run_in_threadpool(picks_of)
            typed["options"] = forms.read(
                kind.options, form, info.options, units=units, measured=picks.measured, wrong=errors
            )
        # Counted from 1 on the page
        place = [_text(form, name) for name in ("x", "y", "width", "height")]
        if any(place):
            typed["place"] = place
        # Not on a form that was made without it: nothing says that it's shown then
        if _text(form, "phone"):
            typed["phone"] = {"height": _text(form, "phone_height"), "hidden": bool(_text(form, "phone_hidden"))}
        problem = ""
        if not errors:

            def save() -> None:
                given: dict[str, Any] = {"name": typed["name"]}
                if any(place):
                    if not all(one.isascii() and one.isdigit() and len(one) < 6 for one in place):
                        raise ServiceError("Its place and size are whole numbers, 1 or more")
                    x, y, width, height = (int(one) for one in place)
                    given["place"] = (x - 1, y - 1, width, height)
                if "phone" in typed:
                    high = typed["phone"]["height"]
                    if high and not (high.isascii() and high.isdigit() and len(high) < 6):
                        raise ServiceError("Its height on a phone is a whole number of pixels")
                    given |= {"phone_height": int(high) if high else None, "phone_hidden": typed["phone"]["hidden"]}
                if "options" in typed:
                    given["options"] = typed["options"]
                dashboards.update_widget(info.id, **given)

            try:
                await run_in_threadpool(save)
            except InvalidOptions as error:
                errors = dict(error.errors)
            except ServiceError as error:
                problem = f"Not saved. {error}"
        if errors or problem:
            problem = problem or "Not saved: see what's marked below."
            view = "phone" if form.get("edit") == "phone" else "1"
            return await widget_page(request, login, info, 400, typed, errors, view, problem=problem)
        return editing(info.dashboard_id, form, f"#w-{info.id}")

    @app.post(PATH + "/widgets/{widget_id}/form", response_class=HTMLResponse)
    async def redraw(request: Request, widget_id: str) -> Response:
        """The fields again, for what's typed so far: an option can show or hide others. Nothing is saved."""
        login, form = await sent(request)
        info = await run_in_threadpool(find_widget, widget_id)
        kind, found = WIDGETS.get(info.kind), []
        if kind is not None:
            picks = await run_in_threadpool(picks_of)
            values = forms.read(kind.options, form, info.options, units=units, measured=picks.measured)
            found = forms.fields(
                kind.options, values, units=units, picks=picks, saved=info.options, form=form, ready=READY
            )
        more = context(login, fields=found, form_at=f"{PATH}/widgets/{info.id}")
        return site.page(request, "partials/option_fields.html", login, **more)

    @app.post(PATH + "/widgets/{widget_id}/copy", response_class=HTMLResponse)
    async def copy_widget(request: Request, widget_id: str) -> Response:
        _, form = await sent(request)
        info = await run_in_threadpool(find_widget, widget_id)
        try:
            made = await run_in_threadpool(dashboards.copy_widget, info.id)
        except ServiceError as error:
            raise site.refused(f"Not copied. {error}", 400) from None
        return editing(info.dashboard_id, form, f"#w-{made.id}")

    @app.post(PATH + "/widgets/{widget_id}/remove", response_class=HTMLResponse)
    async def remove_widget(request: Request, widget_id: str) -> Response:
        _, form = await sent(request)
        await run_in_threadpool(find_widget, widget_id)
        was = await run_in_threadpool(dashboards.delete_widget, widget_id)
        return editing(was.dashboard_id, form, f"&undo={undoable(was)}")

    @app.post(PATH + "/{dashboard_id}/restore", response_class=HTMLResponse)
    async def restore(request: Request, dashboard_id: str) -> Response:
        """A removed widget back in its place, or the order a phone had."""
        _, form = await sent(request)
        info = await run_in_threadpool(find, dashboard_id)
        token = _text(form, "undo")
        was = undone.get(token)
        if isinstance(was, DashboardInfo) and was.id == info.id:
            await run_in_threadpool(dashboards.put_back_phone, was)
            undone.pop(token, None)
            return editing(info.id, form)
        if not isinstance(was, WidgetInfo) or was.dashboard_id != info.id:
            raise site.refused("It can't be put back any more: Mycodo was restarted since, or it's back already", 410)
        try:
            made = await run_in_threadpool(dashboards.put_back, was)
        except (InvalidOptions, ServiceError) as error:
            raise site.refused(f"It can't be put back: {error}", 400) from None
        undone.pop(token, None)
        return editing(info.id, form, f"#w-{made.id}")

    @app.get(PATH + "/widgets/{widget_id}/part", response_class=HTMLResponse)
    async def widget_part(request: Request, widget_id: str) -> Response:
        """What a widget shows, asked for again when one of its devices has news."""
        login = await run_in_threadpool(looks, request)
        info = await run_in_threadpool(find_widget, widget_id)
        problem = ""
        if info.kind == "history":
            found, problem = await with_history(login, info)
        elif info.kind == "pid":
            found = await with_trend(login, info, past_values())
        else:
            (found,) = await shown(login, [info])
        return site.page(
            request, "partials/widget_values.html", login, **context(login, one=found, widget_problem=problem)
        )

    async def with_trend(login: LoginInfo, info: WidgetInfo, store: MeasurementStore | None) -> ShownWidget:
        """A Control widget with its small drawing. A dashboard opens without, as an On/Off History does. Without past
        values there's none, and all the rest is as it is."""
        views = await views_of(login)
        await views.ask(site.daemon, [info])
        try:
            await views.look_at_trend(info, store, small_drawings)
        except StoreError as error:
            logger.warning("A Control widget has no drawing: %s", error)
        except Exception:
            # Its buttons switch things off: they're there whatever becomes of the drawing
            logger.exception("The drawing of a Control widget failed")
        return views.show(info)

    async def with_history(login: LoginInfo, info: WidgetInfo) -> tuple[ShownWidget, str]:
        """An On/Off History with what it says, or with why it can't. A dashboard opens without, as reading a month of
        values can take a while: the widget asks for itself then."""
        views, store = await views_of(login), past_values()
        problem = "" if store is not None else NO_STORE
        if store is not None:
            try:
                await views.ask(site.daemon, [info])
                await views.look_back(info, store, looked_back, datetime.now(UTC))
            except StoreError as error:
                logger.warning("An On/Off History has no values: %s", error)
                problem = "InfluxDB didn't give the values."
        return views.show(info), problem

    # What a widget switches, sent by the buttons on it. It's done to what the widget shows and to nothing else, and
    # answered with the widget as it is then.

    async def operated(request: Request, widget_id: str, kind: str) -> tuple[LoginInfo, FormData, WidgetInfo]:
        """A form of someone who may switch, on a widget of a kind."""

        def allowed() -> LoginInfo:
            looks(request)
            return site.logged_in(request, Permission.EDIT_CONTROLLERS)

        login = await run_in_threadpool(allowed)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        info = await run_in_threadpool(find_widget, widget_id)
        if info.kind not in kind.split():
            raise site.refused("This widget has no such button", 404)
        return login, form, info

    async def device_of(info: WidgetInfo) -> DeviceInfo:
        """The device whose widget it is. What isn't there any more is answered with a refusal."""
        try:
            return await run_in_threadpool(site.devices.get, chosen(info.options, "device"))
        except ServiceError:
            raise site.refused("The device of this widget isn't there any more", 404) from None

    async def answer(
        request: Request,
        login: LoginInfo,
        info: WidgetInfo,
        problem: str = "",
        confirm: Mapping[str, Any] | None = None,
    ) -> Response:
        if not login.user.may(Permission.VIEW_SETTINGS):
            problem = nameless(problem)
        if not request.headers.get("HX-Request"):
            # Without the page's script
            if problem or confirm:
                raise site.refused(problem or "Something keeps it off: switch it on its Output's page", 409)
            return RedirectResponse(f"{PATH}/{info.dashboard_id}", 303)
        # The drawing as it was read last: an answer doesn't wait for another one
        found = await with_trend(login, info, None) if info.kind == "pid" else (await shown(login, [info]))[0]
        more = context(login, one=found, widget_problem=problem, channel_confirm=confirm)
        return site.page(request, "partials/widget_values.html", login, **more)

    @app.post(PATH + "/widgets/{widget_id}/channel/{what}", response_class=HTMLResponse)
    async def operate_channel(request: Request, widget_id: str, what: str) -> Response:
        login, form, info = await operated(request, widget_id, "output")
        channel, by, confirm = chosen(info.options, "channel"), f"the user {login.user.name}", None
        if not channel:
            raise site.refused("The Output of this widget isn't there any more", 404)
        if what == "set":
            problem = await operate.switch(site.daemon, channel, form, by)
        elif what == "hold":
            problem = await operate.hold(site.daemon, channel, form, by)
        elif what == "override":
            problem, confirm = await operate.override(site.daemon, channel, form, by)
        elif what == "allow":
            problem = await operate.allow(site.daemon, channel)
        else:
            raise site.refused("This widget has no such button", 404)
        return await answer(request, login, info, problem, confirm)

    @app.post(PATH + "/widgets/{widget_id}/active", response_class=HTMLResponse)
    async def operate_active(request: Request, widget_id: str) -> Response:
        login, form, info = await operated(request, widget_id, "device pid program")
        device = await device_of(info)
        problem, missing = await operate.activate(site.daemon, site.devices, device.id, _text(form, "active") == "on")
        if missing:
            problem = "Not activated: something isn't set yet that it needs. Set it on its own page first."
        return await answer(request, login, info, problem)

    @app.post(PATH + "/widgets/{widget_id}/command/{command_id}", response_class=HTMLResponse)
    async def operate_command(request: Request, widget_id: str, command_id: str) -> Response:
        login, form, info = await operated(request, widget_id, " ".join(COMMANDS))
        device = await device_of(info)
        module = site.registry.find(device.kind, device.module)
        command = next((one for one in offered(module, device.options) if one["id"] == command_id), None)
        if command is None or command_id not in COMMANDS[info.kind]:
            raise site.refused("This widget has no such button", 404)
        measured = (await run_in_threadpool(picks_of)).measured
        problem, _, wrong = await operate.command(
            site.daemon, units, device.id, device.options, command, form, measured, f"the user {login.user.name}"
        )
        why = " ".join(f"{name}: {text}." for name, text in wrong.items())
        return await answer(request, login, info, f"{problem} {why}".strip())

    @app.post(PATH + "/widgets/{widget_id}/set", response_class=HTMLResponse)
    async def operate_values(request: Request, widget_id: str) -> Response:
        """The program's values in the step a run is in, as a user wants them."""
        login, form, info = await operated(request, widget_id, "program")
        if not info.options.get("set_values", True):
            raise site.refused("This widget has no such button", 404)
        device = await device_of(info)
        methods = await run_in_threadpool(site.methods.all)
        program = next((one for one in methods if one.id == chosen(device.options, "method", "program")), None)
        if program is None or not device.enabled:
            raise site.refused("It has no program that runs", 409)
        by = f"the user {login.user.name}"
        problem = await programs.set_by_form(site.daemon, units, program, device.id, form, by)
        return await answer(request, login, info, problem)

    @app.post(PATH + "/widgets/{widget_id}/begin", response_class=HTMLResponse)
    async def operate_begin(request: Request, widget_id: str) -> Response:
        login, form, info = await operated(request, widget_id, "program")
        if not info.options.get("pick_program", True):
            raise site.refused("This widget has no such button", 404)
        device, by = await device_of(info), f"the user {login.user.name}"
        problem = await operate.begin(site.daemon, site.devices, device, _text(form, "program"), by)
        return await answer(request, login, info, problem)

    @app.get(PATH + "/widgets/{widget_id}/values")
    async def widget_values(
        request: Request,
        widget_id: str,
        start: float | None = None,
        end: float | None = None,
        span: float | None = None,
        width: int = WIDTH,
    ) -> Response:
        """What a graph draws. With what's wrong in place of it, for the graph to say."""
        await run_in_threadpool(looks, request)
        info = await run_in_threadpool(find_widget, widget_id)
        store = past_values()
        if info.kind == "program":
            return await program_values(info, store, start, end, width)
        if store is None:
            return JSONResponse({"problem": NO_STORE, "look": look(info)}, 503)
        measured = await run_in_threadpool(known)
        try:
            found = await values_of(store, units, measured, info, start, end, span, width)
        except graphs.NotATime:
            return JSONResponse({"problem": graphs.NOT_A_TIME, "look": look(info)}, 400)
        except StoreError as error:
            logger.warning("A graph has no values: %s", error)
            return JSONResponse({"problem": "InfluxDB didn't give the values.", "look": look(info)}, 503)
        return JSONResponse(found | {"look": look(info)})

    async def program_values(
        info: WidgetInfo, store: MeasurementStore | None, start: float | None, end: float | None, width: int
    ) -> Response:
        """What a Program widget draws. Without past values it draws what's to come, and says why."""
        run_id, kept = chosen(info.options, "device"), await site.daemon.runs()

        def read() -> tuple[DeviceInfo, RunNow, MethodInfo] | None:
            run = site.places.run_now(run_id, kept.get(run_id))
            method = next((one for one in site.methods.all() if run is not None and one.id == run.program.id), None)
            return (site.devices.get(run_id), run, method) if run is not None and method is not None else None

        try:
            found = await run_in_threadpool(read)
        except ServiceError:
            found = None
        if found is None:
            return JSONResponse({"problem": "It has no program that can be drawn.", "look": look(info)}, 409)
        measured, asked, why = await run_in_threadpool(known), None, NO_STORE if store is None else ""
        width = min(WIDTH_MOST, max(WIDTH_LEAST, width))
        try:
            if start is not None and end is not None:
                asked = (datetime.fromtimestamp(start, UTC), datetime.fromtimestamp(end, UTC))
            drawn = await programs.drawn(store, units, measured, *found, info.options, asked, width, why)
        except (graphs.NotATime, OverflowError, OSError, ValueError):
            return JSONResponse({"problem": graphs.NOT_A_TIME, "look": look(info)}, 400)
        return JSONResponse(drawn | {"look": look(info)})

    # A dashboard

    @app.get(PATH + "/{dashboard_id}", response_class=HTMLResponse)
    async def dashboard_page(request: Request, dashboard_id: str, edit: str = "", full: str = "") -> Response:
        login = await run_in_threadpool(edits if edit else looks, request)
        info = await run_in_threadpool(find, dashboard_id)
        widgets = await shown(login, info.widgets)
        token = request.query_params.get("undo", "") if edit else ""
        was = undone.get(token)
        removed = ""
        if isinstance(was, WidgetInfo) and was.dashboard_id == info.id:
            removed = was.name or (WIDGETS[was.kind].name if was.kind in WIDGETS else was.kind)
        may_undo = bool(removed) or (isinstance(was, DashboardInfo) and was.id == info.id)
        details = {
            "dashboard": info,
            "dashboards": await run_in_threadpool(dashboards.all),
            "widgets": widgets,
            "editing": bool(edit),
            "full": bool(full) and not edit,
            "graphs": any(one.info.kind in ("graph", "program") for one in widgets),
            "spans_graphs": any(one.info.kind == "graph" for one in widgets),
            "spans": SPANS,
            "columns": COLUMNS,
            "row_heights": ROW_HEIGHTS,
            "phone_view": edit == "phone",
            "phone_at": {one: place for place, one in enumerate(info.phone_order)},
            "phone_heights": PHONE_HEIGHTS,
            "undo": token if may_undo else "",
            "removed": removed,
        }
        return site.page(request, "dashboard.html", login, **context(login, **details))

    @app.post(PATH + "/{dashboard_id}/rows", response_class=HTMLResponse)
    async def set_rows(request: Request, dashboard_id: str) -> Response:
        _, form = await sent(request)
        info = await run_in_threadpool(find, dashboard_id)
        typed = _text(form, "row_height")
        try:
            height = int(typed)
        except ValueError:
            raise site.refused("The height of a row is a whole number of pixels", 400) from None
        try:
            await run_in_threadpool(lambda: dashboards.update(info.id, row_height=height))
        except ServiceError as error:
            raise site.refused(f"Not saved. {error}", 400) from None
        return RedirectResponse(f"{PATH}/{info.id}?edit=1", 303)

    def on_phone(info: DashboardInfo) -> Response:
        """The order a phone has now, which follows the grid as long as it has none of its own."""
        return JSONResponse({"order": info.phone_order, "own": info.phone_own})

    @app.post(PATH + "/{dashboard_id}/places")
    async def set_places(request: Request, dashboard_id: str) -> Response:
        """Where the widgets are, as they were just dragged: sent by the page's script. Answers with a phone's order."""
        login = await run_in_threadpool(edits, request)
        site.checked(request, login, "")
        try:
            places = json.loads(await request.body())
            wanted = {str(one): [int(number) for number in place] for one, place in places.items()}
        except (ValueError, TypeError, AttributeError, OverflowError):
            return JSONResponse({"problem": "That isn't a place for each widget"}, 400)
        await run_in_threadpool(find, dashboard_id)
        try:
            info = await run_in_threadpool(dashboards.arrange, dashboard_id, wanted)
        except ServiceError as error:
            raise site.refused(f"Not saved. {error}", 400) from None
        return on_phone(info)

    @app.post(PATH + "/{dashboard_id}/phone")
    async def set_phone(request: Request, dashboard_id: str) -> Response:
        """What a phone shows, as it was just changed: sent by the page's script. Answers with the order there."""
        login = await run_in_threadpool(edits, request)
        site.checked(request, login, "")
        try:
            given: dict[str, Any] = {}
            changes = json.loads(await request.body())
            if not isinstance(changes, dict):
                raise TypeError
            if "order" in changes:
                given["order"] = [str(one) for one in changes["order"]]
            if "hidden" in changes:
                given["hidden"] = {str(one): bool(hidden) for one, hidden in changes["hidden"].items()}
            if "heights" in changes:
                heights = changes["heights"].items()
                given["heights"] = {str(one): None if high is None else int(high) for one, high in heights}
        except (ValueError, TypeError, AttributeError, OverflowError):
            return JSONResponse({"problem": "That isn't an order, or a height for each widget"}, 400)
        await run_in_threadpool(find, dashboard_id)
        try:
            info = await run_in_threadpool(lambda: dashboards.arrange_phone(dashboard_id, **given))
        except ServiceError as error:
            raise site.refused(f"Not saved. {error}", 400) from None
        return on_phone(info)

    @app.post(PATH + "/{dashboard_id}/phone/automatic", response_class=HTMLResponse)
    async def phone_automatic(request: Request, dashboard_id: str) -> Response:
        _, form = await sent(request)
        info = await run_in_threadpool(find, dashboard_id)
        was = await run_in_threadpool(dashboards.phone_automatic, info.id)
        return editing(info.id, form, f"&undo={undoable(was)}")

    @app.get(PATH + "/{dashboard_id}/add", response_class=HTMLResponse)
    async def add_widget_page(request: Request, dashboard_id: str, edit: str = "") -> Response:
        login = await run_in_threadpool(edits, request)
        info = await run_in_threadpool(find, dashboard_id)
        return site.page(
            request,
            "widget_add.html",
            login,
            **context(login, dashboard=info, kinds=list(WIDGETS.values()), view="phone" if edit == "phone" else "1"),
        )

    @app.post(PATH + "/{dashboard_id}/add", response_class=HTMLResponse)
    async def add_widget(request: Request, dashboard_id: str) -> Response:
        _, form = await sent(request)
        await run_in_threadpool(find, dashboard_id)
        try:
            made = await run_in_threadpool(dashboards.add_widget, dashboard_id, _text(form, "kind"))
        except ServiceError as error:
            raise site.refused(f"Not added. {error}", 400) from None
        view = "&edit=phone" if form.get("edit") == "phone" else ""
        return RedirectResponse(f"{PATH}/widgets/{made.id}?added=1{view}", 303)
