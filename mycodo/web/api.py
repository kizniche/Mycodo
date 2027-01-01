"""Mycodo's API: what the pages do, for scripts and other programs.

JSON under /api/v1, behind the same service layer and the same permissions as the pages. A
request carries a key a user made on their account page (``Authorization: Bearer <key>``), and
acts as that user. There are no cookies here, so no page of another site can use someone's login
through it.

The API is an application of its own inside the web server, so its description
(/api/v1/openapi.json) lists the API's addresses and nothing of the pages.
"""

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse as _JSONResponse
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from mycodo.db import Permission
from mycodo.measurements import MeasurementStore, read_values
from mycodo.measurements.types import Function, StoreError
from mycodo.registry import InvalidOptions, Registry, pre_output
from mycodo.registry.commands import commands as declared_commands
from mycodo.services import (
    DashboardService,
    DeviceInfo,
    DeviceService,
    GroupInfo,
    Incomplete,
    InUse,
    InvalidMethod,
    MeasurementInfo,
    MethodService,
    NotFound,
    ServiceError,
    UserInfo,
    UserService,
)
from mycodo.services import rescale as rescaling
from mycodo.services.devices import UNSET, commands_of
from mycodo.services.notifications import WAYS, NotificationService
from mycodo.services.runs import RunLog
from mycodo.services.setups import SetupService
from mycodo.text import all_sound, json_bytes
from mycodo.web.ages import age_of, is_old
from mycodo.web.daemon import DaemonClient, DaemonDown, DaemonRefused
from mycodo.web.devices import chooses_devices

# Past values given by one request, unless it asks for fewer, and the most it can ask for
VALUES_DEFAULT, VALUES_MOST = 1000, 10000


class JSONResponse(_JSONResponse):
    """An answer that can always be sent: a text with half a character in it (see ``mycodo.text``) would make
    the whole answer fail."""

    def render(self, content: Any) -> bytes:
        return json_bytes(content)


class ApiError(Exception):
    """A request that can't be done: the status, what to say, and what's wrong with which option."""

    def __init__(self, status: int, error: str, **more: Any) -> None:
        super().__init__(error)
        self.status, self.error, self.more = status, error, more


async def _sound_body(request: Request) -> None:
    """Refuse what has half a character in a text (see ``mycodo.text``): it would be stored, and whatever writes
    it out later would fail as a whole."""
    if request.method not in ("POST", "PUT", "PATCH"):
        return
    try:
        sent = await request.json()
    except ValueError:
        # Said where it's read as what the address takes
        return
    if not all_sound(sent):
        raise ApiError(400, "A text in what was sent has half a character (a lone surrogate): it can't be stored")


class Taken(BaseModel):
    """What a request sends. A field that isn't one of these is refused, so a mistyped name doesn't look
    like it worked."""

    model_config = ConfigDict(extra="forbid")


class Problem(BaseModel):
    """What every answer that isn't a success looks like."""

    error: str = Field(description="What went wrong, as a sentence")


class MeasurementOut(BaseModel):
    id: str = Field(description="Also the key of its values in InfluxDB")
    channel: int | None
    kind: str = Field(description="What it measures: temperature, humidity, ...")
    name: str = Field(description="The user's own name for it, empty when it has none")
    enabled: bool = Field(description="Whether it's recorded")
    source_unit: str = Field(description="The unit the module reports")
    storage_unit: str = Field(description="The unit its values are stored and given in")
    display_unit: str | None = Field(
        description="The unit the pages show it in. null: its storage unit. For a "
        "length of time (second) and an amount of data (megabyte): the unit that suits each value"
    )
    on_change: bool = Field(
        default=False,
        description="Stored only when it changes (a switch, an Output's state): each value holds until the next",
    )
    rescale: dict[str, Any] | None = Field(
        default=None,
        description="How each value is changed before it's recorded, with a method: none, linear or equation. "
        "kind, storage_unit and display_unit are of the rescaled values. null: it can't be rescaled",
    )


class ChannelOut(BaseModel):
    id: str
    number: int
    name: str
    options: dict[str, Any] = Field(description="The options its module declares for each channel")
    type: str = Field(default="", description="on_off, pwm or amount for an Output's channel")
    settings: dict[str, Any] | None = Field(
        default=None,
        description="Mycodo's own settings of an Output's channel: default (its state when Mycodo starts, and "
        "whenever no Function controls it: on, off, a duty cycle, or keep to leave it as it is), shutdown, force "
        "(what's asked for is sent though it's at that already), record_inverted (of a duty cycle), min_on, "
        "min_off, max_on (seconds, 0 for no limit), "
        'after_max_on (what follows max_on: seconds of rest, or "stay_off" until someone says so), and interlocks:'
        "  the channels it's never on together with, each as "
        '{"channel": its ID, "wait": seconds one of the two is off before the other goes on}. It holds for both '
        "channels: a change here is one of the other's too",
    )


class KeptOffOut(BaseModel):
    function: str = Field(description="Its ID, for the despite of an override")
    name: str
    why: str


class OverrideOut(BaseModel):
    state: str = Field(description="on or off")
    amount: float | None
    by: str
    until: datetime | None = Field(description="null until it's given back")


class ChannelWantedOut(BaseModel):
    """What a channel should be at, and what says so."""

    state: str = Field(description="on or off")
    amount: float | None
    source: str = Field(
        description="What counts now: limit (its longest time on is over), override, keep_off, asked (by Functions), "
        "waiting (a Function that can't know yet), hand, or default"
    )
    by: list[str] = Field(description="The names behind that")
    waiting: str = Field(description="Why it isn't at that yet. Empty when it is")
    waiting_until: str | None = Field(None, description="When what it waits for is over, where that's known")
    controlled: bool = Field(description="A switch by hand wouldn't last: it takes an override")
    controllers: list[str]
    asking: list[str] = Field(description="All that ask for it to be on, whether they get it or not")
    kept_off_by: list[KeptOffOut]
    override: OverrideOut | None
    held_back: bool = Field(description="Something wants it on, and it's off since its longest time on")
    rests_until: datetime | None = Field(description="Until then. null with held_back: until someone says so")


class ChannelStateOut(BaseModel):
    """What an Output's channel is at now, as the daemon has it."""

    channel: str
    device: str
    number: int
    label: str
    kind: str = Field(description="on_off, pwm or amount")
    state: str = Field(description="on, off, or unknown")
    amount: float | None = Field(description="A PWM channel's duty cycle, or an amount")
    since: datetime | None
    until: datetime | None = Field(description="When it goes off by itself")
    by: str = Field(description="What set it: a user, a Function, its timer, startup")
    hold: str | None = Field(description="on or off while a user holds it so, which nothing else changes")
    hold_by: str
    overdue: bool = Field(default=False, description="It should be off by now, and is tried again until it is")
    partly: bool = Field(
        default=False,
        description="For an Output that switches others: some of them are at something else, or it isn't known at what",
    )
    reported: bool | float | None = Field(description="What the hardware says, where it can be asked")
    problem: str = Field(description="A switch that failed, or hardware that reports something else")
    wanted: ChannelWantedOut | None = Field(default=None, description="null for a channel of type amount")


class ChannelSet(Taken):
    """What to set a channel to."""

    state: Literal["on", "off"] | None = None
    amount: float | None = Field(default=None, description="A duty cycle from 0 to 100 for a PWM channel")
    duration: float | None = Field(default=None, description="Seconds it stays on, then goes off by itself")


