"""The API's addresses for Blueprints, and for what's set up with one.

A setup begins as a draft: its answers are given, its plan says what would be added, and nothing is there until it's
added. Reading needs the permission to see settings, and everything else the one to edit them. Trying and activating
need the one to edit controllers too.
"""

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.module.loading import ModuleLoadError
from mycodo.registry import Registry
from mycodo.registry.blueprints import Blueprint, CantSave, IsThere
from mycodo.services import DeviceService, NotFound, UserInfo
from mycodo.services.making import BlueprintMaker
from mycodo.services.setups import ADD, OUT, USE, CantAdd, Going, Held, Plan, Planned, SetupInfo, SetupService
from mycodo.web import operate
from mycodo.web.daemon import DaemonClient


class _Taken(BaseModel):
    model_config = {"extra": "forbid"}


class PartOut(BaseModel):
    id: str
    name: str
    description: str
    chosen: bool = Field(description="Whether a new setup begins with it")
    questions: list[dict[str, Any]] = Field(description="Those that only this part has")


class BlueprintOut(BaseModel):
    id: str
    name: str
    version: str
    author: str
    description: str
    needs: str
    own: bool = Field(description="Whether it's one of your own, which can be replaced and deleted")
    questions: list[dict[str, Any]] = Field(
        description="Asked whatever is chosen, in the form modules declare their options"
    )
    parts: list[PartOut] = Field(description="Empty when it comes as a whole")


class FileOut(BaseModel):
    text: str


class FileIn(_Taken):
    text: str
    replace: bool = Field(default=False, description="Also when you have one with the same id")


class MakeIn(_Taken):
    name: str
    description: str
    author: str = ""
    devices: list[str] = Field(default=[], description="The ids of those that are in it. Their Actions come along")
    ask_for: list[str] | None = Field(
        default=None,
        description="The ids of the Inputs and Outputs among them that whoever uses it picks for themselves. "
        "null: those that are connected to something",
    )
    dashboards: list[str] = Field(default=[], description="Their ids. Each of several becomes a part")


class MadeOut(BaseModel):
    text: str = Field(description="The file. Nothing is saved: see POST /blueprints")
    left_out: list[str] = Field(description="What isn't in it, as it's yours or of this computer")
    your_texts: list[str] = Field(description="What you typed and is in it: to look over before you share it")


class EquipmentOut(BaseModel):
    question: str
    label: str
    now: dict[str, Any] = Field(description="The measurement or channel that's used")
    device: str | None = Field(description="The device it's of. null: it was deleted")


class SetupOut(BaseModel):
    id: str
    blueprint: str
    blueprint_version: str
    name: str
    added_at: datetime | None = Field(description="null: nothing of it is there yet")
    parts: list[str] = Field(description="The parts that are there")
    being_set_up: list[str] | None = Field(
        description="The parts whose questions are being answered. null: it has been added"
    )
    changing: str | None = Field(description="The question whose piece of hardware is being changed")
    equipment: list[EquipmentOut] = Field(description="Its hardware, which can be changed in one place")
    devices: dict[str, str] = Field(description="The ids of its devices, by their names in the Blueprint")
    dashboards: list[str] = Field(description="The ids of its dashboards")
    methods: dict[str, str] = Field(description="The ids of its programs and schedules, by their names there")


class DeviceChoice(_Taken):
    take: Literal["add", "use", "leave_out"] | None = Field(
        default=None, description="add a new one, use one that's there (its id in `device`), or leave it out"
    )
    device: str | None = None
    name: str | None = None
    options: dict[str, Any] | None = Field(
        default=None,
        description="By option ID. Those given change. The rest stays, as does a password or key that's null. What "
        "isn't there yet is written as the plan has it: {'channel': '@relays.0'}",
    )


class SetupIn(_Taken):
    blueprint: str = Field(description="An id of /blueprints")
    name: str | None = None
    parts: list[str] | None = None
    answers: dict[str, Any] | None = Field(
        default=None,
        description="By the question. For one that asks for a sensor or an output: one that's there, as in a device's "
        'options, or a new one: {"new": "<module>", "channel": 0}. Another measurement or channel of a new one that '
        'was chosen for another question: {"with": "<question>", "channel": 1}',
    )
    devices: dict[str, DeviceChoice] | None = Field(default=None, description="By their names in the plan")


