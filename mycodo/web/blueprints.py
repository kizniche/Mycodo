"""The pages for Blueprints: choosing one, answering its questions, looking over and trying what it adds, adding it,
and what was set up with one.

The answers are kept on the server as a draft (see ``mycodo.services.setups``), so every step is a page of its own
that can be left and come back to. Nothing is there until "Add" on the last one.
"""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from mycodo.db import DeviceKind, Permission
from mycodo.module.program import RUN_MODULE, programs_of
from mycodo.registry import options as option_tools
from mycodo.registry.blueprints import BEFORE_TRYING, EQUIPMENT, Blueprint
from mycodo.services import DeviceInfo, LoginInfo, NotFound, ServiceError
from mycodo.services.devices import STATE_MEASUREMENTS, Use
from mycodo.services.setups import (
    ADD,
    OUT,
    THERE,
    USE,
    Plan,
    Planned,
    PlannedDashboard,
    PlannedMethod,
    SetupInfo,
    SetupService,
)
from mycodo.units import UnitError, Units
from mycodo.units.automatic import automatic, number, written
from mycodo.web import forms, operate
from mycodo.web.daemon import DaemonDown, DaemonRefused
from mycodo.web.devices import KINDS, Site, device_picks, look_on_bus
from mycodo.web.devices import _kind_name as kind_name
from mycodo.web.methods import (
    StepInWords,
    label_of,
    method_picks,
    others_picks,
    steps_in_words,
    summary_of,
    value_picks,
)
from mycodo.web.operate import text as _text
from mycodo.widgets import WIDGETS

PATH = "/blueprints"
SETUPS = PATH + "/setups"
# What the list of a question for equipment sends for a new device, before its module and channel
NEW = "new:"
# And for another of what a new device has that's chosen for another question: that question and its channel
WITH = "with:"
# Without a script, seconds after which no other Input is tried in the same request: a web server in front gives one
# up after a minute, and a single try can take most of that
AT_ONCE = 4.0
# For how many seconds an output is switched on to see what it is, at first and at most
TRY_FOR, TRY_MOST = 5, 60
_NAMES = {one.key: one.singular for one in KINDS} | {"action": "Action"}
_PATHS = {one.key: one.path for one in KINDS}


@dataclass
class DeviceView:
    """One device of a plan, as its row shows it."""

    one: Planned
    kind: str
    # Its page, for one that's there
    href: str
    # What it measured when it was tried, each with its name and unit
    values: list[tuple[str, str, str]] = field(default_factory=list)
    # "now" while it's tried, "waiting" while one before it is
    trying: str = ""


@dataclass(frozen=True)
class OutputView:
    """One of the outputs of a setup, to be tried."""

    question: str
    label: str
    called: str
    href: str
    type: str
    # What to see to before it's switched on
    before: str
    active: bool
    # False for one that was there before: that it isn't active was decided by whoever set it up
    added: bool
    # It was tried, and it's the right one
    right: bool
    # What's active and uses it: it isn't switched in between by someone who tries it
    users: list[str]


@dataclass(frozen=True)
class MethodView:
    """A method of a plan or of a setup."""

    name: str
    type: str
    summary: str
    steps: list[StepInWords]
    # Its page, for one that's there, and its row in the plan, for one that isn't
    href: str = ""
    one: PlannedMethod | None = None


@dataclass(frozen=True)
class Drawn:
    """A dashboard in small: where each widget is, in tenths of a column and of a row."""

    name: str
    height: int
    widgets: list[tuple[int, int, int, int, str]]


@dataclass(frozen=True)
class PieceView:
    """A device that was set up, on the setup's page."""

    device: DeviceInfo
    kind: str
    href: str
    state: str
    message: str
    missing: list[str]
    added: bool


def equipment_picks(units: Units, setups: SetupService, listed: Sequence[DeviceInfo], plan: Plan) -> forms.Picks:
    """What the questions for equipment offer: what's there, a new device of each module that can be it, and another
    of what one has that's added for another question."""
    picks = device_picks(units, listed)
    measured = dict(picks.measured)
    found: dict[str, dict[str, forms.Pick]] = {"measurement": {}, "channel": {}}
    labels = {str(one["id"]): str(one.get("label", one["id"])) for one in plan.questions}
    for question in plan.questions:
        if question["type"] not in EQUIPMENT:
            continue
        # Each is for the questions it was found for: another of a new device isn't for the one that device is of
        offered = [(f"{WITH}{of}:{new.channel}", new, of) for of, new in setups.offered_with(plan, question)]
        for id, new, of in [
            *offered,
            *((f"{NEW}{one.module}:{one.channel}", one, "") for one in setups.offered(question)),
        ]:
            module = setups.module(EQUIPMENT[question["type"]], new.module)
            assert module is not None
            declared = module.declaration.get("channels" if question["type"] == "channel" else "measurements", ())
            one = next(one for one in declared if one["channel"] == new.channel)
            group = f"Of the new one for: {labels[of]}" if of else "Add a new one"
            pick = forms.Pick(id, new.name, group=group)
            if question["type"] == "channel":
                pick = replace(pick, type=one["type"])
            else:
                pick = replace(pick, kind=one["kind"], device_kind=DeviceKind.INPUT)
                stored = units.values_in(one["kind"])
                measured[id] = (stored, stored)
            before = found[question["type"]].get(pick.id)
            asked = frozenset({question["id"]}) | ((before.only_for or frozenset()) if before else frozenset())
            found[question["type"]][pick.id] = replace(pick, only_for=asked)
    return replace(
        picks,
        measurements=[*picks.measurements, *found["measurement"].values()],
        channels=[*picks.channels, *found["channel"].values()],
        measured=measured,
    )


