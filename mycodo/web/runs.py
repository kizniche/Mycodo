"""The pages of a program's runs: what happened in each, step by step, and what was measured in it.

What happened comes from the log that the daemon writes (``mycodo.services.runs``), and what was measured from the
stored values, looked up as a page is opened.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.measurements import Function, MeasurementStore, StoreError
from mycodo.methods import Ended
from mycodo.module.program import RUN_MODULE
from mycodo.services import DeviceInfo, LoginInfo, NotFound, ServiceError
from mycodo.services.runs import Entry, Over, RunInfo, RunLog, What
from mycodo.text import lasts, tidy
from mycodo.units import Units
from mycodo.web import graphs
from mycodo.web.devices import Site
from mycodo.web.methods import Shown

# Steps on a run's page, the newest, and runs on the page of its Function
STEPS_MOST, NEWEST = 100, 5
# One window from 1970 to 2070, cut off at the two ends of what's asked for: the value of all of that time
ALL_OF_IT = timedelta(days=36525)
# Questions to the store at a time
AT_ONCE = 4
NO_STORE = "What was measured isn't here: Mycodo has no InfluxDB to read it from."


@dataclass(frozen=True)
class Happening:
    at: datetime
    text: str


@dataclass
class StepRow:
    """One time that a run was in a step."""

    number: int
    round: int
    name: str
    began: datetime
    ended: datetime | None = None
    # What ended it, in words
    how: str = ""
    # What it was to be at, and how long the program has it and how long it was, in words
    value: str = ""
    planned: str = ""
    lasted: str = ""
    # Lowest, average and highest of each measurement of the run, in words, and nothing where it has no values
    measured: list[tuple[str, ...]] = field(default_factory=list)
    happened: list[Happening] = field(default_factory=list)


@dataclass(frozen=True)
class ShownRun:
    """A run in the list of them."""

    info: RunInfo
    # How long it was, or has been until now, and how it was over
    lasted: str
    how: str


@dataclass(frozen=True)
class Series:
    """A measurement that a run went by, as its page has it."""

    id: str
    name: str
    symbol: str
    convert: Callable[[float], float | None]


HOW_OVER = {Over.FINISHED: "Finished", Over.AGAIN: "Begun anew", Over.OFF: "Deactivated"}


def shown_run(info: RunInfo, now: datetime) -> ShownRun:
    how = HOW_OVER.get(Over(info.how), "") if info.how in set(Over) else "Running"
    return ShownRun(info, lasts(_rounded(((info.ended or now) - info.began).total_seconds())), how)


def _rounded(seconds: float) -> float:
    """Seconds as they're read of something that's over: the seconds only where it was shorter than an hour."""
    seconds = max(seconds, 0.0)
    return round(seconds) if seconds < 3600 else round(seconds / 60) * 60.0


def _ended(entry: Entry) -> str:
    """What ended a step, in words."""
    how, by = entry.more.get("how"), str(entry.more.get("by") or "")
    said: dict[str, str] = {
        Ended.TIME: "Over, its time was up",
        Ended.REACHED: "Over, it was at its value",
        Ended.DONE: f'Over, since "{by}" was done',
        Ended.SENSOR: f'Over, since "{by}" was done, by the measurement',
        Ended.NEXT: 'Over, by "Next step"',
        Ended.LONGEST: "Over, it lasted the longest it can",
        Ended.PROGRAM: "Over, with the program",
    }
    return said.get(str(how), "Over")


def _others(units: Units, run: RunInfo) -> dict[str, tuple[str, Shown]]:
    """The program's other values: what each is called, and how it's shown, by its ID."""
    listed = run.settings.get("others") or []
    return {str(one.get("id")): (str(one.get("name") or ""), Shown.of(units, one)) for one in listed}


def in_words(units: Units, run: RunInfo, entry: Entry) -> str:
    """Something that happened, in a line. Nothing for what the table of the steps says already."""
    more = entry.more
    seconds = lasts(_rounded(float(more["seconds"]))) if more.get("seconds") else ""
    match entry.what:
        case What.REACHED:
            return "At its value"
        case What.LATE:
            return "Not at its value in the time it should be"
        case What.DONE:
            by = (
                ", by the measurement"
                if more.get("sensor")
                else ", once the step was over"
                if more.get("later")
                else ""
            )
            return f"Done: {more.get('task') or 'something to do'}{by}"
        case What.WAITS:
            return "Waits for what's to do" if more.get("task") else 'Waits for "Next step"'
        case What.FROZEN:
            return "Frozen"
        case What.STOPPED:
            return "Stopped"
        case What.TOO_LONG:
            return "Stands: it lasted the longest it can"
        case What.OFF:
            return f"Mycodo was off for {seconds}" if seconds else "Mycodo was off"
        case What.GOES_ON:
            return "Goes on"
        case What.MORE_TIME:
            less = float(more.get("seconds") or 0.0) < 0
            return f"{lasts(-float(more['seconds']))} less" if less else f"{seconds} more"
        case What.MOVED:
            return "Put elsewhere by hand"
        case What.PROGRAM:
            return f"Goes by {more['program']} as it is now" if more.get("program") else "The program was changed"
        case What.SET:
            name, shown = _others(units, run).get(str(more.get("value") or ""), ("", Shown.of(units, run.settings)))
            its = name or "Its value"
            if more.get("back"):
                return f"{its}: back to the program's"
            to = "off" if more.get("to") is None else shown.values.text(more["to"])
            return f"{its} set by hand: {to}{f' for {seconds}' if seconds else ''}"
    return ""


def steps_of(
    units: Units, run: RunInfo, entries: Sequence[Entry], now: datetime
) -> tuple[list[StepRow], list[Happening]]:
    """Each time that a run was in a step, the oldest first, with what happened in it, and what happened before the
    first of those that are known."""
    values, others = Shown.of(units, run.settings).values, _others(units, run)
    rows: list[StepRow] = []
    first: list[Happening] = []
    here: StepRow | None = None
    for entry in entries:
        if entry.what == What.BEGINS:
            if here is not None and here.ended is None:
                here.ended, here.how = entry.at, "Left"
            here = StepRow(entry.step, entry.round, entry.name, entry.at)
            own = values.text(entry.more["value"]) if entry.more.get("value") is not None else ""
            its = entry.more.get("others") or {}
            said = [f"{name} {shown.values.text(its[one])}" for one, (name, shown) in others.items() if one in its]
            here.value = ", ".join(one for one in (own, *said) if one)
            here.planned = lasts(float(entry.more["planned"])) if entry.more.get("planned") else ""
            rows.append(here)
            continue
        if entry.what == What.ENDS:
            if here is None or here.ended is not None or (here.number, here.round) != (entry.step, entry.round):
                # It passed while Mycodo was off, or it began before those that are kept
                entered = entry.more.get("entered")
                began = datetime.fromisoformat(entered) if entered else entry.at
                here = StepRow(entry.step, entry.round, entry.name, began)
                rows.append(here)
            here.ended, here.how = entry.at, _ended(entry)
            here.happened += [Happening(entry.at, f"Not done: {one}") for one in entry.more.get("undone") or ()]
            continue
        if text := in_words(units, run, entry):
            (here.happened if here is not None else first).append(Happening(entry.at, text))
    if here is not None and here.ended is None and run.ended is not None:
        here.ended, here.how = run.ended, "Over, with the run"
    for row in rows:
        row.lasted = lasts(_rounded(((row.ended or now) - row.began).total_seconds()))
    return rows, first


def series_of(units: Units, run: RunInfo, devices: Sequence[DeviceInfo]) -> list[Series]:
    """The measurements that a run went by and that are still there, without those that only say on and off."""
    known, found = graphs.measured_by_id(devices), []
    for each in run.measured:
        one = known.get(each)
        if one is not None and not graphs.is_on_off(one.measurement):
            _, symbol, convert = graphs.shown_in(units, one.measurement)
            found.append(Series(each, graphs.named(units, one), symbol, convert))
    return found


async def measure(store: MeasurementStore, rows: Sequence[StepRow], series: Sequence[Series], now: datetime) -> None:
    """Fill in what was measured in each step. Raises StoreError."""
    room = asyncio.Semaphore(AT_ONCE)

    async def one(row: StepRow, each: Series) -> tuple[str, ...]:
        found = []
        end = row.ended or now
        if end <= row.began:
            return ()
        for function in (Function.MIN, Function.MEAN, Function.MAX):
            async with room:
                points = await store.aggregate(each.id, row.began, end, ALL_OF_IT, function)
            value = each.convert(points[0].value) if points else None
            if value is None:
                return ()
            found.append(f"{tidy(value)} {each.symbol}".rstrip())
        return tuple(found)

    asked = [one(row, each) for row in rows for each in series]
    said = await asyncio.gather(*asked)
    for index, row in enumerate(rows):
        row.measured = list(said[index * len(series) : (index + 1) * len(series)])


def add_pages(app: FastAPI, site: Site, runs: RunLog, past_values: Callable[[], MeasurementStore | None]) -> None:
    units, base = site.registry.units, "/functions/{device_id}/runs"

    def find(device_id: str) -> DeviceInfo:
        try:
            device = site.devices.get(device_id)
        except ServiceError:
            raise site.refused("There's no such Function", 404) from None
        if device.module != RUN_MODULE:
            raise site.refused("There's no such Function", 404)
        return device

    def find_run(device_id: str, run_id: str) -> tuple[DeviceInfo, RunInfo]:
        device = find(device_id)
        try:
            run = runs.get(run_id)
        except NotFound:
            run = None
        if run is None or run.device_id != device.id:
            raise site.refused("There's no such run. It was deleted, or was the oldest of more than are kept", 404)
        return device, run

    def context(login: LoginInfo, device: DeviceInfo, **more: Any) -> dict[str, Any]:
        may = {
            "may_edit": login.user.may(Permission.EDIT_SETTINGS),
            "may_run": login.user.may(Permission.EDIT_CONTROLLERS),
        }
        return {"active": "/functions", "device": device, "here": f"/functions/{device.id}"} | may | more

    def listed(device_id: str, most: int | None = None) -> list[ShownRun]:
        now = datetime.now(UTC)
        return [shown_run(one, now) for one in runs.of_device(device_id, most)]

    async def sent(request: Request, permission: Permission) -> tuple[LoginInfo, Mapping[str, Any]]:
        login = await run_in_threadpool(site.logged_in, request, permission)
        form = await request.form()
        site.checked(request, login, str(form.get("csrf") or ""))
        return login, form

    async def run_page(
        request: Request, login: LoginInfo, device: DeviceInfo, run: RunInfo, problem: str = "", note: str | None = None
    ) -> Response:
        now = datetime.now(UTC)
        entries = await run_in_threadpool(runs.entries, run.id)
        rows, first = steps_of(units, run, entries, now)
        more, rows = max(len(rows) - STEPS_MOST, 0), rows[-STEPS_MOST:]
        series, store, unread = series_of(units, run, await run_in_threadpool(site.devices.all)), past_values(), ""
        if series and store is None:
            series, unread = [], NO_STORE
        elif series and store is not None:
            try:
                await measure(store, rows, series, now)
            except StoreError as error:
                series, unread = [], f"What was measured couldn't be read: {error}"
        shown = {"rows": rows, "first": first, "more": more, "series": series, "unread": unread}
        return site.page(
            request,
            "run.html",
            login,
            status=400 if problem else 200,
            **context(login, device, run=shown_run(run, now), problem=problem, note=note, **shown),
        )

    @app.get(base, response_class=HTMLResponse)
    async def run_list(request: Request, device_id: str, deleted: str = "") -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        device = await run_in_threadpool(find, device_id)
        note = "The run is deleted." if deleted else ""
        return site.page(
            request,
            "runs.html",
            login,
            **context(login, device, runs=await run_in_threadpool(listed, device.id), note=note),
        )

    @app.get(base + "/newest", response_class=HTMLResponse)
    async def newest(request: Request, device_id: str) -> Response:
        """The newest runs, for the page of their Function."""
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        device = await run_in_threadpool(find, device_id)
        found = await run_in_threadpool(listed, device.id, NEWEST)
        every = await run_in_threadpool(runs.count, device.id)
        return site.page(request, "partials/runs.html", login, **context(login, device, runs=found, every=every))

    @app.get(base + "/{run_id}", response_class=HTMLResponse)
    async def one_run(request: Request, device_id: str, run_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        device, run = await run_in_threadpool(find_run, device_id, run_id)
        return await run_page(request, login, device, run)

    @app.post(base + "/{run_id}/note", response_class=HTMLResponse)
    async def write_note(request: Request, device_id: str, run_id: str) -> Response:
        login, form = await sent(request, Permission.EDIT_CONTROLLERS)
        device, run = await run_in_threadpool(find_run, device_id, run_id)
        typed = str(form.get("note") or "").replace("\r\n", "\n")
        try:
            await run_in_threadpool(runs.write_note, run.id, typed)
        except ServiceError as error:
            if not login.user.may(Permission.VIEW_SETTINGS):
                raise site.refused(str(error), 400) from None
            return await run_page(request, login, device, run, str(error), typed)
        return RedirectResponse(f"/functions/{device.id}/runs/{run.id}", 303)

    @app.get(base + "/{run_id}/delete", response_class=HTMLResponse)
    async def delete_page(request: Request, device_id: str, run_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        device, run = await run_in_threadpool(find_run, device_id, run_id)
        return site.page(
            request, "run_delete.html", login, **context(login, device, run=shown_run(run, datetime.now(UTC)))
        )

    @app.post(base + "/{run_id}/delete", response_class=HTMLResponse)
    async def delete(request: Request, device_id: str, run_id: str) -> Response:
        await sent(request, Permission.EDIT_SETTINGS)
        device, run = await run_in_threadpool(find_run, device_id, run_id)
        try:
            await run_in_threadpool(runs.delete, run.id)
        except ServiceError as error:
            raise site.refused(str(error), 409) from None
        return RedirectResponse(f"/functions/{device.id}/runs?deleted=1", 303)