class SetupChange(_Taken):
    name: str | None = None
    parts: list[str] | None = None
    answers: dict[str, Any] | None = Field(default=None, description="Those given change. The rest stay")
    devices: dict[str, DeviceChoice] | None = Field(default=None, description="Those given change. The rest stay")
    delete_replaced: bool | None = Field(
        default=None,
        description="While its hardware is being changed: whether the device that's replaced is deleted, where nothing "
        "else uses it",
    )


class SwapIn(_Taken):
    question: str = Field(description="One of the setup's `equipment`")


class ExchangeIn(_Taken):
    questions: tuple[str, str] = Field(description="Two outputs of the setup's `equipment`, by their questions")
    connected: bool = Field(
        default=False,
        description="What's connected to the two is the other way around: their names, limits and what they're never "
        "on together with are exchanged too",
    )


class MoreParts(_Taken):
    parts: list[str]


class TryIn(_Taken):
    device: str = Field(description="Its name in the plan")


class TriedOut(BaseModel):
    works: bool
    said: str = Field(description="Why it doesn't work, or what it had to say")
    values: list[dict[str, Any]] = Field(description="What it measured, each with its channel, kind, unit and value")


class PlannedOut(BaseModel):
    name: str = Field(description="Its name in the Blueprint")
    part: str
    kind: str
    module: str
    title: str = Field(description="What it will be called")
    take: str = Field(description="add, use (one that's there), leave_out, or there (it was added before)")
    why: str = Field(description="Why it's left out")
    problem: str = Field(description="Why it can't be added")
    errors: dict[str, str] = Field(description="What's wrong with an option, by its ID")
    missing: list[str] = Field(description="What still has to be set before it can be activated")
    options: dict[str, Any] = Field(description="A password or key is always null: see saved_secrets")
    saved_secrets: list[str]
    device: str | None = Field(description="The id of the one that's used or there")
    could_use: list[str] = Field(description="The ids of those that are there and could be used in its place")
    can_be_left_out: bool
    can_be_tried: bool
    tried: TriedOut | None = Field(description="null: not tried with these options")


class PlannedMethodOut(BaseModel):
    name: str = Field(description="Its name in the Blueprint")
    part: str
    type: str = Field(description="program or schedule")
    title: str = Field(description="What it will be called")
    take: str = Field(description="add, leave_out, or there (it was added before)")
    why: str = Field(description="Why it's left out")
    problem: str = Field(description="Why it can't be added")
    can_be_left_out: bool
    settings: dict[str, Any] = Field(description="As in /methods")
    rows: list[dict[str, Any]] = Field(description="Its steps or points, as in /methods")


class PlannedDashboardOut(BaseModel):
    name: str
    widgets: list[dict[str, Any]]


class PlanOut(BaseModel):
    ready: bool = Field(description="Whether it can be added as it is")
    problems: dict[str, str] = Field(description="What's in the way, by the question or the device. By nothing: all")
    questions: list[dict[str, Any]] = Field(description="Those that are asked, given the parts")
    answers: dict[str, Any]
    devices: list[PlannedOut]
    methods: list[PlannedMethodOut]
    dashboards: list[PlannedDashboardOut]
    replaces: str | None = Field(description="While its hardware is being changed: the id of the device there is now")
    will_use_it: list[str] = Field(description="Then: the ids of the devices and widgets that use the new one")
    keep_the_old: list[str] = Field(
        description="Then: of those that go on using the old one, as they aren't part of the setup or use something "
        "else of it"
    )
    may_be_empty: list[str] = Field(
        description="Then, after the old one was deleted: the names of what may have nothing chosen since, and has to "
        "be set by hand"
    )
    back_in_lists: list[str] = Field(
        description="Then, after the old one was deleted: the lists of measurements it's put into again, also when "
        "the old one had been taken out there"
    )
    never_together: list[str] = Field(
        description="Then: the names of the Outputs that the old one is never on together with. The new one can be"
    )
    actions_of_the_old: list[str] = Field(description="Then: the names of the Actions of the old one. They stay")