def _to_form(questions: Sequence[Mapping[str, Any]], answers: Mapping[str, Any]) -> dict[str, Any]:
    found = dict(answers)
    for question in questions:
        value = answers.get(question["id"])
        if question["type"] in EQUIPMENT and isinstance(value, Mapping):
            for name, begins in (("new", NEW), ("with", WITH)):
                if name in value:
                    found[question["id"]] = {question["type"]: f"{begins}{value[name]}:{value.get('channel', 0)}"}
    return found


def _from_form(questions: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> dict[str, Any]:
    found = {}
    for question in questions:
        value = values.get(question["id"])
        if question["type"] in EQUIPMENT and isinstance(value, Mapping):
            chosen = str(value.get(question["type"], ""))
            for name, begins in (("new", NEW), ("with", WITH)):
                if chosen.startswith(begins):
                    of, _, channel = chosen.removeprefix(begins).rpartition(":")
                    value = {name: of, "channel": int(channel) if channel.isascii() and channel.isdecimal() else 0}
        found[question["id"]] = value
    return found


def only(value: Mapping[str, Any]) -> str:
    """The id in {"measurement": id} or {"channel": id}."""
    return str(next(iter(value.values()), ""))


def planned_picks(units: Units, plan: Plan, picks: forms.Picks, but: str) -> forms.Picks:
    """With what a plan adds too, for the settings of one of its devices: those are chosen before they're there."""
    channels, measurements, devices = list(picks.channels), list(picks.measurements), list(picks.devices)
    measured = dict(picks.measured)
    group = "Added with it"
    for one in plan.devices:
        if one.name == but or one.take != ADD or one.module is None or one.kind == DeviceKind.ACTION:
            continue
        declared = list(one.module.declaration.get("measurements", ()))
        for channel in one.module.declaration.get("channels", ()):
            label = f"{one.title}: {channel.get('name') or 'channel ' + str(channel['channel'])}"
            channels.append(forms.Pick(f"@{one.name}.{channel['channel']}", label, type=channel["type"], group=group))
            state = STATE_MEASUREMENTS.get(channel["type"])
            if state is not None:
                declared.append({"channel": channel["channel"], "kind": state[0]})
        for each in declared:
            pick = f"@{one.name}.{each['channel']}"
            label = f"{one.title}: {each.get('name') or kind_name(units, each['kind'])}"
            measurements.append(forms.Pick(pick, label, kind=each["kind"], device_kind=one.kind, group=group))
            stored = units.values_in(each["kind"])
            measured[pick] = (stored, stored)
        devices.append(forms.Pick(f"@{one.name}.0", one.title, kind=one.kind, module=one.module_id, group=group))
    methods, values = list(picks.methods), dict(picks.values)
    for planned in plan.methods:
        if planned.take == ADD and planned.method is not None:
            pick = f"@{planned.name}.0"
            methods.append(forms.Pick(pick, label_of(units, planned.method), kind=planned.type, group=group))
            if others := others_picks(units, planned.method):
                values[pick] = others
    runs = {f"@{one.name}.0": programs_of(one.values) for one in plan.devices if one.module_id == RUN_MODULE}
    return replace(
        picks,
        runs={**picks.runs, **runs},
        channels=channels,
        measurements=measurements,
        devices=devices,
        measured=measured,
        methods=methods,
        values=values,
    )


def drawn(board: PlannedDashboard) -> Drawn:
    return Drawn(
        board.name,
        max(y + height for _, y, _, height in (one.place for one in board.widgets)) * 10,
        [
            (x * 10, y * 10, w * 10, h * 10, one.name or WIDGETS[one.kind].name)
            for one in board.widgets
            for x, y, w, h in [one.place]
        ],
    )


def add_pages(app: FastAPI, site: Site, setups: SetupService) -> None:
    devices, daemon, registry, units = site.devices, site.daemon, site.registry, site.registry.units

    def sees(request: Request) -> LoginInfo:
        return site.logged_in(request, Permission.VIEW_SETTINGS)

    def edits(request: Request) -> LoginInfo:
        return site.logged_in(request, Permission.EDIT_SETTINGS)

    async def sent(request: Request, permission: Permission = Permission.EDIT_SETTINGS) -> tuple[LoginInfo, FormData]:
        login = await run_in_threadpool(site.logged_in, request, permission)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        return login, form

    def picks_for(plan: Plan, name: str) -> forms.Picks:
        """What the settings of one device of a plan choose from."""
        listed, draw = method_picks(site)
        picks = replace(device_picks(units, devices.all()), methods=listed, draw=draw, values=value_picks(site))
        return planned_picks(units, plan, picks, name)

    def method_views(plan: Plan) -> list[MethodView]:
        return [
            MethodView(
                one.method.name if one.method is not None else one.title,
                one.type,
                summary_of(one.method) if one.method is not None and one.is_there else "",
                steps_in_words(units, one.method) if one.method is not None and one.is_there else [],
                f"/methods/{one.method.id}" if one.take == THERE and one.method is not None else "",
                one,
            )
            for one in plan.methods
        ]

    def find(setup_id: str) -> SetupInfo:
        try:
            return setups.get(setup_id)
        except NotFound:
            raise site.refused("There's no such setup: it was removed, or added and then removed", 404) from None

    def find_draft(setup_id: str) -> tuple[SetupInfo, Blueprint]:
        info = find(setup_id)
        blueprint = setups.blueprints.find(info.blueprint_id)
        if blueprint is None:
            raise site.refused(f"The Blueprint {info.blueprint_id} isn't there any more", 404)
        return info, blueprint

    def context(login: LoginInfo, **more: Any) -> dict[str, Any]:
        may = login.user.may
        return {
            "active": "blueprints",
            "path": PATH,
            "setups_path": SETUPS,
            "may_edit": may(Permission.EDIT_SETTINGS),
            "may_run": may(Permission.EDIT_CONTROLLERS),
            "problem": "",
            "note": "",
        } | more

    def look(login: LoginInfo, info: SetupInfo) -> Plan:
        try:
            return setups.look(info.id, edit_code=login.user.may(Permission.EDIT_CODE))
        except ServiceError as error:
            raise site.refused(str(error), 400) from None

    # Those there are, and what was set up

    @app.get(PATH, response_class=HTMLResponse)
    async def blueprints_page(request: Request) -> Response:
        login = await run_in_threadpool(sees, request)
        every = await run_in_threadpool(setups.all)
        problems = setups.blueprints.problems if login.user.may(Permission.EDIT_SETTINGS) else {}
        named = {one.id: one.name for one in setups.blueprints.all()}
        more = context(login, blueprints=setups.blueprints.all(), every=every, named=named, problems=problems)
        return site.page(request, "blueprints.html", login, **more)

    @app.post(PATH + "/{blueprint_id}/begin")
    async def begin(request: Request, blueprint_id: str) -> Response:
        await sent(request)
        try:
            info = await run_in_threadpool(setups.begin, blueprint_id)
        except ServiceError as error:
            raise site.refused(str(error), 404 if isinstance(error, NotFound) else 400) from None
        return RedirectResponse(f"{SETUPS}/{info.id}/questions", 303)

    # The questions

    async def question_fields(
        info: SetupInfo, plan: Plan, form: FormData | None = None, asked: bool = False
    ) -> list[forms.Field]:
        """
        :param asked: they were answered: what's wrong is said at each
        """
        picks = await run_in_threadpool(
            lambda: equipment_picks(units, setups, devices.all(), plan)  # its modules are read already
        )
        values = _to_form(plan.questions, plan.answers | (dict((info.draft or {}).get("answers", {})) if asked else {}))
        errors = plan.errors if asked else {}
        found = forms.fields(plan.questions, values, errors, units=units, picks=picks, form=form)
        for one in found:
            # What's chosen for one can have what another asks for too
            alike = sum(other["type"] == one.type for other in plan.questions) > 1
            one.controls = one.controls or (one.type in EQUIPMENT and alike)
        return found

    async def questions_page(
        request: Request, login: LoginInfo, info: SetupInfo, status: int = 200, problem: str = "", asked: bool = False
    ) -> Response:
        blueprint = setups.blueprint(info.blueprint_id)
        plan = await run_in_threadpool(look, login, info)
        more = context(
            login,
            info=info,
            blueprint=blueprint,
            plan=plan,
            fields=await question_fields(info, plan, asked=asked),
            form_at=f"{SETUPS}/{info.id}/questions",
            left=[part for part in blueprint.parts if part.id not in info.parts],
            beside=[] if info.added_at else await run_in_threadpool(setups.other_versions, blueprint),
            problem=problem,
        )
        return site.page(request, "blueprint_questions.html", login, status=status, **more)

    @app.get(SETUPS + "/{setup_id}/questions", response_class=HTMLResponse)
    async def questions(request: Request, setup_id: str) -> Response:
        login = await run_in_threadpool(edits, request)
        info, _ = await run_in_threadpool(find_draft, setup_id)
        if info.draft is None:
            return RedirectResponse(f"{SETUPS}/{info.id}", 303)
        return await questions_page(request, login, info)

    async def keep(info: SetupInfo, blueprint: Blueprint, form: FormData) -> SetupInfo:
        """Keep what the form says, right or wrong. What's wrong is said when it's looked at."""
        given: dict[str, Any] = {}
        if blueprint.has_parts and _text(form, "parts_shown"):
            given["parts"] = [one for one in form.getlist("part") if isinstance(one, str)]
        plan = await run_in_threadpool(setups.look, info.id)
        asked: Sequence[Mapping[str, Any]] = plan.questions
        if "parts" in given:
            asked = blueprint.questions_of(given["parts"])
        # A value whose measurement isn't chosen yet can't be typed: it stays at its default
        begins = {str(one["id"]): one["default"] for one in asked if "default" in one}
        before = _to_form(asked, begins | (info.draft or {}).get("answers", {}))
        picks = await run_in_threadpool(lambda: equipment_picks(units, setups, devices.all(), plan))
        values = forms.read(asked, form, before, units=units, measured=picks.measured)
        shown = {name.removeprefix(forms.SHOWN) for name in form if name.startswith(forms.SHOWN)}
        answers = {name: value for name, value in _from_form(asked, values).items() if name in shown}
        return await run_in_threadpool(lambda: setups.answer(info.id, answers=answers, **given))

    @app.post(SETUPS + "/{setup_id}/questions", response_class=HTMLResponse)
    async def answer(request: Request, setup_id: str) -> Response:
        login, form = await sent(request)
        info, blueprint = await run_in_threadpool(find_draft, setup_id)
        if info.draft is None:
            return RedirectResponse(f"{SETUPS}/{info.id}", 303)
        try:
            info = await keep(info, blueprint, form)
            if "name" in form:
                info = await run_in_threadpool(lambda: setups.answer(info.id, name=_text(form, "name")))
        except ServiceError as error:
            return await questions_page(request, login, info, 400, str(error), asked=True)
        plan = await run_in_threadpool(look, login, info)
        if plan.errors or not (plan.parts or plan.swap):
            return await questions_page(request, login, info, 400, plan.problem, asked=True)
        return RedirectResponse(f"{SETUPS}/{info.id}/review", 303)

    @app.post(SETUPS + "/{setup_id}/questions/form", response_class=HTMLResponse)
    async def questions_again(request: Request, setup_id: str) -> Response:
        """The questions drawn again, after a choice that others depend on."""
        login, form = await sent(request)
        info, blueprint = await run_in_threadpool(find_draft, setup_id)
        if info.draft is not None:
            info = await keep(info, blueprint, form)
        plan = await run_in_threadpool(look, login, info)
        more = context(
            login,
            fields=await question_fields(info, plan, form),
            form_at=f"{SETUPS}/{info.id}/questions",
        )
        return site.page(request, "partials/option_fields.html", login, **more)

    # Looking it over

    def view_of(one: Planned, trying: Sequence[str]) -> DeviceView:
        path = _PATHS.get(one.kind)
        href = f"/{path}/{one.device.id}" if one.device is not None and path else ""
        values = []
        for value in (one.tried or {}).get("values", ()):
            try:
                symbol = units.unit(value["unit"]).symbol
            except UnitError:
                symbol = value["unit"]
            text = number(value["value"])
            try:
                if by_size := automatic(units.storage_unit(value["kind"], value["unit"]), None):
                    text, symbol = written(units.convert(value["value"], value["unit"], by_size), by_size)
            except UnitError:
                pass
            values.append((value["name"] or kind_name(units, value["kind"]), text, symbol))
        state = "" if one.name not in trying else "now" if trying[0] == one.name else "waiting"
        return DeviceView(one, _NAMES.get(one.kind, one.kind), href, values, state)

    def called(listed: Sequence[DeviceInfo]) -> dict[str, str]:
        """What each measurement and channel is called, by its id."""
        picks = device_picks(units, listed)
        return {one.id: one.label for one in (*picks.measurements, *picks.channels)}

    def changes(plan: Plan) -> dict[str, Any]:
        """What another piece of hardware changes, for the page."""
        assert plan.swap is not None
        every = {one.id: one for one in devices.all()}

        def named(uses: Sequence[Use]) -> list[tuple[str, str]]:
            found = []
            assert plan.swap is not None
            for use in uses:
                kind = "Widget" if use.owner_kind == "widget" else "Method"
                if use.owner_id in every:
                    kind = _NAMES.get(every[use.owner_id].kind, "Device")
                found.append(
                    (use.owner_name, f"{kind}, was there before" if use.owner_id in plan.swap.before else kind)
                )
            return list(dict.fromkeys(found))

        name = str(plan.swap.held.question["id"])
        new, labels = plan.device(name), called(list(every.values()))
        return {
            "before": labels.get(only(plan.swap.held.value), ""),
            "replacing": new.title if new is not None else labels.get(only(plan.answers.get(name) or {}), ""),
            "goes_by": named(plan.swap.uses),
            "stays_with": named(plan.swap.others),
        }

    async def review(
        request: Request,
        login: LoginInfo,
        info: SetupInfo,
        status: int = 200,
        problem: str = "",
        trying: Sequence[str] = (),
    ) -> Response:
        """The page, or its part that changes: what's added, with what came of trying it.

        :param trying: those that are tried now, one after the other: the page asks for the first
        """
        blueprint = setups.blueprint(info.blueprint_id)
        plan = await run_in_threadpool(look, login, info)
        if plan.errors or not (plan.parts or plan.swap):
            return RedirectResponse(f"{SETUPS}/{info.id}/questions", 303)
        views = [view_of(one, trying) for one in plan.devices]
        new = [one for one in plan.devices if one.take == ADD]
        more = context(
            login,
            info=info,
            blueprint=blueprint,
            plan=plan,
            views=views,
            methods=method_views(plan),
            chosen_twice=[] if plan.swap is not None else setups.chosen_twice(plan),
            used_already=[] if plan.swap is not None else await run_in_threadpool(setups.used_already, info, plan),
            boards=[drawn(one) for one in plan.dashboards],
            new=len(new),
            problems=[said for name, said in plan.problems.items() if plan.device(name) is None],
            wrong=bool(plan.problems),
            can_try=[one.name for one in new if one.can_be_tried and not one.problem and not one.missing],
            failed=[one.name for one in new if one.optional and one.tried is not None and not one.tried["works"]],
            trying=list(trying),
            problem=problem,
            **(changes(plan) if plan.swap is not None else {}),
        )
        in_part = bool(request.headers.get("HX-Request"))
        template = "partials/blueprint_plan.html" if in_part else "blueprint_review.html"
        return site.page(request, template, login, status=status, **more)

    async def draft_of(setup_id: str) -> SetupInfo | None:
        info, _ = await run_in_threadpool(find_draft, setup_id)
        return info if info.draft is not None else None

    def to_it(request: Request, address: str) -> Response:
        """Another page, also for a part of one that asked."""
        if request.headers.get("HX-Request"):
            return Response(status_code=200, headers={"HX-Redirect": address})
        return RedirectResponse(address, 303)

    @app.get(SETUPS + "/{setup_id}/review", response_class=HTMLResponse)
    async def review_page(request: Request, setup_id: str) -> Response:
        login = await run_in_threadpool(edits, request)
        info = await draft_of(setup_id)
        if info is None:
            return to_it(request, f"{SETUPS}/{setup_id}")
        return await review(request, login, info)

    @app.post(SETUPS + "/{setup_id}/take", response_class=HTMLResponse)
    async def take(request: Request, setup_id: str) -> Response:
        """Whether a device is added, one that's there is used, or it's left out. Several can be left out at once."""
        login, form = await sent(request)
        info = await draft_of(setup_id)
        if info is None:
            return to_it(request, f"{SETUPS}/{setup_id}")
        names = [one for one in form.getlist("device") if isinstance(one, str)]
        chosen, _, there = _text(form, "take").partition(":")
        if chosen not in (ADD, USE, OUT):
            raise site.refused("Choose whether it's added", 400)
        what = {"take": chosen, "device": there or None}
        kept = dict.fromkeys(names, what)
        info = await run_in_threadpool(partial(setups.answer, info.id, devices=kept))
        return await review(request, login, info) if request.headers.get("HX-Request") else back(info)

    @app.post(SETUPS + "/{setup_id}/goes", response_class=HTMLResponse)
    async def goes(request: Request, setup_id: str) -> Response:
        """Whether the hardware there was is deleted when another takes its place."""
        login, form = await sent(request)
        info = await draft_of(setup_id)
        if info is None:
            return to_it(request, f"{SETUPS}/{setup_id}")
        info = await run_in_threadpool(partial(setups.answer, info.id, goes="goes" in form))
        return await review(request, login, info) if request.headers.get("HX-Request") else back(info)

    def back(info: SetupInfo) -> Response:
        return RedirectResponse(f"{SETUPS}/{info.id}/review", 303)

    async def try_one(login: LoginInfo, info: SetupInfo, name: str) -> SetupInfo:
        """Try a device of the draft, and keep what came of it."""
        may_code = login.user.may(Permission.EDIT_CODE)
        try:
            await operate.try_planned(daemon, setups, info.id, name, may_code)
            return await run_in_threadpool(setups.get, info.id)
        except ServiceError:
            # Added or given up in another window meanwhile
            raise site.refused("This was added or given up meanwhile", 409) from None

    @app.post(SETUPS + "/{setup_id}/try", response_class=HTMLResponse)
    async def try_them(request: Request, setup_id: str) -> Response:
        """Set each up as it would be, measure once, and let go of it. With a script the page asks for one after the
        other and shows each as it's done. Without one it waits for as many as are done in a moment: those that
        weren't tried yet come first when it's asked again."""
        login, form = await sent(request, Permission.EDIT_CONTROLLERS)
        await run_in_threadpool(edits, request)
        info = await draft_of(setup_id)
        if info is None:
            return to_it(request, f"{SETUPS}/{setup_id}")
        names = [one for one in form.getlist("device") if isinstance(one, str)]
        if not request.headers.get("HX-Request"):
            plan = await run_in_threadpool(look, login, info)
            tried = {one.name for one in plan.devices if one.tried is not None}
            began = time.monotonic()
            for name in sorted(names, key=lambda name: name in tried):
                info = await try_one(login, info, name)
                if time.monotonic() - began > AT_ONCE:
                    break
            return back(info)
        if "begin" not in form and names:
            info = await try_one(login, info, names.pop(0))
        return await review(request, login, info, trying=names)

    # The settings of one device

    async def settings_page(
        request: Request, login: LoginInfo, info: SetupInfo, name: str, status: int = 200, form: FormData | None = None
    ) -> Response:
        """
        :param form: the fields drawn again as this says
        """
        plan = await run_in_threadpool(look, login, info)
        one = plan.device(name)
        if one is None or one.module is None or one.take in (THERE, USE):
            return to_it(request, f"{SETUPS}/{info.id}/review")
        options, may_code = one.module.options, login.user.may(Permission.EDIT_CODE)
        picks = await run_in_threadpool(picks_for, plan, name)
        values = one.values
        if form is not None:
            values = forms.read(options, form, values, may_code, units=units, measured=picks.measured)
        found = forms.fields(
            options,
            values,
            one.errors if form is None else {},
            [each["id"] for each in options if each["type"] == "secret" and one.values.get(each["id"])],
            may_code,
            pins=await daemon.pins() if any(each["type"] == "gpio_pin" for each in options) else None,
            units=units,
            picks=picks,
            saved=one.values,
            form=form,
        )
        at = f"{SETUPS}/{info.id}/devices/{name}"
        more = context(
            login,
            info=info,
            blueprint=setups.blueprint(info.blueprint_id),
            one=one,
            kind_label=_NAMES.get(one.kind, one.kind),
            fields=found,
            form_at=at,
            bus_at=f"{at}/bus",
            finds_at=f"/find/{one.kind}/{one.module_id}",
            problem=one.problem if status >= 400 else "",
        )
        template = "partials/option_fields.html" if form is not None else "blueprint_device.html"
        return site.page(request, template, login, status=status, **more)

    @app.get(SETUPS + "/{setup_id}/devices/{name}", response_class=HTMLResponse)
    async def device_settings(request: Request, setup_id: str, name: str) -> Response:
        login = await run_in_threadpool(edits, request)
        info = await draft_of(setup_id)
        if info is None:
            return to_it(request, f"{SETUPS}/{setup_id}")
        return await settings_page(request, login, info, name)

    @app.post(SETUPS + "/{setup_id}/devices/{name}/form", response_class=HTMLResponse)
    async def device_form(request: Request, setup_id: str, name: str) -> Response:
        login, form = await sent(request)
        info = await draft_of(setup_id)
        if info is None:
            return to_it(request, f"{SETUPS}/{setup_id}")
        return await settings_page(request, login, info, name, form=form)

    @app.post(SETUPS + "/{setup_id}/devices/{name}/bus/{option_id}", response_class=HTMLResponse)
    async def bus(request: Request, setup_id: str, name: str, option_id: str) -> Response:
        login, form = await sent(request, Permission.EDIT_CONTROLLERS)
        info = await draft_of(setup_id)
        plan = await run_in_threadpool(look, login, info) if info is not None else None
        one = plan.device(name) if plan is not None else None
        found = await look_on_bus(site, one.module if one else None, one.values if one else {}, option_id, form)
        return site.page(request, "partials/bus.html", login, **context(login, device=None, **found))

    @app.post(SETUPS + "/{setup_id}/devices/{name}", response_class=HTMLResponse)
    async def save_device(request: Request, setup_id: str, name: str) -> Response:
        login, form = await sent(request)
        info = await draft_of(setup_id)
        if info is None:
            return to_it(request, f"{SETUPS}/{setup_id}")
        may_code = login.user.may(Permission.EDIT_CODE)

        def save(info: SetupInfo) -> SetupInfo:
            plan = look(login, info)
            one = plan.device(name)
            if one is None or one.module is None:
                raise NotFound("This isn't added with these answers")
            picks, options = picks_for(plan, name), one.module.options
            values = forms.read(options, form, one.values, may_code, units=units, measured=picks.measured)
            setups.set_device(info.id, name, values, _text(form, "name") or None, may_code)
            return setups.get(info.id)

        try:
            info = await run_in_threadpool(save, info)
        except ServiceError as error:
            raise site.refused(str(error), 400) from None
        plan = await run_in_threadpool(look, login, info)
        one = plan.device(name)
        if one is not None and one.problem:
            return await settings_page(request, login, info, name, 400)
        return back(info)

    # Adding it, and giving it up

    @app.post(SETUPS + "/{setup_id}/add", response_class=HTMLResponse)
    async def add(request: Request, setup_id: str) -> Response:
        login, _ = await sent(request)
        info = await draft_of(setup_id)
        if info is None:
            return RedirectResponse(f"{SETUPS}/{setup_id}", 303)
        may_code, nothing = login.user.may(Permission.EDIT_CODE), "Nothing was added."
        if info.changing:
            nothing = "Nothing was changed."
        try:
            _, changed = await run_in_threadpool(lambda: setups.add_or_swap(info.id, edit_code=may_code))
        except ServiceError as error:
            return await review(request, login, info, 400, f"{nothing} {error}")
        for device_id in changed:
            await daemon.reload(device_id)
        site.told.tell()
        return RedirectResponse(f"{SETUPS}/{info.id}?{'changed' if info.changing else 'added'}=1", 303)

    @app.post(SETUPS + "/{setup_id}/forget")
    async def forget(request: Request, setup_id: str) -> Response:
        await sent(request)
        info = await run_in_threadpool(find, setup_id)
        if info.draft is not None:
            await run_in_threadpool(setups.forget, info.id)
        return RedirectResponse(PATH if info.added_at is None else f"{SETUPS}/{info.id}", 303)

    # What was set up

    def unsent(info: SetupInfo) -> bool:
        """Whether it sends messages, and nothing is set up to send them with."""
        sends = any(one.kind == "action" and one.module == "message" for one in setups.added(info))
        return sends and not site.notifications.ways()

    async def pieces_of(info: SetupInfo) -> list[PieceView]:
        every = {one.id: one for one in await run_in_threadpool(devices.all)}
        states = await daemon.devices()
        pieces = []
        for piece in info.pieces:
            device = every.get(piece.device_id or "")
            if device is None:
                continue
            module = registry.find(device.kind, device.module)
            lacks = option_tools.missing_required(module.options, device.options) if module is not None else []
            labels = {str(one["id"]): str(one.get("label", one["id"])) for one in (module.options if module else ())}
            status_now = states.get(device.id) or {}
            state = str(status_now.get("state", "unknown")) if device.enabled else "inactive"
            parent = every.get(device.parent_id or "")
            if parent is not None and device.enabled:
                state = "ready" if parent.enabled else "inactive"
            owner = parent or device
            href = f"/{_PATHS[owner.kind]}/{owner.id}" + (f"/actions/{device.id}" if parent else "")
            kind, message = _NAMES.get(device.kind, device.kind), str(status_now.get("message") or "")
            missing = [labels.get(one, one) for one in lacks]
            pieces.append(PieceView(device, kind, href, state, message, missing, piece.added))
        return pieces

    def outputs_of(info: SetupInfo) -> list[OutputView]:
        every = {one.id: one for one in devices.all()}
        names, right, found = called(list(every.values())), setups.tried_outputs(info), []
        held = [one for one in setups.equipment(info) if "channel" in one.value and one.device is not None]
        added = {piece.device_id for piece in info.pieces if piece.added}
        using = devices.others_using([one.value["channel"] for one in held])
        for one in held:
            channel_id, question = one.value["channel"], str(one.question["id"])
            assert one.device is not None
            found.append(
                OutputView(
                    question,
                    str(one.question.get("label", question)),
                    names.get(channel_id, one.device.name),
                    f"/outputs/{one.device.id}",
                    next(each.type for each in one.device.channels if each.id == channel_id),
                    str(one.question.get(BEFORE_TRYING, "")),
                    one.device.enabled,
                    one.device.id in added,
                    question in right,
                    [name for id, name in using.get(channel_id, ()) if every[id].enabled],
                )
            )
        return found

    async def outputs_card(
        request: Request, login: LoginInfo, info: SetupInfo, status: int = 200, **more: Any
    ) -> Response:
        """The outputs again, after something was done with one of them: for a browser without a script, its page."""
        if not request.headers.get("HX-Request"):
            return await setup_page(request, login, info, status, **more)
        every = context(login, info=info, outputs=await run_in_threadpool(outputs_of, info), **more)
        return site.page(request, "partials/blueprint_outputs.html", login, try_for=TRY_FOR, **every)

    async def setup_page(
        request: Request,
        login: LoginInfo,
        info: SetupInfo,
        status: int = 200,
        problem: str = "",
        note: str = "",
        **trying: Any,
    ) -> Response:
        blueprint, pieces = setups.blueprints.find(info.blueprint_id), await pieces_of(info)
        boards = await run_in_threadpool(setups.dashboards_of, info)
        more = context(
            login,
            info=info,
            blueprint=blueprint,
            pieces=pieces,
            methods=[
                MethodView(one.name, one.type, summary_of(one), [], f"/methods/{one.id}")
                for one in (await run_in_threadpool(setups.methods_of, info)).values()
            ],
            boards=boards,
            idle=sum(one.added and not one.device.enabled for one in pieces),
            resting=[one.device.name for one in pieces if not one.added and not one.device.enabled],
            there=[part for part in blueprint.parts if part.id in info.parts] if blueprint else [],
            left=[part for part in blueprint.parts if part.id not in info.parts] if blueprint else [],
            equipment=await run_in_threadpool(setups.equipment, info),
            called=await run_in_threadpool(lambda: called(devices.all())),
            only=only,
            outputs=await run_in_threadpool(outputs_of, info),
            unsent=await run_in_threadpool(unsent, info),
            try_for=TRY_FOR,
            problem=problem,
            note=note,
            **trying,
        )
        return site.page(request, "blueprint_setup.html", login, status=status, **more)

    @app.get(SETUPS + "/{setup_id}", response_class=HTMLResponse)
    async def setup(request: Request, setup_id: str, added: str = "", active: str = "", changed: str = "") -> Response:
        login = await run_in_threadpool(sees, request)
        info = await run_in_threadpool(find, setup_id)
        if info.added_at is None:
            return RedirectResponse(f"{SETUPS}/{info.id}/questions", 303)
        note = ""
        if added:
            new = any(one.added and one.device_id for one in info.pieces)
            note = "It's all there. What was added isn't active yet." if new else "It's all there."
        elif active:
            note = "All that was added is active."
        elif changed:
            idle = any(not one.enabled for one in await run_in_threadpool(setups.added, info))
            note = "It's changed." + (" What isn't active yet has to be activated before it's used." if idle else "")
        return await setup_page(request, login, info, note=note)

    @app.get(SETUPS + "/{setup_id}/state", response_class=HTMLResponse)
    async def setup_state(request: Request, setup_id: str) -> Response:
        login = await run_in_threadpool(sees, request)
        info = await run_in_threadpool(find, setup_id)
        return site.page(request, "partials/blueprint_pieces.html", login, pieces=await pieces_of(info))

    @app.post(SETUPS + "/{setup_id}/activate", response_class=HTMLResponse)
    async def activate(request: Request, setup_id: str) -> Response:
        """Activate all that it added, what's switched first. One that can't be is said, and the others are. One that
        was there before stays as it is: someone may have deactivated it for a reason."""
        login, _ = await sent(request, Permission.EDIT_CONTROLLERS)
        info = await run_in_threadpool(find, setup_id)
        there = {one.id: one for one in await run_in_threadpool(setups.added, info)}
        wrong = await operate.activate_all(daemon, devices, registry, there.values())
        site.told.tell()
        if wrong:
            said = "Not all of it is active. " + " ".join(f"{there[one].name}: {why}" for one, why in wrong.items())
            return await setup_page(request, login, info, 400, said)
        return RedirectResponse(f"{SETUPS}/{info.id}?active=1", 303)

    # Trying its outputs

    @app.post(SETUPS + "/{setup_id}/outputs/activate", response_class=HTMLResponse)
    async def activate_outputs(request: Request, setup_id: str) -> Response:
        """Only the Outputs it added: to try them while nothing switches them yet."""
        login, _ = await sent(request, Permission.EDIT_CONTROLLERS)
        info = await run_in_threadpool(find, setup_id)
        there = {one.id: one for one in await run_in_threadpool(setups.added, info) if one.kind == "output"}
        wrong = await operate.activate_all(daemon, devices, registry, there.values())
        site.told.tell()
        said = " ".join(f"{there[one].name}: {why}" for one, why in wrong.items())
        return await outputs_card(request, login, info, 400 if said else 200, outputs_problem=said)

    @app.post(SETUPS + "/{setup_id}/outputs/{question}/try", response_class=HTMLResponse)
    async def try_output(request: Request, setup_id: str, question: str) -> Response:
        """Switch one on for some seconds, or off at once."""
        login, form = await sent(request, Permission.EDIT_CONTROLLERS)
        info = await run_in_threadpool(find, setup_id)
        one = next((each for each in await run_in_threadpool(outputs_of, info) if each.question == question), None)
        if one is None:
            raise site.refused("This setup has no such output", 404)
        held = next(each for each in setups.equipment(info) if each.question["id"] == question)
        asked: dict[str, Any] = {"state": "off"}
        try:
            if "off" not in form:
                asked = {"state": "on", "duration": operate.typed_number(_text(form, "seconds") or str(TRY_FOR))}
                if not 0 < asked["duration"] <= TRY_MOST:
                    raise ValueError
                if one.type == "pwm":
                    asked["amount"] = operate.typed_number(_text(form, "amount"))
                    if not 0 < asked["amount"] <= 100:
                        raise ValueError
        except ValueError:
            said = f"It's tried for 1 to {TRY_MOST} seconds" + (", at 1 to 100 %" if one.type == "pwm" else "")
            return await outputs_card(request, login, info, 400, outputs_problem=said)
        problem = ""
        if one.users and "off" not in form:
            problem = f"{' and '.join(one.users)} can switch it at any moment: deactivate that before you try it."
        else:
            try:
                await daemon.switch(held.value["channel"], by=f"the user {login.user.name}", **asked)
            except DaemonDown:
                problem = operate.NOT_RUNNING
            except DaemonRefused as error:
                problem = str(error)
        more = {"outputs_problem": problem} if problem else {"trying": question, "seconds": asked.get("duration", 0)}
        return await outputs_card(request, login, info, 409 if problem else 200, **more)

    @app.post(SETUPS + "/{setup_id}/outputs/{question}/said", response_class=HTMLResponse)
    async def output_said(request: Request, setup_id: str, question: str) -> Response:
        """What happened when one was tried."""
        login, form = await sent(request)
        info, what = await run_in_threadpool(find, setup_id), _text(form, "what")
        try:
            if what == "right":
                await run_in_threadpool(setups.note_tried, info.id, question)
                return await outputs_card(request, login, await run_in_threadpool(find, setup_id))
            if what != "other":
                return await outputs_card(request, login, info, trying=question, wrong=what or "nothing")
            other = _text(form, "other")
            if not other:
                return await outputs_card(request, login, info, trying=question, wrong="other")
            connected = _text(form, "why") == "connected"
            info, changed = await run_in_threadpool(setups.exchange, info.id, question, other, connected)
        except ServiceError as error:
            return await outputs_card(request, login, info, 400, outputs_problem=str(error))
        for device_id in changed:
            await daemon.reload(device_id)
        site.told.tell()
        labels = [one.label for one in await run_in_threadpool(outputs_of, info) if one.question in (question, other)]
        said = f"{' and '.join(labels)} are exchanged. Try both again."
        return await outputs_card(request, login, info, outputs_note=said)

    @app.post(SETUPS + "/{setup_id}/swap")
    async def swap(request: Request, setup_id: str) -> Response:
        """Choose another piece of hardware for what's there."""
        _, form = await sent(request)
        info = await run_in_threadpool(find, setup_id)
        try:
            await run_in_threadpool(setups.begin_swap, info.id, _text(form, "question"))
        except ServiceError as error:
            raise site.refused(str(error), 400) from None
        return RedirectResponse(f"{SETUPS}/{info.id}/questions", 303)

    @app.post(SETUPS + "/{setup_id}/more")
    async def more_parts(request: Request, setup_id: str) -> Response:
        _, form = await sent(request)
        info = await run_in_threadpool(find, setup_id)
        try:
            await run_in_threadpool(setups.begin_more, info.id, [str(one) for one in form.getlist("part")])
        except ServiceError as error:
            raise site.refused(str(error), 400) from None
        return RedirectResponse(f"{SETUPS}/{info.id}/questions", 303)

    # Taking it away

    def parts_asked(info: SetupInfo, asked: Sequence[Any]) -> list[str] | None:
        """The parts to remove. None: all of it, which is what no part means."""
        return [str(one) for one in asked if one in info.parts] or None

    def remove_page(request: Request, login: LoginInfo, info: SetupInfo, parts: Any, status: int = 200) -> Response:
        going = setups.going(info.id, parts)
        blueprint = setups.blueprints.find(info.blueprint_id)
        named = [part.name for part in blueprint.parts if part.id in (parts or ())] if blueprint else list(parts or ())
        more = context(login, info=info, going=going, parts=parts or [], named=named, kinds=_NAMES)
        return site.page(request, "blueprint_remove.html", login, status=status, **more)

    @app.get(SETUPS + "/{setup_id}/remove", response_class=HTMLResponse)
    def ask_remove(request: Request, setup_id: str) -> Response:
        login = edits(request)
        info = find(setup_id)
        return remove_page(request, login, info, parts_asked(info, request.query_params.getlist("part")))

    @app.post(SETUPS + "/{setup_id}/remove", response_class=HTMLResponse)
    async def remove(request: Request, setup_id: str) -> Response:
        login, form = await sent(request)
        info = await run_in_threadpool(find, setup_id)
        parts = parts_asked(info, form.getlist("part"))
        try:
            gone = await run_in_threadpool(lambda: setups.remove(info.id, parts, clear_uses="clear" in form))
        except ServiceError:
            # Something began to use it since the page that asked was shown: asked again, with it
            return await run_in_threadpool(remove_page, request, login, info, parts, 409)
        for device in gone.devices:
            await daemon.reload(device.id)
        # And what used it, which may have been deactivated
        for owner in dict.fromkeys(use.owner_id for use in gone.uses if use.owner_kind == "device"):
            await daemon.reload(owner)
        site.told.tell()
        return RedirectResponse(f"{SETUPS}/{info.id}" if parts and set(info.parts) - set(parts) else PATH, 303)
