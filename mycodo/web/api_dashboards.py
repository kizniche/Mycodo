"""The API's addresses for dashboards and their widgets.

Reading needs the permission to see measurements, as looking at a dashboard does. Changing one needs the permission
to edit settings.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, StrictInt
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.measurements import MeasurementStore, StoreError
from mycodo.registry import Registry
from mycodo.services import DashboardInfo, DashboardService, DeviceService, UserInfo, WidgetInfo
from mycodo.services.dashboards import PHONE_HEIGHTS, ROW_HEIGHTS
from mycodo.services.devices import UNSET
from mycodo.web import graphs
from mycodo.web.dashboards import WIDTH, values_of
from mycodo.widgets import COLUMNS, WIDGETS


class _Taken(BaseModel):
    model_config = {"extra": "forbid"}


class Place(_Taken):
    x: StrictInt = Field(description=f"Its first column, from 0. The grid has {COLUMNS}")
    y: StrictInt = Field(description="Its first row, from 0")
    width: StrictInt = Field(description="In columns")
    height: StrictInt = Field(description="In rows")

    @property
    def as_given(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.width, self.height


class OnPhone(_Taken):
    """What a phone does with a widget. Its place there is in the dashboard's `phone_order`."""

    height: StrictInt | None = Field(
        default=None, description=f"{PHONE_HEIGHTS[0]} to {PHONE_HEIGHTS[1]} pixels. null: as high as what it shows"
    )
    hidden: bool = Field(default=False, description="Whether it's left out")


class WidgetOut(BaseModel):
    id: str
    dashboard: str
    kind: str = Field(description="An id of /widget_kinds")
    name: str
    place: Place
    phone: OnPhone
    options: dict[str, Any]


class DashboardOut(BaseModel):
    id: str
    name: str
    row_height: int = Field(description="How high a row of its grid is, in pixels")


class DashboardWithWidgets(DashboardOut):
    widgets: list[WidgetOut] = Field(description="From the top, and from left to right")
    phone_order: list[str] = Field(
        description="The ids of the widgets in the order a phone shows them, also of those that are left out there"
    )


class WidgetKindOut(BaseModel):
    id: str
    name: str
    description: str
    width: int = Field(description="In columns, when it's added without a place")
    height: int = Field(description="In rows, when it's added without a place")
    options: list[dict[str, Any]] = Field(description="The options it has, in the form modules declare theirs")


class DashboardIn(_Taken):
    name: str


class DashboardChange(_Taken):
    name: str | None = None
    row_height: StrictInt | None = Field(default=None, description=f"{ROW_HEIGHTS[0]} to {ROW_HEIGHTS[1]} pixels")
    after: str | None = Field(
        default=None, description="The dashboard to put it after. null: first. Left out: it stays where it is"
    )
    phone_order: list[str] | None = Field(
        default=None,
        description="The ids of its widgets in the order a phone shows them. Those that aren't in it come last. "
        "null: the order follows the grid. Left out: it stays as it is",
    )


class DashboardCopy(_Taken):
    name: str | None = Field(default=None, description="Left out: the name with (copy)")


class WidgetIn(_Taken):
    kind: str
    name: str = ""
    options: dict[str, Any] = Field(default_factory=dict, description="Left out: each has its default")
    place: Place | None = Field(default=None, description="Left out: below the others, as large as its kind is")
    phone: OnPhone | None = None


class WidgetChange(_Taken):
    name: str | None = None
    options: dict[str, Any] | None = Field(default=None, description="Those given change. The rest stay")
    place: Place | None = None
    phone: OnPhone | None = Field(default=None, description="What's given in it changes. The rest stays")


class ValuesOut(BaseModel):
    begin: int = Field(alias="from", description="Milliseconds since 1970, as all times here")
    end: int = Field(alias="to")
    every: int = Field(description="Seconds one point stands for, where a line has a band")
    axes: list[dict[str, Any]]
    lines: list[dict[str, Any]] = Field(
        description="Each with its points: a time and a value, null where nothing was measured. A line with more "
        "values than the width has room for has averages, and a band: a time, the lowest and the highest"
    )
    marks: list[dict[str, Any]] = Field(description="The marked values, by the number of their axis")
    missing: int = Field(description="How many of its measurements aren't there any more")


