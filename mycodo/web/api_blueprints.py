"""The API's addresses for Blueprints, and for what's set up with one.

A setup begins as a draft: its answers are given, its plan says what would be added, and nothing is there until it's
added. Reading needs the permission to see settings, and everything else the one to edit them. Trying and activating
need the one to edit controllers too.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.registry import Registry
from mycodo.registry.blueprints import Blueprint
from mycodo.services import DeviceService, NotFound, UserInfo
from mycodo.services.setups import ADD, OUT, USE, CantAdd, Going, Plan, Planned, SetupInfo, SetupService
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
    questions: list[dict[str, Any]] = Field(
        description="Asked whatever is chosen, in the form modules declare their options"
    )
    parts: list[PartOut] = Field(description="Empty when it comes as a whole")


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
    devices: dict[str, str] = Field(description="The ids of its devices, by their names in the Blueprint")
    dashboards: list[str] = Field(description="The ids of its dashboards")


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
        'options, or a new one: {"new": "<module>", "channel": 0}',
    )
    devices: dict[str, DeviceChoice] | None = Field(default=None, description="By their names in the plan")


class SetupChange(_Taken):
    name: str | None = None
    parts: list[str] | None = None
    answers: dict[str, Any] | None = Field(default=None, description="Those given change. The rest stay")
    devices: dict[str, DeviceChoice] | None = Field(default=None, description="Those given change. The rest stay")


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


class PlannedDashboardOut(BaseModel):
    name: str
    widgets: list[dict[str, Any]]


class PlanOut(BaseModel):
    ready: bool = Field(description="Whether it can be added as it is")
    problems: dict[str, str] = Field(description="What's in the way, by the question or the device. By nothing: all")
    questions: list[dict[str, Any]] = Field(description="Those that are asked, given the parts")
    answers: dict[str, Any]
    devices: list[PlannedOut]
    dashboards: list[PlannedDashboardOut]


class ActivatedOut(BaseModel):
    problems: dict[str, str] = Field(description="Those that couldn't be activated, by their ids, with why")


class GoneOut(BaseModel):
    devices: list[str]
    dashboards: list[str]
    staying: list[str] = Field(
        description="Those of its devices that stay: another part uses them, or they were there before"
    )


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


def _setup(info: SetupInfo) -> SetupOut:
    return SetupOut(
        id=info.id,
        blueprint=info.blueprint_id,
        blueprint_version=info.blueprint_version,
        name=info.name,
        added_at=info.added_at,
        parts=info.parts,
        being_set_up=None if info.draft is None else list(info.draft.get("parts", ())),
        devices={one.name: one.device_id for one in info.pieces if one.device_id},
        dashboards=[one.dashboard_id for one in info.pieces if one.dashboard_id],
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
    return PlanOut(
        ready=not plan.problems,
        problems=plan.problems,
        questions=_plain(plan.questions),
        answers=plan.answers,
        devices=[_planned(one) for one in plan.devices],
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
    )


def add_blueprints(
    api: FastAPI,
    setups: SetupService,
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

    def give(setup_id: str, wanted: SetupIn | SetupChange, edit_code: bool) -> SetupInfo:
        if wanted.name is not None or wanted.parts is not None or wanted.answers is not None:
            setups.answer(setup_id, name=wanted.name, parts=wanted.parts, answers=wanted.answers)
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

    @api.get("/setups", summary="What's set up with a Blueprint, or being set up", tags=tags)
    async def list_setups(request: Request) -> list[SetupOut]:
        await sees(request)
        return [_setup(one) for one in await run_in_threadpool(setups.all)]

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

        return _setup(await run_in_threadpool(begin))

    @api.get("/setups/{setup_id}", summary="One setup", tags=tags)
    async def get_setup(request: Request, setup_id: str) -> SetupOut:
        await sees(request)
        return _setup(await run_in_threadpool(setups.get, setup_id))

    @api.patch("/setups/{setup_id}", summary="Answer its questions, before it's added", tags=tags)
    async def change_setup(request: Request, setup_id: str, change: SetupChange) -> SetupOut:
        user = await edits(request)
        return _setup(await run_in_threadpool(give, setup_id, change, user.may(Permission.EDIT_CODE)))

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
        description="Its devices aren't active yet: see /setups/{setup_id}/activate.",
        tags=tags,
    )
    async def add_setup(request: Request, setup_id: str) -> SetupOut:
        user = await edits(request)
        try:
            added = await run_in_threadpool(setups.add, setup_id, user.may(Permission.EDIT_CODE))
        except CantAdd as error:
            raise refuse(400, "Nothing was added", errors=error.problems) from None
        arranged()
        return _setup(added)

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

    @api.post("/setups/{setup_id}/parts", summary="Begin to set up more of its parts", tags=tags)
    async def more_parts(request: Request, setup_id: str, wanted: MoreParts) -> SetupOut:
        await edits(request)
        return _setup(await run_in_threadpool(setups.begin_more, setup_id, wanted.parts))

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
            return GoneOut(devices=[], dashboards=[], staying=[])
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