class ActivatedOut(BaseModel):
    problems: dict[str, str] = Field(description="Those that couldn't be activated, by their ids, with why")


class GoneOut(BaseModel):
    devices: list[str]
    dashboards: list[str]
    staying: list[str] = Field(
        description="Those of its devices that stay: another part uses them, or they were there before"
    )
    methods: list[str]
    methods_staying: list[str] = Field(description="Those of its methods that stay, as something else goes by them")


def _plain(options: Any) -> list[dict[str, Any]]:
    return [dict(one) for one in options]


def _blueprint(one: Blueprint) -> BlueprintOut:
    return BlueprintOut(
        id=one.id,
        name=one.name,
        version=one.version,
        author=one.author,
        description=one.description,
        needs=one.needs,
        own=one.source != "builtin",
        questions=_plain(one.questions),
        parts=[
            PartOut(
                id=part.id,
                name=part.name,
                description=part.description,
                chosen=part.chosen,
                questions=_plain(part.questions),
            )
            for part in (one.parts if one.has_parts else ())
        ],
    )


def _setup_of(info: SetupInfo, equipment: Sequence[Held]) -> SetupOut:
    return SetupOut(
        id=info.id,
        blueprint=info.blueprint_id,
        blueprint_version=info.blueprint_version,
        name=info.name,
        added_at=info.added_at,
        parts=info.parts,
        being_set_up=None if info.draft is None or info.changing else list(info.draft.get("parts", ())),
        changing=info.changing or None,
        equipment=[
            EquipmentOut(
                question=str(one.question["id"]),
                label=str(one.question.get("label", one.question["id"])),
                now=dict(one.value),
                device=one.device.id if one.device is not None else None,
            )
            for one in equipment
        ],
        devices={one.name: one.device_id for one in info.pieces if one.device_id},
        dashboards=[one.dashboard_id for one in info.pieces if one.dashboard_id],
        methods={one.name: one.method_id for one in info.pieces if one.method_id},
    )


def _planned(one: Planned) -> PlannedOut:
    secrets = {each["id"] for each in (one.module.options if one.module else ()) if each["type"] == "secret"}
    tried = one.tried
    return PlannedOut(
        name=one.name,
        part=one.part,
        kind=one.kind,
        module=one.module_id,
        title=one.title,
        take=one.take,
        why=one.why,
        problem=one.problem,
        errors=one.errors,
        missing=one.missing,
        options={key: None if key in secrets else value for key, value in one.values.items()},
        saved_secrets=sorted(key for key in secrets if one.values.get(key)),
        device=one.device.id if one.device else None,
        could_use=[each.id for each in one.instead],
        can_be_left_out=one.optional,
        can_be_tried=one.can_be_tried,
        tried=TriedOut(works=tried["works"], said=tried["said"], values=list(tried["values"])) if tried else None,
    )


def _plan(plan: Plan) -> PlanOut:
    swap = plan.swap
    return PlanOut(
        replaces=swap.held.device.id if swap is not None and swap.held.device is not None else None,
        will_use_it=list(dict.fromkeys(use.owner_id for use in swap.uses)) if swap is not None else [],
        keep_the_old=list(dict.fromkeys(use.owner_id for use in swap.others)) if swap is not None else [],
        may_be_empty=swap.unclear if swap is not None else [],
        back_in_lists=swap.put_back if swap is not None else [],
        never_together=swap.apart if swap is not None else [],
        actions_of_the_old=swap.actions if swap is not None else [],
        ready=not plan.problems,
        problems=plan.problems,
        questions=_plain(plan.questions),
        answers=plan.answers,
        devices=[_planned(one) for one in plan.devices],
        methods=[
            PlannedMethodOut(
                name=one.name,
                part=one.part,
                type=one.type,
                title=one.title,
                take=one.take,
                why=one.why,
                problem=one.problem,
                can_be_left_out=one.optional,
                settings=one.method.settings if one.method is not None else {},
                rows=[row.options for row in one.method.rows] if one.method is not None else [],
            )
            for one in plan.methods
        ],
        dashboards=[
            PlannedDashboardOut(
                name=board.name,
                widgets=[
                    {"kind": one.kind, "name": one.name}
                    | dict(zip(("x", "y", "width", "height"), one.place, strict=True))
                    for one in board.widgets
                ],
            )
            for board in plan.dashboards
        ],
    )