class ChannelOverride(ChannelSet):
    duration: float | None = Field(default=None, description="Seconds it lasts. Left out: until it's given back")
    despite: list[str] = Field(
        default_factory=list,
        description="The Functions that keep it off, by ID, that it's switched on in spite of. One that isn't "
        "named here keeps it off",
    )


class ChannelHold(Taken):
    hold: Literal["on", "off"] | None = Field(description="null releases it")


class ChannelChange(Taken):
    """What to change. Anything left out stays as it is."""

    name: str | None = None
    settings: dict[str, Any] | None = Field(
        default=None, description="Some or all of Mycodo's own settings of the channel, as in ChannelOut"
    )


class DeviceOut(BaseModel):
    id: str
    kind: str = Field(description="input, output, function or action")
    module: str = Field(description="The ID of the module it's a device of")
    module_loaded: bool = Field(description="False when the module isn't installed any more")
    name: str
    enabled: bool = Field(description="Whether it's activated")
    state: str = Field(
        description="inactive, starting, running, error, stopped, or unknown when the daemon doesn't say"
    )
    message: str = Field(description="Why, when the state is error")
    group_id: str | None
    position: int = Field(description="Its place among the devices of its group, 0 the first")
    period: float | None = Field(description="Seconds between measurements")
    start_offset: float | None = Field(description="Seconds before its first read; null: a small one of Mycodo's")
    log_level: str
    options: dict[str, Any] = Field(description="By option ID. A password or key is always null: see saved_secrets")
    options_valid: bool
    saved_secrets: list[str] = Field(description="The IDs of the password and key options that have a saved value")
    channels: list[ChannelOut]
    measurements: list[MeasurementOut]
    created_at: datetime
    updated_at: datetime
    parent_id: str | None = Field(description="For an Action: the Function or Input it belongs to. null for the rest")
    action_list: str = Field(description="For an Action: which of its parent's lists it's in. Empty where there's one")
    no_wait: bool = Field(description="For an Action: the next one begins without waiting for it")
    actions_again: str = Field(
        description="For a Function or an Input: what happens when its Actions are asked for while they still "
        "run. skip or start_over"
    )
    doing: str = Field(description="What a Function says it's doing, or what an Action's last run said")
    details: dict[str, Any] = Field(
        description="The same in parts, by names of its module: a PID says its mode, and how long its set time still is"
    )
    waiting: str = Field(description="Why a Function can't know yet what it wants. Empty when it can")
    waits_for_clock: bool = Field(description="It waits for the system's clock to be right: see /clock/right")
    note: str = Field(description="What Mycodo says of how it's used: asked too often, started over too often")
    last_run_at: datetime | None


class DeviceIn(Taken):
    kind: Literal["input", "output", "function", "action"] = "input"
    module: str = Field(description="The ID of a module, from /modules")
    name: str | None = Field(default=None, description="The module's name when left out")
    options: dict[str, Any] | None = Field(default=None, description="By option ID. The module's defaults for the rest")
    group_id: str | None = Field(
        default=None, description="The group to list it in, last of its kind. In none when left out"
    )
    parent_id: str | None = Field(
        default=None, description="For an Action, and needed for one: the Function or Input it's added to, as its last"
    )
    action_list: str = Field(
        default="", description="For an Action of a parent with several lists: the ID of the one it's added to"
    )


class DeviceChange(Taken):
    """What to change. Anything left out stays as it is."""

    name: str | None = None
    enabled: bool | None = Field(default=None, description="true activates, false deactivates")
    period: float | None = None
    start_offset: float | None = None
    log_level: Literal["info", "debug"] | None = None
    options: dict[str, Any] | None = Field(
        default=None, description="All of the device's options. A password or key given as null keeps its saved value"
    )
    no_wait: bool | None = Field(default=None, description="For an Action: the next one begins without waiting")
    actions_again: Literal["skip", "start_over"] | None = Field(
        default=None, description="For a Function or an Input: its Actions asked for while they still run"
    )


class PlaceOut(BaseModel):
    group_id: str | None = Field(description="null: in no group")
    after: str | None = Field(description="The device of its kind that's before it there. null: it's the first")
    action_list: str | None = Field(default=None, description="For an Action: the list it's in. null for the rest")


class DeviceMove(Taken):
    group_id: str | None = Field(
        default=None, description="The group to list it in. null: in no group. Left out: the group it's in"
    )
    action_list: str | None = Field(
        default=None, description="For an Action: the list of its parent's to put it in. Left out: the one it's in"
    )
    after: str | None = Field(
        default=None,
        description="The device of its kind to put it after, in that group. null: first. Left out: last. "
        "After one that isn't there (any more), it's put last",
    )


class DeviceMoved(BaseModel):
    """Where the device is now, and where it was: moving it there again undoes it."""

    id: str
    now: PlaceOut
    before: PlaceOut


class UsedByOut(BaseModel):
    kind: str = Field(description="input, output, function, action, widget or method")
    name: str
    device_id: str | None = Field(description="The device it is, or the one an Action belongs to. null for the rest")
    enabled: bool | None = Field(description="null for what isn't activated or deactivated")
    what_for: str = Field(description="The option that names this device, or that the two are never on together")
    target: str = Field(description="The channel or measurement it uses, by name. Empty for the device as a whole")


class UsesOut(BaseModel):
    device_id: str = Field(description="The device that's used: the one a channel or a measurement belongs to")
    device_kind: str
    device_name: str
    target: str = Field(description="The channel or measurement of it, by name. Empty for the device as a whole")
    what_for: str = Field(description="The option that names it")
    action_id: str | None = Field(description="The Action that has it chosen. null: the device itself has")
    shared_with: list[str] = Field(description="For a channel: the IDs of the other Functions that use it too")


class CommandOut(BaseModel):
    id: str
    label: str
    help: str = Field(description="What it does, where its label doesn't say it all")
    confirm: str = Field(description="What a page asks before it runs. Empty for most")
    fields: list[dict[str, Any]] = Field(description="What it asks for, declared as a module's options are")


class CommandIn(Taken):
    fields: dict[str, Any] = Field(default_factory=dict, description="What the command asks for, by field ID")


class SaidOut(BaseModel):
    said: str = Field(description="What the command answered")


class RunListIn(Taken):
    list: str = Field(default="", description="The ID of the list. Empty where the device has one")


class StartedOut(BaseModel):
    started: bool = Field(description="false: skipped, because the list still runs")


class ClockOut(BaseModel):
    right: bool


class MeasurementChange(Taken):
    """What to change. Anything left out stays as it is."""

    name: str | None = None
    enabled: bool | None = None
    display_unit: str | None = Field(
        default=None,
        description="null shows it in its storage unit, and a "
        "length of time or an amount of data in the unit that suits each value",
    )
    rescale: dict[str, Any] | None = Field(
        default=None,
        description="method: none, linear (with from_min, from_max, to_min, to_max and invert) or equation (with "
        "equation, in which x is the value). For the last two also the kind and unit of the rescaled values",
    )


class GroupOut(BaseModel):
    id: str
    name: str
    position: int = Field(description="Its place among the groups, 0 the first")


class SendingOut(BaseModel):
    last_sent: str | None = Field(description="When a message was last sent this way, since Mycodo was started")
    error: str = Field(description="Why the last one couldn't be sent. Empty once one was")
    failed_at: str | None
    waiting: int = Field(description="How many wait to be sent, or to be tried again")


