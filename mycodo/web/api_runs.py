"""The API's addresses for the log of a program's runs. Reading needs the permission to see settings, writing a note the
one to run devices, and deleting a run the one to edit settings."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.services import DeviceService, UserInfo
from mycodo.services.runs import NOTE_MOST, RunInfo, RunLog, What


class RunOut(BaseModel):
    id: str
    device_id: str = Field(description="The Function that ran it")
    method_id: str = Field(description="The program. It can be deleted since")
    program: str = Field(description="What the program was called")
    began: datetime
    ended: datetime | None = Field(description="null: it still runs")
    how: str = Field(
        description="How it was over: finished, again (it was begun anew), off (its Function was deactivated), or "
        "empty while it runs"
    )
    measured: list[str] = Field(description="The IDs of the measurements it went by")
    note: str


class EntryOut(BaseModel):
    at: datetime
    what: str = Field(description=f"What happened: {', '.join(What)}")
    step_id: str
    step: int = Field(description="The step's number, from 1. 0: it's of none")
    round: int = Field(description="From 1")
    name: str = Field(description="What the step was called")
    more: dict[str, Any] = Field(description="What else there is to say of it. Values are in their storage units")


class RunWithEntries(RunOut):
    entries: list[EntryOut] = Field(description="What happened, the oldest first. Of very many, the newest")


class NoteIn(BaseModel):
    model_config = {"extra": "forbid"}

    note: str = Field(max_length=NOTE_MOST)


def _out(run: RunInfo) -> dict[str, Any]:
    return {name: getattr(run, name) for name in RunOut.model_fields if name != "measured"} | {
        "measured": list(run.measured)
    }


def add_runs(api: FastAPI, runs: RunLog, devices: DeviceService, user_of: Callable[..., Awaitable[UserInfo]]) -> None:
    @api.get(
        "/devices/{device_id}/runs", summary="The runs of a program by a Function, the newest first", tags=["Runs"]
    )
    async def list_runs(request: Request, device_id: str) -> list[RunOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        await run_in_threadpool(devices.get, device_id)
        return [RunOut(**_out(one)) for one in await run_in_threadpool(runs.of_device, device_id)]

    @api.get("/runs/{run_id}", summary="One run of a program, with what happened in it", tags=["Runs"])
    async def get_run(request: Request, run_id: str) -> RunWithEntries:
        await user_of(request, Permission.VIEW_SETTINGS)
        run = await run_in_threadpool(runs.get, run_id)
        entries = [
            EntryOut(
                at=one.at,
                what=one.what,
                step_id=one.step_id,
                step=one.step,
                round=one.round,
                name=one.name,
                more=dict(one.more),
            )
            for one in await run_in_threadpool(runs.entries, run_id)
        ]
        return RunWithEntries(**_out(run), entries=entries)

    @api.patch("/runs/{run_id}", summary="Write a note to a run", tags=["Runs"])
    async def write_note(request: Request, run_id: str, wanted: NoteIn) -> RunOut:
        # The answer is the run as it is then: for a role that may see it
        await user_of(request, Permission.EDIT_CONTROLLERS, Permission.VIEW_SETTINGS)
        return RunOut(**_out(await run_in_threadpool(runs.write_note, run_id, wanted.note)))

    @api.delete("/runs/{run_id}", status_code=204, summary="Delete a run that's over from the log", tags=["Runs"])
    async def delete_run(request: Request, run_id: str) -> None:
        await user_of(request, Permission.EDIT_SETTINGS)
        await run_in_threadpool(runs.delete, run_id)