def _gone(going: Going) -> GoneOut:
    return GoneOut(
        devices=[one.id for one in going.devices],
        dashboards=[board for board, _ in going.dashboards],
        staying=[one.id for one in going.staying],
        methods=[id for id, _ in going.methods],
        methods_staying=[id for id, _ in going.methods_staying],
    )


def add_blueprints(
    api: FastAPI,
    setups: SetupService,
    maker: BlueprintMaker,
    devices: DeviceService,
    registry: Registry,
    daemon: DaemonClient,
    user_of: Callable[..., Awaitable[UserInfo]],
    refuse: Callable[..., Exception],
    arranged: Callable[[], None],
) -> None:
    """Adds the addresses for Blueprints to the API.

    :param refuse: makes the API's error of a status and what to say
    :param arranged: called when devices were added or deleted
    """
    tags: list[Any] = ["Blueprints"]

    async def sees(request: Request) -> UserInfo:
        return await user_of(request, Permission.VIEW_SETTINGS)

    async def edits(request: Request, *also: Permission) -> UserInfo:
        return await user_of(request, Permission.EDIT_SETTINGS, Permission.VIEW_SETTINGS, *also)

    async def shown(info: SetupInfo) -> SetupOut:
        return _setup_of(info, await run_in_threadpool(setups.equipment, info))

    def give(setup_id: str, wanted: SetupIn | SetupChange, edit_code: bool) -> SetupInfo:
        if wanted.name is not None or wanted.parts is not None or wanted.answers is not None:
            setups.answer(setup_id, name=wanted.name, parts=wanted.parts, answers=wanted.answers)
        if isinstance(wanted, SetupChange) and wanted.delete_replaced is not None:
            setups.answer(setup_id, goes=wanted.delete_replaced)
        for name, choice in (wanted.devices or {}).items():
            planned = setups.look(setup_id, edit_code).device(name)
            if planned is None:
                raise NotFound(f"{name} isn't added with these answers")
            if choice.take in (ADD, USE, OUT):
                setups.answer(setup_id, devices={name: {"take": choice.take, "device": choice.device}})
            if choice.name is not None:
                setups.answer(setup_id, devices={name: {"name": choice.name}})
            if choice.options is not None:
                setups.set_device(setup_id, name, {**planned.values, **choice.options}, edit_code=edit_code)
        return setups.get(setup_id)

    @api.get("/blueprints", summary="The Blueprints", tags=tags)
    async def list_blueprints(request: Request) -> list[BlueprintOut]:
        await sees(request)
        return [_blueprint(one) for one in setups.blueprints.all()]

    @api.get("/blueprints/{blueprint_id}", summary="One Blueprint, with its questions", tags=tags)
    async def get_blueprint(request: Request, blueprint_id: str) -> BlueprintOut:
        await sees(request)
        return _blueprint(setups.blueprint(blueprint_id))

    @api.get("/blueprints/{blueprint_id}/file", summary="The file of a Blueprint, to keep or to share", tags=tags)
    async def get_file(request: Request, blueprint_id: str) -> FileOut:
        await sees(request)
        try:
            return FileOut(
                text=await run_in_threadpool(lambda: setups.blueprints.text_of(setups.blueprint(blueprint_id)))
            )
        except CantSave as error:
            raise refuse(404, str(error)) from None

    @api.post(
        "/blueprints",
        status_code=201,
        summary="Save a Blueprint of your own, from the text of its file",
        description="The file is read as data and never run. When you have one with the same id the answer is 409, "
        "unless `replace` is true. Those that come with Mycodo can't be replaced.",
        tags=tags,
    )
    async def save_blueprint(request: Request, wanted: FileIn) -> BlueprintOut:
        await edits(request)
        try:
            return _blueprint(await run_in_threadpool(setups.blueprints.save, wanted.text, wanted.replace))
        except ModuleLoadError as error:
            wrong: dict[str, str] = {}
            for one in error.problems:
                wrong[one.field] = f"{wrong[one.field]}; {one.message}" if one.field in wrong else one.message
            raise refuse(400, "It isn't saved: something is wrong with the file", errors=wrong) from None
        except IsThere as error:
            raise refuse(409, str(error)) from None
        except CantSave as error:
            raise refuse(400, str(error)) from None

    @api.delete(
        "/blueprints/{blueprint_id}",
        status_code=204,
        summary="Delete a Blueprint of your own",
        description="What was set up with it stays.",
        tags=tags,
    )
    async def delete_blueprint(request: Request, blueprint_id: str) -> Response:
        await edits(request)
        await run_in_threadpool(setups.blueprint, blueprint_id)
        try:
            await run_in_threadpool(setups.blueprints.delete, blueprint_id)
        except CantSave as error:
            raise refuse(400, str(error)) from None
        return Response(status_code=204)

    @api.post(
        "/blueprints/make",
        summary="Make a Blueprint from what there is",
        description="Passwords, keys, code, pins, addresses and places aren't in it. Nothing is saved: the answer has "
        "the text of the file.",
        tags=tags,
    )
    async def make_blueprint(request: Request, wanted: MakeIn) -> MadeOut:
        await edits(request)
        made = await run_in_threadpool(
            lambda: maker.make(
                name=wanted.name,
                description=wanted.description,
                author=wanted.author,
                devices=wanted.devices,
                asked=wanted.ask_for,
                dashboards=wanted.dashboards,
            )
        )
        return MadeOut(text=made.text, left_out=made.left_out, your_texts=made.typed)

    @api.get("/setups", summary="What's set up with a Blueprint, or being set up", tags=tags)
    async def list_setups(request: Request) -> list[SetupOut]:
        await sees(request)
        return [await shown(one) for one in await run_in_threadpool(setups.all)]

    @api.post(
        "/setups",
        status_code=201,
        summary="Begin to set something up",
        description="Nothing is there until it's added: see /setups/{setup_id}/plan and /setups/{setup_id}/add.",
        tags=tags,
    )
    async def begin_setup(request: Request, wanted: SetupIn) -> SetupOut:
        user = await edits(request)

        def begin() -> SetupInfo:
            begun = setups.begin(wanted.blueprint)
            return give(begun.id, wanted, user.may(Permission.EDIT_CODE))

        return await shown(await run_in_threadpool(begin))

    @api.get("/setups/{setup_id}", summary="One setup", tags=tags)
    async def get_setup(request: Request, setup_id: str) -> SetupOut:
        await sees(request)
        return await shown(await run_in_threadpool(setups.get, setup_id))

    @api.patch("/setups/{setup_id}", summary="Answer its questions, before it's added", tags=tags)
    async def change_setup(request: Request, setup_id: str, change: SetupChange) -> SetupOut:
        user = await edits(request)
        return await shown(await run_in_threadpool(give, setup_id, change, user.may(Permission.EDIT_CODE)))

    @api.get("/setups/{setup_id}/plan", summary="What it would add, and what's in the way", tags=tags)
    async def get_plan(request: Request, setup_id: str) -> PlanOut:
        user = await edits(request)
        if (await run_in_threadpool(setups.get, setup_id)).draft is None:
            raise refuse(400, "This has been added")
        return _plan(await run_in_threadpool(setups.look, setup_id, user.may(Permission.EDIT_CODE)))

    @api.post(
        "/setups/{setup_id}/try",
        summary="Try one of its Inputs before it's there",
        description="It's set up as it would be added, measures once and is let go of. Nothing is stored, and no "
        "Output is switched. This can take up to a minute.",
        tags=tags,
    )
    async def try_device(request: Request, setup_id: str, wanted: TryIn) -> TriedOut:
        user = await edits(request, Permission.EDIT_CONTROLLERS)
        may_code = user.may(Permission.EDIT_CODE)
        if not await operate.try_planned(daemon, setups, setup_id, wanted.device, may_code):
            raise refuse(400, "That isn't an Input that can be tried")
        planned = (await run_in_threadpool(setups.look, setup_id, may_code)).device(wanted.device)
        found = _planned(planned).tried if planned is not None else None
        if found is None:
            raise refuse(409, "It was changed while it was tried")
        return found

    @api.post(
        "/setups/{setup_id}/add",
        summary="Add all of it, or nothing",
        description="Its devices aren't active yet: see /setups/{setup_id}/activate. While its hardware is being "
        "changed this is what changes it.",
        tags=tags,
    )
    async def add_setup(request: Request, setup_id: str) -> SetupOut:
        user = await edits(request)
        try:
            added, changed = await run_in_threadpool(setups.add_or_swap, setup_id, user.may(Permission.EDIT_CODE))
        except CantAdd as error:
            raise refuse(400, "Nothing was added", errors=error.problems) from None
        for device_id in changed:
            await daemon.reload(device_id)
        arranged()
        return await shown(added)

    @api.post(
        "/setups/{setup_id}/activate",
        summary="Activate the devices it added",
        description="What's read and switched comes first. One that can't be activated doesn't hold up the others. "
        "A device that was there before stays as it is.",
        tags=tags,
    )
    async def activate_setup(request: Request, setup_id: str) -> ActivatedOut:
        await user_of(request, Permission.EDIT_CONTROLLERS)
        info = await run_in_threadpool(setups.get, setup_id)
        added = await run_in_threadpool(setups.added, info)
        problems = await operate.activate_all(daemon, devices, registry, added)
        arranged()
        return ActivatedOut(problems=problems)

    @api.post(
        "/setups/{setup_id}/equipment",
        summary="Begin to change a piece of its hardware",
        description="Then answer that question with another one, look at the plan, and add it: everything of the setup "
        "that used the one before uses the new one. /setups/{setup_id}/forget gives it up.",
        tags=tags,
    )
    async def change_equipment(request: Request, setup_id: str, wanted: SwapIn) -> SetupOut:
        await edits(request)
        return await shown(await run_in_threadpool(setups.begin_swap, setup_id, wanted.question))

    @api.post(
        "/setups/{setup_id}/exchange",
        summary="Exchange two of its outputs",
        description="Everything of the setup that uses the one uses the other. To see what an output is, switch it on "
        "for some seconds with /channels/{channel_id}/set.",
        tags=tags,
    )
    async def exchange_outputs(request: Request, setup_id: str, wanted: ExchangeIn) -> SetupOut:
        await edits(request)
        info, changed = await run_in_threadpool(setups.exchange, setup_id, *wanted.questions, wanted.connected)
        for device_id in changed:
            await daemon.reload(device_id)
        arranged()
        return await shown(info)

    @api.post("/setups/{setup_id}/parts", summary="Begin to set up more of its parts", tags=tags)
    async def more_parts(request: Request, setup_id: str, wanted: MoreParts) -> SetupOut:
        await edits(request)
        return await shown(await run_in_threadpool(setups.begin_more, setup_id, wanted.parts))

    @api.delete(
        "/setups/{setup_id}",
        summary="Delete what it added, or give it up",
        description="Before it's added nothing is there to delete. When something else uses what goes, the answer is "
        "409 with what does, unless `clear_uses` is true: those options are emptied then.",
        tags=tags,
    )
    async def delete_setup(
        request: Request,
        setup_id: str,
        part: Annotated[list[str] | None, Query(description="Only these parts. Left out: all of it")] = None,
        clear_uses: bool = False,
    ) -> GoneOut:
        await edits(request)
        info = await run_in_threadpool(setups.get, setup_id)
        if info.added_at is None:
            await run_in_threadpool(setups.forget, setup_id)
            return GoneOut(devices=[], dashboards=[], staying=[], methods=[], methods_staying=[])
        if part is not None and not set(part) <= set(info.parts):
            raise refuse(400, "It hasn't all of these parts")
        gone = await run_in_threadpool(setups.remove, setup_id, part, clear_uses)
        for device in gone.devices:
            await daemon.reload(device.id)
        for owner in dict.fromkeys(use.owner_id for use in gone.uses if use.owner_kind == "device"):
            await daemon.reload(owner)
        arranged()
        return _gone(gone)

    @api.post(
        "/setups/{setup_id}/forget",
        status_code=204,
        summary="Give up the parts that are being set up",
        description="What's there stays.",
        tags=tags,
    )
    async def forget_draft(request: Request, setup_id: str) -> Response:
        await edits(request)
        await run_in_threadpool(setups.forget, setup_id)
        return Response(status_code=204)