class NotificationsOut(BaseModel):
    settings: dict[str, Any] = Field(
        description="What's sent and how, by the names of the page's settings. A password or token is always null"
    )
    saved_secrets: list[str] = Field(description="Which of the passwords and tokens are saved")
    left_out: list[str] = Field(description="The ids of the devices that nothing is sent about")
    sending: dict[str, SendingOut] | None = Field(
        description="How sending goes, by way: ntfy and email. Null while the daemon isn't running"
    )


class NotificationsChange(Taken):
    settings: dict[str, Any] = Field(
        default_factory=dict,
        description="Those to change. The others stay. A password or token that's null stays too, and an empty one "
        "is deleted",
    )
    left_out: dict[str, bool] = Field(
        default_factory=dict, description="By a device's id: whether nothing is sent about it"
    )


class GroupIn(Taken):
    name: str
    after: str | None = Field(default=None, description="The group to put it after. null: first. Left out: last")
    devices: list[str] = Field(
        default_factory=list,
        description="Devices to put in it, in this order. Only those in no group are: what deleting a group "
        "answered makes it again, without what was put elsewhere since",
    )


class GroupChange(Taken):
    name: str | None = None
    after: str | None = Field(
        default=None,
        description="The group to put it after. null: first. Left out: it stays where it is. After one "
        "that isn't there (any more), it's put last",
    )


class GroupChanged(GroupOut):
    """The group as it is now, with what it was: the same change with ``before`` undoes it."""

    before: dict[str, str | None] = Field(description="name, and after: the group it came after (null: the first)")


class GroupDeleted(BaseModel):
    """What the group was. Adding a group with these makes it again."""

    name: str
    after: str | None
    devices: list[str]


class ArrangedOut(BaseModel):
    group: GroupOut | None = Field(description="null: what's in no group, which is first")
    inputs: list[str] = Field(description="The IDs of its Inputs, in their order")
    outputs: list[str]
    functions: list[str]


class ValueOut(BaseModel):
    time: datetime
    value: float


class LatestOut(ValueOut):
    unit: str = Field(description="The unit the value is in: the measurement's storage unit")
    age: float = Field(description="Seconds since it was measured")
    old: bool = Field(
        description="Too long ago to be what it is now: over two periods, or its device is in error or not "
        "running. A value stored only when it changes (on_change) holds while its device runs"
    )


class ValuesOut(BaseModel):
    measurement: str
    unit: str = Field(description="The unit the values are in: the measurement's storage unit")
    values: list[ValueOut] = Field(description="The oldest first")
    more: bool = Field(
        description="true when there were more than limit, and these are the oldest: ask again with start "
        "after the last time given"
    )


class StatusOut(BaseModel):
    version: str
    daemon: dict[str, Any] | None = Field(description="What the daemon says of itself. null when it isn't running")


class ModuleOut(BaseModel):
    kind: str
    id: str
    name: str
    manufacturer: str
    description: str
    guide: list[str] = Field(description="What it's for and how to set it up, by paragraph. Empty for most")
    interfaces: list[str]
    source: str = Field(description="builtin, custom or package")
    period: float | None
    measurements: list[dict[str, Any]]
    options: list[dict[str, Any]] = Field(description="The options a device of it has, as the module declares them")


class MeasuredOut(BaseModel):
    values: dict[str, float] = Field(description="By channel number, in the units the module reports")


class LogLine(BaseModel):
    time: datetime
    level: str
    message: str


_PROBLEMS: dict[int | str, dict[str, Any]] = {
    400: {"model": Problem, "description": "The request isn't one that can be done, with why"},
    401: {"model": Problem, "description": "No API key, or one that isn't a user's"},
    403: {"model": Problem, "description": "The key's user has a role that may not do this"},
    404: {"model": Problem, "description": "There's no such thing"},
}


