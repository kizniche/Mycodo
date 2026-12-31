"""The API's addresses for methods: schedules and programs.

Values go in and out in the storage unit of the method's kind of measurement. Reading needs the
permission to see settings, changing the one to edit them.
"""

import datetime
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.responses import Response
from pydantic import AwareDatetime, BaseModel, Field
from starlette.concurrency import run_in_threadpool

from mycodo import methods as calculation
from mycodo.db import Permission
from mycodo.methods import Program, TooMuchToDraw
from mycodo.services import MethodInfo, MethodService, UserInfo
from mycodo.services.devices import UNSET
from mycodo.web.daemon import DaemonClient
from mycodo.zone import system_zone, zone_named


class _Taken(BaseModel):
    model_config = {"extra": "forbid"}


class LaidOut(BaseModel):
    id: str
    how: str = Field(description="times: it scales this method. plus: it shifts it")
    method: str = Field(description="The method that's laid over this one")
    name: str = Field(description="That method's name. Empty: it isn't there any more")
    finished: str = Field(description="What this method gives once that one has finished: last, or finished")


class MethodOut(BaseModel):
    id: str
    type: str = Field(description="schedule: points that repeat by the clock. program: steps that run in order")
    name: str
    settings: dict[str, Any] = Field(description="What its values are, and what its type has beside")
    rows: list[dict[str, Any]] = Field(description="Its points or steps in order, each with its id")
    laid: list[LaidOut] = Field(description="The methods laid over it")
    fault: str = Field(
        description="Why it can't be used as it is. Empty: it can. A change that would make a sound method "
        "unsound is refused; one that was unsound already is changed all the same, and this says what's left"
    )


class MethodIn(_Taken):
    type: Literal["schedule", "program"]
    name: str
    settings: dict[str, Any] = Field(default_factory=dict, description="Left out: each has its default")


class MethodChange(_Taken):
    name: str | None = None
    settings: dict[str, Any] | None = Field(default=None, description="Those given change. The rest stay")


class MethodCopy(_Taken):
    name: str | None = Field(default=None, description="Left out: the name with (copy)")


class RowIn(_Taken):
    options: dict[str, Any] = Field(default_factory=dict)
    after: str | None = Field(default=None, description="The row to put it after. null: first. Left out: last")


class RowChange(_Taken):
    options: dict[str, Any] | None = Field(default=None, description="Those given change. The rest stay")
    after: str | None = Field(
        default=None, description="The row to put it after. null: first. Left out: it stays where it is"
    )


class LaidIn(_Taken):
    how: str = Field(description="times or plus")
    method: str
    finished: str = "last"


class LaidChange(_Taken):
    how: str | None = None
    finished: str | None = None


class MethodUseOut(BaseModel):
    by: str = Field(description="The name of what uses it")
    kind: str = Field(description="device or method")
    id: str
    option: str


class StretchOut(BaseModel):
    begin: datetime.datetime
    end: datetime.datetime
    lowest: float | None
    highest: float | None


class CurveOut(BaseModel):
    points: list[tuple[datetime.datetime, float | bool | None]] | None = Field(
        default=None, description="Moments and what it gives there, null for no value. A line between two is straight"
    )
    band: list[StretchOut] | None = Field(
        default=None,
        description="In place of points, for a stretch with too many to draw: the lowest and highest in each part",
    )


def _out(info: MethodInfo) -> MethodOut:
    return MethodOut(
        id=info.id,
        type=info.type,
        name=info.name,
        settings=info.settings,
        rows=[{"id": row.id, **row.options} for row in info.rows],
        laid=[
            LaidOut(id=entry.id, how=entry.how, method=entry.method, name=entry.method_name, finished=entry.finished)
            for entry in info.laid
        ],
        fault=info.fault,
    )