def _widget(info: WidgetInfo) -> WidgetOut:
    return WidgetOut(
        id=info.id,
        dashboard=info.dashboard_id,
        kind=info.kind,
        name=info.name,
        place=Place(x=info.x, y=info.y, width=info.width, height=info.height),
        phone=OnPhone(height=info.phone_height, hidden=info.phone_hidden),
        options=info.options,
    )


def _whole(info: DashboardInfo) -> DashboardWithWidgets:
    return DashboardWithWidgets(
        id=info.id,
        name=info.name,
        row_height=info.row_height,
        widgets=[_widget(one) for one in info.widgets],
        phone_order=info.phone_order,
    )


def add_dashboards(
    api: FastAPI,
    dashboards: DashboardService,
    devices: DeviceService,
    registry: Registry,
    store: Callable[[], MeasurementStore | None],
    user_of: Callable[..., Awaitable[UserInfo]],
    refuse: Callable[[int, str], Exception],
) -> None:
    """Adds the addresses for dashboards to the API.

    :param store: gives where past values are read from, or None when InfluxDB isn't set up
    :param refuse: makes the API's error of a status and what to say
    """

    async def looks(request: Request) -> None:
        await user_of(request, Permission.VIEW_STATS)

    async def edits(request: Request) -> None:
        await user_of(request, Permission.EDIT_SETTINGS, Permission.VIEW_STATS)

    @api.get("/dashboards", summary="The dashboards, in their order", tags=["Dashboards"])
    async def list_dashboards(request: Request) -> list[DashboardOut]:
        await looks(request)
        found = await run_in_threadpool(dashboards.all)
        return [DashboardOut(id=one.id, name=one.name, row_height=one.row_height) for one in found]

    @api.post("/dashboards", status_code=201, summary="Add a dashboard, last", tags=["Dashboards"])
    async def add_dashboard(request: Request, wanted: DashboardIn) -> DashboardWithWidgets:
        await edits(request)
        return _whole(await run_in_threadpool(dashboards.add, wanted.name))

    @api.get("/dashboards/{dashboard_id}", summary="One dashboard, with its widgets", tags=["Dashboards"])
    async def get_dashboard(request: Request, dashboard_id: str) -> DashboardWithWidgets:
        await looks(request)
        return _whole(await run_in_threadpool(dashboards.get, dashboard_id))

    @api.patch("/dashboards/{dashboard_id}", summary="Rename a dashboard, or move it", tags=["Dashboards"])
    async def change_dashboard(request: Request, dashboard_id: str, change: DashboardChange) -> DashboardWithWidgets:
        await edits(request)

        def apply() -> DashboardInfo:
            info = dashboards.update(
                dashboard_id,
                name=UNSET if change.name is None else change.name,
                row_height=UNSET if change.row_height is None else change.row_height,
            )
            if "phone_order" in change.model_fields_set:
                info = dashboards.arrange_phone(dashboard_id, order=change.phone_order or [])
            return dashboards.move(dashboard_id, change.after).dashboard if "after" in change.model_fields_set else info

        return _whole(await run_in_threadpool(apply))

    @api.delete(
        "/dashboards/{dashboard_id}",
        status_code=204,
        summary="Delete a dashboard with its widgets",
        description="What it shows stays. A login that opened it opens the first dashboard from then on.",
        tags=["Dashboards"],
    )
    async def delete_dashboard(request: Request, dashboard_id: str) -> Response:
        await edits(request)
        await run_in_threadpool(dashboards.delete, dashboard_id)
        return Response(status_code=204)

    @api.post(
        "/dashboards/{dashboard_id}/copy",
        status_code=201,
        summary="Make another dashboard like this one, after it",
        tags=["Dashboards"],
    )
    async def copy_dashboard(
        request: Request, dashboard_id: str, wanted: DashboardCopy | None = None
    ) -> DashboardWithWidgets:
        await edits(request)
        return _whole(await run_in_threadpool(dashboards.copy, dashboard_id, wanted.name if wanted else None))

    @api.get("/widget_kinds", summary="The kinds of widget a dashboard can have", tags=["Dashboards"])
    async def widget_kinds(request: Request) -> list[WidgetKindOut]:
        await looks(request)
        return [
            WidgetKindOut(
                id=one.id,
                name=one.name,
                description=one.description,
                width=one.width,
                height=one.height,
                options=[dict(option) for option in one.options],
            )
            for one in WIDGETS.values()
        ]

    @api.post("/dashboards/{dashboard_id}/widgets", status_code=201, summary="Add a widget", tags=["Dashboards"])
    async def add_widget(request: Request, dashboard_id: str, wanted: WidgetIn) -> WidgetOut:
        await edits(request)
        place = wanted.place.as_given if wanted.place else None
        phone = wanted.phone.model_dump() if wanted.phone else None
        return _widget(
            await run_in_threadpool(
                dashboards.add_widget, dashboard_id, wanted.kind, wanted.name, wanted.options, place, phone
            )
        )

    @api.get("/widgets/{widget_id}", summary="One widget", tags=["Dashboards"])
    async def get_widget(request: Request, widget_id: str) -> WidgetOut:
        await looks(request)
        return _widget(await run_in_threadpool(dashboards.widget, widget_id))

    @api.patch("/widgets/{widget_id}", summary="Change a widget, or move it on its dashboard", tags=["Dashboards"])
    async def change_widget(request: Request, widget_id: str, change: WidgetChange) -> WidgetOut:
        await edits(request)

        given = change.phone.model_dump(exclude_unset=True) if change.phone else {}

        def apply() -> WidgetInfo:
            return dashboards.update_widget(
                widget_id,
                name=UNSET if change.name is None else change.name,
                options=UNSET if change.options is None else {**dashboards.widget(widget_id).options, **change.options},
                place=UNSET if change.place is None else change.place.as_given,
                phone_height=given.get("height", UNSET),
                phone_hidden=given.get("hidden", UNSET),
            )

        return _widget(await run_in_threadpool(apply))

    @api.delete("/widgets/{widget_id}", status_code=204, summary="Remove a widget", tags=["Dashboards"])
    async def delete_widget(request: Request, widget_id: str) -> Response:
        await edits(request)
        await run_in_threadpool(dashboards.delete_widget, widget_id)
        return Response(status_code=204)

    @api.post(
        "/widgets/{widget_id}/copy",
        status_code=201,
        summary="Make another widget like this one, below the others",
        tags=["Dashboards"],
    )
    async def copy_widget(request: Request, widget_id: str) -> WidgetOut:
        await edits(request)
        return _widget(await run_in_threadpool(dashboards.copy_widget, widget_id))

    @api.get(
        "/widgets/{widget_id}/values",
        summary="What a graph draws",
        description="From `start` to `end`, in seconds since 1970. Without them it's up to now, for `span` seconds "
        "or as long as the graph is set to. Values are in the units they're shown in.",
        tags=["Dashboards"],
    )
    async def widget_values(
        request: Request,
        widget_id: str,
        start: float | None = None,
        end: float | None = None,
        span: float | None = None,
        width: int = Query(default=WIDTH, description="How many pixels wide it's drawn: about half as many points"),
    ) -> ValuesOut:
        await looks(request)
        info = await run_in_threadpool(dashboards.widget, widget_id)
        if info.kind != "graph":
            raise refuse(400, "That widget isn't a graph")
        read = store()
        if read is None:
            raise refuse(503, "InfluxDB isn't set up, so there are no past values")
        known = graphs.measured_by_id(await run_in_threadpool(devices.all))
        try:
            found = await values_of(read, registry.units, known, info, start, end, span, width)
        except graphs.NotATime:
            raise refuse(400, graphs.NOT_A_TIME) from None
        except StoreError as error:
            raise refuse(503, f"InfluxDB didn't give the values: {error}") from None
        return ValuesOut.model_validate(found)