def create_api(
    users: UserService,
    devices: DeviceService,
    methods: MethodService,
    dashboards: DashboardService,
    registry: Registry,
    daemon: DaemonClient,
    store: Callable[[], MeasurementStore | None],
    version: str,
    notifications: NotificationService,
    setups: SetupService,
    arranged: Callable[[], None] = lambda: None,
    runs: RunLog | None = None,
) -> FastAPI:
    """The API, to be mounted at /api/v1.

    :param store: gives where past values are read from, or None when InfluxDB isn't set up
    :param arranged: called when what the lists show has changed: where a device or a group is, or which
        there are. The open pages are told.
    :param runs: the log of the programs' runs
    """
    api = FastAPI(
        title="Mycodo API",
        version=version,
        description="What Mycodo's pages do, for scripts and other programs. Every request carries an API key, "
        "made on the account page: `Authorization: Bearer <key>`. A key acts as the user who made it.",
        docs_url=None,
        redoc_url=None,
        # Given without a key: the documentation page links to it, and it says what the API takes and
        # Mycodo's version, which the login page's own addresses say too
        openapi_url="/openapi.json",
        responses=_PROBLEMS,
        default_response_class=JSONResponse,
        dependencies=[Depends(_sound_body)],
    )

    @api.exception_handler(ApiError)
    async def said(request: Request, error: ApiError) -> Response:
        headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
        return JSONResponse({"error": error.error} | error.more, status_code=error.status, headers=headers)

    @api.exception_handler(HTTPException)
    async def not_an_address(request: Request, error: HTTPException) -> Response:
        said = "There's no such address in the API" if error.status_code == 404 else str(error.detail)
        return JSONResponse({"error": said}, status_code=error.status_code, headers=error.headers)

    @api.exception_handler(RequestValidationError)
    async def not_what_it_takes(request: Request, error: RequestValidationError) -> Response:
        if any(one["type"] == "json_invalid" for one in error.errors()):
            return JSONResponse({"error": "What was sent isn't JSON"}, status_code=400)
        wrong = {
            ".".join(str(part) for part in one["loc"][1:]) or "body": (
                "There's no such field here" if one["type"] == "extra_forbidden" else one["msg"]
            )
            for one in error.errors()
        }
        return JSONResponse({"error": "The request isn't what this address takes", "errors": wrong}, status_code=400)

    @api.exception_handler(ServiceError)
    async def refused(request: Request, error: ServiceError) -> Response:
        if isinstance(error, NotFound):
            return JSONResponse({"error": str(error)}, status_code=404)
        if isinstance(error, InUse):
            uses = [{"by": use.owner_name, "option": use.option, "kind": use.owner_kind} for use in error.uses]
            return JSONResponse({"error": str(error), "uses": uses}, status_code=409)
        if isinstance(error, Incomplete):
            wrong = dict.fromkeys(error.missing, "The device can't be activated without this")
            return JSONResponse({"error": str(error), "errors": wrong}, status_code=400)
        if isinstance(error, InvalidMethod):
            # The point, step or entry it's about, counted from 1, or null
            return JSONResponse({"error": str(error), "row": error.row}, status_code=400)
        return JSONResponse({"error": str(error)}, status_code=400)

    @api.exception_handler(InvalidOptions)
    async def wrong_options(request: Request, error: InvalidOptions) -> Response:
        return JSONResponse({"error": "Some options aren't right", "errors": dict(error.errors)}, status_code=400)

    @api.exception_handler(DaemonRefused)
    async def daemon_refused(request: Request, error: DaemonRefused) -> Response:
        # The daemon answered, and couldn't do it: what it said, not a page of the server's own
        return JSONResponse({"error": str(error)}, status_code=502)

    @api.exception_handler(DaemonDown)
    async def no_daemon(request: Request, error: DaemonDown) -> Response:
        return JSONResponse({"error": str(error)}, status_code=503)

    def who(request: Request, *needed: Permission) -> UserInfo:
        """The user a request's key acts as, who has to have each of these permissions."""
        scheme, _, key = request.headers.get("Authorization", "").partition(" ")
        user = users.api_key_user(key.strip()) if scheme.lower() == "bearer" else None
        if user is None:
            raise ApiError(401, "Send an API key with the request: Authorization: Bearer <key>")
        for permission in needed:
            if not user.may(permission):
                raise ApiError(403, f"The role {user.role.name} may not do this (it needs {permission})")
        return user

    async def user_of(request: Request, *needed: Permission) -> UserInfo:
        return await run_in_threadpool(who, request, *needed)

    async def shown(device: DeviceInfo, statuses: dict[str, dict[str, Any]] | None = None) -> DeviceOut:
        state, message, status = "inactive", "", None
        if device.enabled:
            status = statuses.get(device.id) if statuses is not None else await daemon.device(device.id)
            state = status["state"] if status else "unknown"
            message = status.get("message", "") if status else ""
        status = status or {}
        return DeviceOut(
            id=device.id,
            kind=device.kind,
            module=device.module,
            module_loaded=device.module_loaded,
            name=device.name,
            enabled=device.enabled,
            state=state,
            message=message,
            group_id=device.group_id,
            position=device.position,
            period=device.period,
            start_offset=device.start_offset,
            log_level=device.log_level,
            options=device.options,
            options_valid=device.options_valid,
            saved_secrets=list(device.saved_secrets),
            channels=[
                ChannelOut(
                    id=one.id,
                    number=one.number,
                    name=one.name,
                    options=one.options,
                    type=one.type,
                    settings=one.settings,
                )
                for one in device.channels
            ],
            measurements=[
                MeasurementOut(
                    id=one.id,
                    channel=one.channel,
                    kind=one.kind,
                    name=one.name,
                    enabled=one.enabled,
                    source_unit=one.reported_unit,
                    storage_unit=one.storage_unit,
                    display_unit=one.display_unit,
                    on_change=one.on_change,
                    rescale=rescaling.as_options(one.kind, one.source_unit, one.transform)
                    if one.can_be_rescaled
                    else None,
                )
                for one in device.measurements
            ],
            created_at=device.created_at,
            updated_at=device.updated_at,
            parent_id=device.parent_id,
            action_list=device.action_list,
            no_wait=device.no_wait,
            actions_again=device.actions_again,
            doing=str(status.get("doing") or ""),
            details=dict(status.get("details") or {}),
            waiting=str(status.get("waiting") or ""),
            waits_for_clock=bool(status.get("waits_for_clock")),
            note=str(status.get("note") or ""),
            last_run_at=status.get("last_run_at"),
        )

    def may_choose(user: UserInfo, kind: str, module_id: str) -> None:
        """Raises a refusal for saving a device whose options choose a device to activate or to run a command
        of, from a role that may not run devices: what it saved would do it in its place. As on the pages,
        it's about the whole of its settings, not only the options."""
        if chooses_devices(registry.find(kind, module_id)) and not user.may(Permission.EDIT_CONTROLLERS):
            raise ApiError(
                403,
                f"The role {user.role.name} may not save this: its options choose a device to activate or to "
                f"run a command of (it needs {Permission.EDIT_CONTROLLERS})",
            )

    async def changed(user: UserInfo, device: DeviceInfo) -> DeviceOut | Response:
        """The answer to a change: the device, for a role that may see settings."""
        whole = await shown(device)
        if user.may(Permission.VIEW_SETTINGS):
            return whole
        # A role that may run devices and not see their settings gets what it changed, and no more
        return JSONResponse({"id": whole.id, "enabled": whole.enabled, "state": whole.state, "message": whole.message})

    def group_out(group: GroupInfo) -> GroupOut:
        return GroupOut(id=group.id, name=group.name, position=group.position)

    # How Mycodo is doing, and what it has modules for

    @api.post(
        "/clock/right",
        summary="Say that the system's clock is right",
        description="For a system without a clock of its own that started at a wrong time and has been set since: "
        "what waits for the right time (waits_for_clock) goes on. It can't be taken back.",
        tags=["Mycodo"],
        responses={503: {"model": Problem, "description": "The daemon isn't running"}},
    )
    async def clock_right(request: Request) -> ClockOut:
        user = await user_of(request, Permission.EDIT_CONTROLLERS)
        return ClockOut(right=await daemon.clock_is_right(by=f"the user {user.name}, through the API"))

    async def notifications_out(sending: dict[str, dict[str, Any]] | None) -> NotificationsOut:
        shown = await run_in_threadpool(notifications.shown)
        return NotificationsOut(
            settings=shown.values,
            saved_secrets=list(shown.saved_secrets),
            left_out=sorted(await run_in_threadpool(notifications.left_out)),
            sending={way: SendingOut(**how) for way, how in sending.items()} if sending is not None else None,
        )

    @api.get(
        "/notifications",
        summary="What messages are sent about, how, and how it goes",
        description="Needs edit_settings, since whoever knows a topic's name can read what's sent to it.",
        tags=["Mycodo"],
    )
    async def show_notifications(request: Request) -> NotificationsOut:
        await user_of(request, Permission.EDIT_SETTINGS)
        return await notifications_out(await daemon.notifications())

    @api.patch(
        "/notifications",
        summary="Change what messages are sent about, and how",
        description="Needs edit_settings.",
        tags=["Mycodo"],
    )
    async def change_notifications(request: Request, change: NotificationsChange) -> NotificationsOut:
        await user_of(request, Permission.EDIT_SETTINGS)

        def apply() -> None:
            for device_id in change.left_out:
                # Raises for one there isn't, before anything is saved
                devices.get(device_id)
            if change.settings:
                notifications.save(change.settings)
            for device_id, leave in change.left_out.items():
                notifications.leave_out(device_id, leave)

        await run_in_threadpool(apply)
        return await notifications_out(await daemon.notifications(changed=True))

    @api.post(
        "/notifications/test/{way}",
        summary="Send a test message now",
        description="Needs edit_settings. The way is ntfy or email, and has to be set up.",
        tags=["Mycodo"],
        responses={
            404: {"model": Problem, "description": "No such way"},
            502: {"model": Problem, "description": "It couldn't be sent, with why"},
            503: {"model": Problem, "description": "The daemon isn't running"},
        },
    )
    async def test_notification(request: Request, way: str) -> NotificationsOut:
        await user_of(request, Permission.EDIT_SETTINGS)
        if way not in WAYS:
            raise ApiError(404, f"A message is sent by {' or '.join(WAYS)}")
        await daemon.test_notification(way)
        return await notifications_out(await daemon.notifications())

    @api.get("/status", summary="How Mycodo is doing", tags=["Mycodo"])
    async def status(request: Request) -> StatusOut:
        await user_of(request, Permission.VIEW_SETTINGS)
        return StatusOut(version=version, daemon=await daemon.status())

    @api.get("/modules", summary="The modules a device can be made of", tags=["Mycodo"])
    async def modules(request: Request, kind: str | None = None) -> list[ModuleOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        found = []
        for module in registry.all(kind):
            declared = module.declaration
            found.append(
                ModuleOut(
                    kind=module.kind,
                    id=module.id,
                    name=module.name,
                    manufacturer=str(declared.get("manufacturer", "")),
                    description=str(declared.get("description", "")),
                    guide=list(declared.get("guide", [])),
                    interfaces=list(declared.get("interfaces", [])),
                    source=module.source,
                    period=declared.get("period"),
                    measurements=[dict(one) for one in declared.get("measurements", [])],
                    options=[dict(one) for one in module.options],
                )
            )
        return found

    # Devices

    @api.get("/devices", summary="The devices, in the order of their list", tags=["Devices"])
    async def list_devices(request: Request, kind: str | None = None) -> list[DeviceOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        listed = await run_in_threadpool(devices.all, kind)
        statuses = await daemon.devices()
        return [await shown(device, statuses) for device in listed]

    @api.post("/devices", status_code=201, summary="Add a device of a module, not active yet", tags=["Devices"])
    async def add_device(request: Request, wanted: DeviceIn) -> DeviceOut:
        user = await user_of(request, Permission.EDIT_SETTINGS, Permission.VIEW_SETTINGS)
        if registry.find(wanted.kind, wanted.module) is None:
            raise ApiError(400, f"There's no {wanted.kind} module with the ID {wanted.module}")
        if wanted.options:
            may_choose(user, wanted.kind, wanted.module)
        device = await run_in_threadpool(
            lambda: devices.add(
                wanted.kind,
                wanted.module,
                name=wanted.name,
                options=wanted.options,
                edit_code=user.may(Permission.EDIT_CODE),
                group_id=wanted.group_id,
                parent_id=wanted.parent_id,
                action_list=wanted.action_list,
            )
        )
        if device.parent_id is not None:
            # Not active yet, and the daemon knows its place among the others. Its parent goes on as it is.
            await daemon.reload_actions(device.parent_id)
        else:
            arranged()
        return await shown(device)

    @api.get("/devices/{device_id}", summary="One device", tags=["Devices"])
    async def get_device(request: Request, device_id: str) -> DeviceOut:
        await user_of(request, Permission.VIEW_SETTINGS)
        return await shown(await run_in_threadpool(devices.get, device_id))

    @api.patch(
        "/devices/{device_id}",
        summary="Change a device: its settings, whether it's active, where it's listed",
        description="Changing settings needs edit_settings. Activating and deactivating needs edit_controllers. "
        "A role that may not see settings is given the device's id, enabled, state and message only.",
        tags=["Devices"],
        response_model=DeviceOut,
    )
    async def change_device(request: Request, device_id: str, change: DeviceChange) -> DeviceOut | Response:
        sent = change.model_fields_set
        needed = []
        if sent & {"name", "period", "start_offset", "log_level", "options", "no_wait", "actions_again"}:
            needed.append(Permission.EDIT_SETTINGS)
        if "enabled" in sent:
            needed.append(Permission.EDIT_CONTROLLERS)
        user = await user_of(request, *(needed or [Permission.EDIT_SETTINGS]))
        for name in ("name", "enabled", "log_level", "options", "no_wait", "actions_again"):
            if name in sent and getattr(change, name) is None:
                raise ApiError(400, f"{name} can't be null", errors={name: "A value is needed"})
        settings = {
            name: getattr(change, name)
            for name in sent
            & {"name", "enabled", "period", "start_offset", "log_level", "options", "no_wait", "actions_again"}
        }

        def apply() -> DeviceInfo:
            device = devices.get(device_id)
            if settings.keys() - {"enabled"}:
                may_choose(user, device.kind, device.module)
            if settings:
                device = devices.update(device_id, edit_code=user.may(Permission.EDIT_CODE), **settings)
            return device

        device = await run_in_threadpool(apply)
        if settings:
            await daemon.reload(device.id)
        return await changed(user, device)

    @api.post(
        "/devices/{device_id}/move",
        summary="Put a device after another of its kind, in a group or in none",
        description="Changes where it's listed, on every page. Nothing about the device changes, and nothing "
        "is started again. An Action is put after another of its list, or in another list of its parent's "
        "(action_list): that's the order they run in. Its places say action_list, and no group.",
        tags=["Devices"],
        # A place says the list only for an Action: what's answered as ``before`` can be sent as it is
        response_model_exclude_unset=True,
    )
    async def move_device(request: Request, device_id: str, to: DeviceMove) -> DeviceMoved:
        await user_of(request, Permission.EDIT_SETTINGS)
        group_id = to.group_id if "group_id" in to.model_fields_set else UNSET
        after = to.after if "after" in to.model_fields_set else UNSET
        device = await run_in_threadpool(devices.get, device_id)
        if device.parent_id is not None:
            # An Action: its place among its parent's, which the daemon runs them by
            if to.group_id is not None:
                raise ApiError(400, "An Action is in no group: it's ordered under the device it belongs to")
            which = to.action_list if to.action_list is not None else UNSET
            moved = await run_in_threadpool(devices.move_action, device_id, after, which)
            await daemon.reload_actions(device.parent_id)
        else:
            if to.action_list is not None:
                raise ApiError(400, "Only an Action is in a list of Actions")
            moved = await run_in_threadpool(devices.move, device_id, group_id, after)
            arranged()

        def place(one: Any) -> PlaceOut:
            if one.action_list is None:
                return PlaceOut(group_id=one.group_id, after=one.after)
            return PlaceOut(group_id=None, after=one.after, action_list=one.action_list)

        return DeviceMoved(id=moved.device.id, now=place(moved.now), before=place(moved.before))

    @api.get(
        "/devices/{device_id}/actions",
        summary="The Actions of a Function or an Input, in the order they run in",
        description="Every list's, each Action with the list it's in. One is added with POST /devices (kind action, "
        "parent_id), not active yet; ordered with /devices/{id}/move; and run with /devices/{id}/run.",
        tags=["Actions"],
    )
    async def actions_of(request: Request, device_id: str) -> list[DeviceOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        parent = await run_in_threadpool(devices.get, device_id)
        listed = await run_in_threadpool(devices.all, None, parent.id)
        statuses = await daemon.devices()
        return [await shown(action, statuses) for action in listed]

    @api.post(
        "/devices/{device_id}/actions/run",
        summary="Run a Function's or an Input's Actions now",
        description="One of its lists, from the first Action. It isn't waited for: what each Action did is a line "
        "of the device's log.",
        tags=["Actions"],
        responses={
            502: {"model": Problem, "description": "The device isn't running, or has no such list"},
            503: {"model": Problem, "description": "The daemon isn't running"},
        },
    )
    async def run_actions(request: Request, device_id: str, wanted: RunListIn | None = None) -> StartedOut:
        user = await user_of(request, Permission.EDIT_CONTROLLERS)
        await run_in_threadpool(devices.get, device_id)
        which = wanted.list if wanted is not None else ""
        by = f"the user {user.name}, through the API"
        return StartedOut(started=await daemon.run_actions(device_id, which, by=by))

    @api.post(
        "/devices/{device_id}/run",
        summary="Run one Action now",
        description="For a device that's an Action. It isn't waited for, since a wait or a ramp can take hours: "
        "what it did is a line of its parent's log.",
        tags=["Actions"],
        responses={
            502: {"model": Problem, "description": "It isn't active, or its Function or Input isn't running"},
            503: {"model": Problem, "description": "The daemon isn't running"},
        },
    )
    async def run_action(request: Request, device_id: str) -> StartedOut:
        user = await user_of(request, Permission.EDIT_CONTROLLERS)
        action = await run_in_threadpool(devices.get, device_id)
        if action.parent_id is None:
            raise ApiError(400, f"{action.name} isn't an Action")
        await daemon.run_action(device_id, by=f"the user {user.name}, through the API")
        return StartedOut(started=True)

    @api.get(
        "/devices/{device_id}/commands",
        summary="The commands a device has",
        description='What its module declares, "start_over" for one that can follow a method, and for an Input '
        '"measure", unless it records values as they come.',
        tags=["Devices"],
    )
    async def commands(request: Request, device_id: str) -> list[CommandOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        device = await run_in_threadpool(devices.get, device_id)
        module = registry.find(device.kind, device.module)
        declared = {one["id"]: one for one in declared_commands(module)}
        return [
            CommandOut(
                id=command,
                label=label,
                help=str(declared.get(command, {}).get("help", "")),
                confirm=str(declared.get(command, {}).get("confirm", "")),
                fields=[dict(one) for one in declared.get(command, {}).get("fields", [])],
            )
            for command, label in commands_of(device.kind, module)
        ]

    @api.post(
        "/devices/{device_id}/commands/{command}",
        summary="Run one of a device's commands",
        tags=["Devices"],
        responses={
            502: {"model": Problem, "description": "The device isn't running, has no such command, or it failed"},
            503: {"model": Problem, "description": "The daemon isn't running"},
        },
    )
    async def run_command(request: Request, device_id: str, command: str, wanted: CommandIn | None = None) -> SaidOut:
        user = await user_of(request, Permission.EDIT_CONTROLLERS)
        await run_in_threadpool(devices.get, device_id)
        fields = wanted.fields if wanted is not None else {}
        try:
            said = await daemon.command(device_id, command, fields, by=f"the user {user.name}, through the API")
        except DaemonRefused as error:
            if error.errors:
                raise ApiError(400, str(error), errors=dict(error.errors)) from None
            raise
        return SaidOut(said=said)

    @api.get(
        "/devices/{device_id}/uses",
        summary="What a device uses",
        description="Every device, channel and measurement it has chosen in an option, itself or in one of its "
        "Actions. The other way round from used_by.",
        tags=["Devices"],
    )
    async def uses(request: Request, device_id: str) -> list[UsesOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        return [
            UsesOut(
                device_id=line.device_id,
                device_kind=line.device_kind,
                device_name=line.device_name,
                target=line.target,
                what_for=line.what_for,
                action_id=line.action_id,
                shared_with=[function_id for function_id, _ in line.shared_with],
            )
            for line in await run_in_threadpool(devices.uses_lines, device_id)
        ]

    @api.get(
        "/devices/{device_id}/used_by",
        summary="What uses a device",
        description="Every device, Action, widget or method that names it in an option, deactivated ones too, "
        "and Output channels that are never on together with one of its. Python code that reaches a device "
        "without having it chosen, and programs that use this API, aren't in it.",
        tags=["Devices"],
    )
    async def used_by(request: Request, device_id: str) -> list[UsedByOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        return [
            UsedByOut(
                kind=line.kind,
                name=line.name,
                device_id=line.page_id,
                enabled=line.enabled,
                what_for=line.what_for,
                target=line.target,
            )
            for line in await run_in_threadpool(devices.used_by_lines, device_id)
        ]

    @api.delete(
        "/devices/{device_id}",
        status_code=204,
        summary="Delete a device",
        description="Refused with 409 and what uses it while something does, unless clear_uses is true: "
        "then those options are emptied first.",
        tags=["Devices"],
        responses={409: {"model": Problem, "description": "Something uses it"}},
    )
    async def delete_device(request: Request, device_id: str, clear_uses: bool = False) -> Response:
        await user_of(request, Permission.EDIT_SETTINGS)
        device = await run_in_threadpool(devices.get, device_id)
        await run_in_threadpool(devices.delete, device_id, clear_uses)
        if device.parent_id is not None:
            # An Action is taken out of its parent's lists, which the daemon runs. The parent goes on as it is.
            await daemon.reload_actions(device.parent_id)
        else:
            await daemon.reload(device_id)
        arranged()
        return Response(status_code=204)

    @api.post(
        "/devices/{device_id}/measure",
        summary="Have a device measure now",
        tags=["Devices"],
        responses={
            502: {"model": Problem, "description": "The device couldn't measure, with why"},
            503: {"model": Problem, "description": "The daemon isn't running"},
        },
    )
    async def measure(request: Request, device_id: str) -> MeasuredOut:
        await user_of(request, Permission.EDIT_CONTROLLERS)
        device = await run_in_threadpool(devices.get, device_id)
        return MeasuredOut(values=await daemon.measure(device_id, pre_output.seconds(device.options)))

    @api.get("/devices/{device_id}/log", summary="A device's newest log lines, the oldest first", tags=["Devices"])
    async def device_log(request: Request, device_id: str) -> list[LogLine]:
        await user_of(request, Permission.VIEW_SETTINGS, Permission.VIEW_LOGS)
        await run_in_threadpool(devices.get, device_id)
        return [LogLine.model_validate(line) for line in await daemon.log(device_id)]

    # Measurements

    @api.patch(
        "/measurements/{measurement_id}",
        summary="Change a measurement's name, unit shown, rescaling, or whether it's recorded",
        tags=["Measurements"],
    )
    async def change_measurement(request: Request, measurement_id: str, change: MeasurementChange) -> DeviceOut:
        await user_of(request, Permission.EDIT_SETTINGS, Permission.VIEW_SETTINGS)
        sent = {name: getattr(change, name) for name in change.model_fields_set}
        for name in ("name", "enabled", "rescale"):
            if name in sent and sent[name] is None:
                raise ApiError(400, f"{name} can't be null", errors={name: "A value is needed"})
        before = await run_in_threadpool(devices.device_of_measurement, measurement_id)
        device = await run_in_threadpool(lambda: devices.update_measurements(before.id, {measurement_id: sent}))
        if device.updated_at != before.updated_at:
            # What's recorded changed, which the daemon has to know
            await daemon.reload(device.id)
        elif "display_unit" in sent:
            await daemon.units_changed(device.id)
        return await shown(device)

    def measurement_of(measurement_id: str) -> MeasurementInfo:
        device = devices.device_of_measurement(measurement_id)
        return next(one for one in device.measurements if one.id == measurement_id)

    @api.get("/measurements/{measurement_id}/latest", summary="A measurement's newest value", tags=["Measurements"])
    async def latest(request: Request, measurement_id: str) -> LatestOut:
        await user_of(request, Permission.VIEW_SETTINGS)
        device = await run_in_threadpool(devices.device_of_measurement, measurement_id)
        measurement = next(one for one in device.measurements if one.id == measurement_id)
        found = (await daemon.latest([measurement_id])).get(measurement_id)
        if found is None:
            raise ApiError(404, "It has no value since the daemon started")
        status = await daemon.device(device.id)
        age = age_of(found["time"])
        old = is_old(age, status["state"] if status else "unknown", device.period, measurement.on_change)
        return LatestOut(
            time=found["time"], value=found["value"], unit=measurement.storage_unit, age=round(age, 1), old=old
        )

    @api.get(
        "/measurements/{measurement_id}/values",
        summary="A measurement's past values",
        description="From start up to, not including, end: the last hour when neither is given. With every, one value "
        "per window of that many seconds, made with function: the time asked for can hold at most "
        f"{VALUES_MOST} windows. A measurement stored only when it changes (on_change: a switch, an Output's "
        "state) holds each value until the next: its last value before start comes first, with its own time, "
        "and a window's mean is weighted by how long each value held.",
        tags=["Measurements"],
        responses={503: {"model": Problem, "description": "InfluxDB isn't set up or doesn't answer"}},
    )
    async def values(
        request: Request,
        measurement_id: str,
        start: Annotated[
            datetime | None, Query(description="A time with its zone, such as 2026-12-20T08:00:00Z")
        ] = None,
        end: Annotated[datetime | None, Query(description="Now when left out")] = None,
        limit: Annotated[int, Query(ge=1, le=VALUES_MOST, description="The most values to give")] = VALUES_DEFAULT,
        every: Annotated[
            int | None, Query(ge=1, description="Seconds of each window, to get one value per window")
        ] = None,
        function: Annotated[Function, Query(description="How a window's values become one")] = Function.MEAN,
    ) -> ValuesOut:
        await user_of(request, Permission.VIEW_SETTINGS)
        measurement = await run_in_threadpool(measurement_of, measurement_id)
        unit = measurement.storage_unit
        end = _with_zone(end) if end is not None else datetime.now(UTC)
        start = _with_zone(start) if start is not None else end - timedelta(hours=1)
        if start >= end:
            raise ApiError(400, "start has to be before end")
        kept = store()
        if kept is None:
            raise ApiError(503, "InfluxDB isn't set up, so there are no past values")
        if every is not None and (end - start).total_seconds() / every > VALUES_MOST:
            # Asked of the store, every window is made before any is given: so it's refused here
            windows = math.ceil((end - start).total_seconds() / every)
            raise ApiError(
                400,
                f"That's {windows} windows, and a request gives at most {VALUES_MOST}: "
                "ask for a shorter time or longer windows",
            )
        try:
            # With every: one more than asked for, to say whether there are more
            points = await read_values(
                kept,
                measurement_id,
                start,
                end,
                every=timedelta(seconds=every) if every is not None else None,
                function=function,
                on_change=measurement.on_change,
                limit=limit + 1 if every is None else None,
            )
        except StoreError as error:
            raise ApiError(503, f"InfluxDB didn't give the values: {error}") from None
        found = [ValueOut(time=point.time, value=point.value) for point in points[:limit]]
        return ValuesOut(measurement=measurement_id, unit=unit, values=found, more=len(points) > limit)

    # An Output's channels

    def channel_answer(found: dict[str, Any]) -> ChannelStateOut:
        return ChannelStateOut.model_validate(found)

    async def switched(doing: Any) -> ChannelStateOut:
        try:
            return channel_answer(await doing)
        except DaemonRefused as error:
            # Kept as it is by a hold or a limit: nothing is wrong, and it isn't done
            code = 504 if error.slow else 409 if error.kept else 404 if error.missing else 400
            raise ApiError(code, str(error)) from None

    @api.get("/channels", summary="What every running Output's channels are at", tags=["Outputs"])
    async def list_channels(request: Request) -> list[ChannelStateOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        return [channel_answer(one) for one in (await daemon.channels()).values()]

    @api.get(
        "/channels/{channel_id}",
        summary="What one channel is at",
        tags=["Outputs"],
        responses={404: {"model": Problem, "description": "No such channel of an Output that's running"}},
    )
    async def get_channel(request: Request, channel_id: str) -> ChannelStateOut:
        await user_of(request, Permission.VIEW_SETTINGS)
        found = (await daemon.channels()).get(channel_id)
        if found is None:
            raise ApiError(404, "There's no such channel of an Output that's running")
        return channel_answer(found)

    @api.post(
        "/channels/{channel_id}/set",
        summary="Switch a channel on or off, or set its duty cycle",
        description="Needs edit_controllers. Refused with 409 while a Function controls it (an override does it "
        "then), it's held, its shortest time off isn't over, "
        "or a channel it's never on together with is on. An off within its shortest time on is taken: the "
        "answer says on, with until when it goes off. A time on is at most a week.",
        tags=["Outputs"],
        responses={
            404: {"model": Problem, "description": "No such channel of an Output that's running"},
            409: {"model": Problem, "description": "Kept as it is, with why"},
            504: {"model": Problem, "description": "It takes long, and is still being done"},
        },
    )
    async def set_channel(request: Request, channel_id: str, wanted: ChannelSet) -> ChannelStateOut:
        user = await user_of(request, Permission.EDIT_CONTROLLERS)
        return await switched(
            daemon.switch(
                channel_id,
                state=wanted.state,
                amount=wanted.amount,
                duration=wanted.duration,
                by=f"the user {user.name}, through the API",
            )
        )

    @api.post(
        "/channels/{channel_id}/hold",
        summary="Hold a channel off or on until it's released, or release it",
        description="Needs edit_controllers. While it's held nothing else switches it. A hold on isn't kept when "
        "Mycodo starts again, and ends with its longest time on.",
        tags=["Outputs"],
        responses={
            404: {"model": Problem, "description": "No such channel of an Output that's running"},
            409: {"model": Problem, "description": "Can't be held so now, with why"},
            504: {"model": Problem, "description": "It takes long, and is still being done"},
        },
    )
    async def hold_channel(request: Request, channel_id: str, wanted: ChannelHold) -> ChannelStateOut:
        user = await user_of(request, Permission.EDIT_CONTROLLERS)
        return await switched(daemon.hold(channel_id, wanted.hold, by=f"the user {user.name}, through the API"))

    @api.post(
        "/channels/{channel_id}/override",
        summary="Switch a channel over what the Functions want",
        description="Needs edit_controllers. For a time, or until it's given back. Its limits still apply: what "
        "can't be done yet is done as soon as it can be, and wanted.waiting says why. An override to off is kept "
        "when Mycodo starts again, one to on isn't. Refused with 409 while something keeps the channel off that "
        "despite doesn't name.",
        tags=["Outputs"],
        responses={
            404: {"model": Problem, "description": "No such channel of an Output that's running"},
            409: {"model": Problem, "description": "Kept off, with by what and why"},
            504: {"model": Problem, "description": "It takes long, and is still being done"},
        },
    )
    async def override_channel(request: Request, channel_id: str, wanted: ChannelOverride) -> ChannelStateOut:
        user = await user_of(request, Permission.EDIT_CONTROLLERS)
        return await switched(
            daemon.override(
                channel_id,
                state=wanted.state,
                amount=wanted.amount,
                duration=wanted.duration,
                by=f"the user {user.name}, through the API",
                despite=wanted.despite,
            )
        )

    @api.delete(
        "/channels/{channel_id}/override",
        summary="Give a channel back: end its override",
        description="Needs edit_controllers.",
        tags=["Outputs"],
        responses={404: {"model": Problem, "description": "No such channel of an Output that's running"}},
    )
    async def give_channel_back(request: Request, channel_id: str) -> ChannelStateOut:
        await user_of(request, Permission.EDIT_CONTROLLERS)
        return await switched(daemon.give_back(channel_id))

    @api.post(
        "/channels/{channel_id}/allow",
        summary="Let a channel go on again after its longest time on",
        description="Needs edit_controllers. For one that rests, or stays off until someone says so.",
        tags=["Outputs"],
        responses={404: {"model": Problem, "description": "No such channel of an Output that's running"}},
    )
    async def allow_channel(request: Request, channel_id: str) -> ChannelStateOut:
        await user_of(request, Permission.EDIT_CONTROLLERS)
        return await switched(daemon.allow(channel_id))

    @api.patch(
        "/channels/{channel_id}",
        summary="Change a channel's name, or Mycodo's own settings of it",
        description="Needs edit_settings. Taken up as its Output runs: nothing is switched.",
        tags=["Outputs"],
    )
    async def change_channel(request: Request, channel_id: str, change: ChannelChange) -> DeviceOut:
        await user_of(request, Permission.EDIT_SETTINGS, Permission.VIEW_SETTINGS)
        sent = change.model_fields_set
        if "name" in sent and change.name is None:
            raise ApiError(400, "name can't be null", errors={"name": "A value is needed"})
        changes: dict[str, Any] = {}
        if "name" in sent:
            changes["name"] = change.name
        if "settings" in sent and change.settings is not None:
            changes["settings"] = change.settings
        device = await run_in_threadpool(lambda: devices.update_channel(channel_id, **changes))
        await daemon.reload(device.id)
        return await shown(device)

    # One arrangement for every kind of device

    @api.get(
        "/arrangement",
        summary="Everything as it's listed: what's in no group, then each group, with its devices by kind",
        tags=["Groups"],
    )
    async def arrangement(request: Request) -> list[ArrangedOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        return [
            ArrangedOut(
                group=group_out(part.group) if part.group is not None else None,
                inputs=[device.id for device in part.devices["input"]],
                outputs=[device.id for device in part.devices["output"]],
                functions=[device.id for device in part.devices["function"]],
            )
            for part in await run_in_threadpool(devices.arrangement)
        ]

    @api.get("/groups", summary="The groups, in their order", tags=["Groups"])
    async def list_groups(request: Request) -> list[GroupOut]:
        await user_of(request, Permission.VIEW_SETTINGS)
        return [group_out(group) for group in await run_in_threadpool(devices.groups)]

    @api.post("/groups", status_code=201, summary="Add a group", tags=["Groups"])
    async def add_group(request: Request, wanted: GroupIn) -> GroupOut:
        await user_of(request, Permission.EDIT_SETTINGS)
        after = wanted.after if "after" in wanted.model_fields_set else UNSET
        group = await run_in_threadpool(devices.add_group, wanted.name, after, wanted.devices)
        arranged()
        return group_out(group)

    @api.patch("/groups/{group_id}", summary="Rename a group, or put it after another", tags=["Groups"])
    async def change_group(request: Request, group_id: str, change: GroupChange) -> GroupChanged:
        await user_of(request, Permission.EDIT_SETTINGS)

        def apply() -> GroupChanged:
            group = devices.group(group_id)
            before: dict[str, str | None] = {}
            if change.name is not None:
                before["name"] = devices.rename_group(group_id, change.name).name
            if "after" in change.model_fields_set:
                before["after"] = devices.move_group(group_id, change.after).after
            group = devices.group(group_id)
            return GroupChanged(id=group.id, name=group.name, position=group.position, before=before)

        changed_group = await run_in_threadpool(apply)
        arranged()
        return changed_group

    @api.delete(
        "/groups/{group_id}",
        summary="Delete a group. Its devices stay, in no group",
        description="No device is deleted with it. The answer has what it was, to make it again.",
        tags=["Groups"],
    )
    async def delete_group(request: Request, group_id: str) -> GroupDeleted:
        await user_of(request, Permission.EDIT_SETTINGS)
        gone = await run_in_threadpool(devices.delete_group, group_id)
        arranged()
        return GroupDeleted(name=gone.name, after=gone.after, devices=list(gone.devices))

    # Here, since that file takes what a request sends as this one does
    from mycodo.services.making import BlueprintMaker
    from mycodo.web.api_blueprints import add_blueprints
    from mycodo.web.api_dashboards import add_dashboards
    from mycodo.web.api_methods import add_methods
    from mycodo.web.api_runs import add_runs

    add_methods(api, methods, daemon, user_of, ApiError)
    if runs is not None:
        add_runs(api, runs, devices, user_of)
    add_dashboards(api, dashboards, devices, registry, store, user_of, ApiError)
    maker = BlueprintMaker(registry, devices, dashboards, methods)
    add_blueprints(api, setups, maker, devices, registry, daemon, user_of, ApiError, arranged)
    return api


def _with_zone(time: datetime) -> datetime:
    """A time without a zone is taken as UTC."""
    return time if time.tzinfo is not None else time.replace(tzinfo=UTC)


def describe(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """The API's description (its OpenAPI document) as what a page lists: each address with what it
    takes and gives. For the documentation page, which is drawn without any script."""
    parts = schema.get("components", {}).get("schemas", {})

    def named(found: dict[str, Any]) -> str:
        """A type in a few words."""
        if "$ref" in found:
            return str(found["$ref"]).rsplit("/", 1)[-1]
        if "anyOf" in found:
            return " or ".join(named(one) for one in found["anyOf"])
        if found.get("type") == "array":
            return f"list of {named(found.get('items', {}))}"
        if "enum" in found:
            return " | ".join(str(one) for one in found["enum"])
        if "const" in found:
            return str(found["const"])
        return str(found.get("format") or found.get("type") or "anything")

    def fields(found: dict[str, Any]) -> list[dict[str, Any]]:
        """The fields of an object, a level deep."""
        if "$ref" in found:
            found = parts.get(str(found["$ref"]).rsplit("/", 1)[-1], {})
        if found.get("type") == "array":
            return fields(found.get("items", {}))
        needed = set(found.get("required", []))
        return [
            {"name": name, "type": named(one), "needed": name in needed, "about": one.get("description", "")}
            for name, one in found.get("properties", {}).items()
        ]

    listed = []
    for path, methods in schema.get("paths", {}).items():
        for method, about in methods.items():
            body = about.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            answers = []
            for code, answer in sorted(about.get("responses", {}).items()):
                gives = answer.get("content", {}).get("application/json", {}).get("schema")
                answers.append(
                    {"code": code, "about": answer.get("description", ""), "type": named(gives) if gives else ""}
                )
            ok: dict[str, Any] = next(
                (answer for code, answer in sorted(about.get("responses", {}).items()) if code.startswith("2")), {}
            )
            gives = ok.get("content", {}).get("application/json", {}).get("schema")
            listed.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "group": (about.get("tags") or ["Other"])[0],
                    "summary": about.get("summary", ""),
                    "about": about.get("description", ""),
                    "parameters": [
                        {
                            "name": one["name"],
                            "where": one["in"],
                            "type": named(one.get("schema", {})),
                            "needed": bool(one.get("required")),
                            "about": one.get("description", ""),
                        }
                        for one in about.get("parameters", [])
                    ],
                    "takes": {"type": named(body), "fields": fields(body)} if body else None,
                    "gives": {"type": named(gives), "fields": fields(gives)} if gives else None,
                    "answers": answers,
                }
            )
    return listed