def add_methods(
    api: FastAPI,
    methods: MethodService,
    daemon: DaemonClient,
    user_of: Callable[..., Awaitable[UserInfo]],
    refuse: Callable[[int, str], Exception],
) -> None:
    """Adds the addresses for methods to the API.

    :param refuse: makes the API's error of a status and what to say
    """

    async def changed(request: Request, change: Callable[..., MethodInfo], *given: Any) -> MethodOut:
        # The answer is the method as it is then: for a role that may change settings and see them
        await user_of(request, Permission.EDIT_SETTINGS, Permission.VIEW_SETTINGS)
        info = await run_in_threadpool(change, *given)
        # What uses it goes by it as it is now
        await daemon.method_changed(info.id)
        return _out(info)

    @api.get("/methods", summary="The methods, in their order", tags=["Methods"])
    async def list_methods(request: Request) -> list[MethodOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        return [_out(info) for info in await run_in_threadpool(methods.all)]

    @api.post("/methods", status_code=201, summary="Add a schedule or a program", tags=["Methods"])
    async def add_method(request: Request, wanted: MethodIn) -> MethodOut:
        return await changed(request, methods.add, wanted.type, wanted.name, wanted.settings)

    @api.get("/methods/{method_id}", summary="One method", tags=["Methods"])
    async def get_method(request: Request, method_id: str) -> MethodOut:
        await user_of(request, Permission.VIEW_SETTINGS)
        return _out(await run_in_threadpool(methods.get, method_id))

    @api.patch("/methods/{method_id}", summary="Rename a method, or change its settings", tags=["Methods"])
    async def change_method(request: Request, method_id: str, change: MethodChange) -> MethodOut:
        def apply() -> MethodInfo:
            return methods.change(method_id, name=change.name, settings=change.settings)

        return await changed(request, apply)

    @api.delete(
        "/methods/{method_id}",
        status_code=204,
        summary="Delete a method",
        description="Refused with 409 while a Function, a step of a program or another method uses it. The "
        "methods it holds itself stay.",
        tags=["Methods"],
    )
    async def delete_method(request: Request, method_id: str) -> Response:
        await user_of(request, Permission.EDIT_SETTINGS)
        await run_in_threadpool(methods.delete, method_id)
        await daemon.method_changed(method_id)
        return Response(status_code=204)

    @api.post(
        "/methods/{method_id}/copy", status_code=201, summary="Make another method like this one", tags=["Methods"]
    )
    async def copy_method(request: Request, method_id: str, wanted: MethodCopy | None = None) -> MethodOut:
        return await changed(request, methods.copy, method_id, wanted.name if wanted else None)

    @api.put(
        "/methods/{method_id}/rows",
        summary="These are its points or steps",
        description="All of them at once, in this order, checked as a whole. One with an id of the method's "
        "keeps its row, so a program that's running stays in its step. One without is new, and those not "
        "listed go: sent without ids, every step is new, and a program that's running in one of them begins "
        "the step that's then at its number anew.",
        tags=["Methods"],
    )
    async def set_rows(request: Request, method_id: str, rows: list[dict[str, Any]]) -> MethodOut:
        return await changed(request, methods.set_rows, method_id, rows)

    @api.post("/methods/{method_id}/rows", status_code=201, summary="Add a point or a step", tags=["Methods"])
    async def add_row(request: Request, method_id: str, wanted: RowIn) -> MethodOut:
        after = wanted.after if "after" in wanted.model_fields_set else UNSET
        return await changed(request, methods.add_row, method_id, wanted.options, after)

    @api.patch("/methods/{method_id}/rows/{row_id}", summary="Change or move a point or a step", tags=["Methods"])
    async def change_row(request: Request, method_id: str, row_id: str, change: RowChange) -> MethodOut:
        # Both at once, checked as it is after both: a point given another time and another place
        after = change.after if "after" in change.model_fields_set else UNSET
        return await changed(request, methods.change_row, method_id, row_id, change.options, after)

    @api.delete("/methods/{method_id}/rows/{row_id}", summary="Delete a point or a step", tags=["Methods"])
    async def delete_row(request: Request, method_id: str, row_id: str) -> MethodOut:
        return await changed(request, methods.delete_row, method_id, row_id)

    @api.post(
        "/methods/{method_id}/laid",
        status_code=201,
        summary="Lay another method over this one: it scales or shifts it",
        tags=["Methods"],
    )
    async def lay(request: Request, method_id: str, wanted: LaidIn) -> MethodOut:
        return await changed(request, methods.lay, method_id, wanted.how, wanted.method, wanted.finished)

    @api.patch("/methods/{method_id}/laid/{entry_id}", summary="Change how a method is laid over", tags=["Methods"])
    async def change_laid(request: Request, method_id: str, entry_id: str, change: LaidChange) -> MethodOut:
        def apply() -> MethodInfo:
            return methods.change_laid(method_id, entry_id, how=change.how, finished=change.finished)

        return await changed(request, apply)

    @api.delete("/methods/{method_id}/laid/{entry_id}", summary="Take away a method that's laid over", tags=["Methods"])
    async def unlay(request: Request, method_id: str, entry_id: str) -> MethodOut:
        return await changed(request, methods.unlay, method_id, entry_id)

    @api.get("/methods/{method_id}/used_by", summary="What uses a method", tags=["Methods"])
    async def used_by(request: Request, method_id: str) -> list[MethodUseOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        uses = await run_in_threadpool(methods.used_by, method_id)
        return [
            MethodUseOut(by=use.owner_name, kind=use.owner_kind, id=use.owner_id, option=use.option) for use in uses
        ]

    @api.get(
        "/methods/{method_id}/curve",
        summary="What a method gives between two moments, to draw it",
        description="A schedule is drawn as it goes by the clock in the zone. A program is drawn as it would "
        "go when started at `start`, each day beginning at that time of day, and with what's measured at each "
        "step's value at once. For a stretch with too many "
        "points to draw one by one, the answer has `band` in place of `points`. `begin`, `end` and `start` "
        "have their offset; in an address its + is written %2B.",
        tags=["Methods"],
    )
    async def curve(
        request: Request,
        method_id: str,
        begin: AwareDatetime,
        end: AwareDatetime,
        zone: str | None = None,
        start: AwareDatetime | None = None,
    ) -> CurveOut:
        await user_of(request, Permission.VIEW_SETTINGS)
        found = system_zone() if zone is None else zone_named(zone)
        if found is None:
            raise refuse(400, "That's no time zone. One is named like Europe/Berlin")
        if end <= begin:
            raise refuse(400, "The end is after the beginning")
        first, last = begin.astimezone(found), end.astimezone(found)
        starts = (start or begin).astimezone(found)

        def draw() -> CurveOut:
            method, held = methods.built(method_id)
            if isinstance(method, Program):
                method = calculation.as_if_there(method)
            record = calculation.begin(starts, now=False) if isinstance(method, Program) else None
            try:
                points = calculation.curve(method, first, last, starts, methods=held, record=record)
                return CurveOut(points=points)
            except TooMuchToDraw:
                pass
            try:
                band = calculation.band(method, first, last, starts, methods=held, record=record)
            except TooMuchToDraw:
                raise refuse(400, "That's too long a stretch to draw. Ask for a shorter one") from None
            return CurveOut(
                band=[
                    StretchOut(begin=each.begin, end=each.end, lowest=each.lowest, highest=each.highest)
                    for each in band
                ]
            )

        return await run_in_threadpool(draw)
