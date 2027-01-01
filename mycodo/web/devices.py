"""The pages for devices: the lists, adding one from a module, and a device's own page.

A kind of device that has pages is one entry in KINDS. All kinds share one arrangement, in named
groups: the overview (/devices) shows all of it, and a kind's list is the same with the other kinds
left out. It's arranged from any of them, and every open page follows.

What a device is set to comes from the service layer. How it's doing, its newest values and
its log lines come from the daemon, and a page keeps those up to date by asking for the part
again when the daemon says something happened to the device (see /live/events and app.js).
"""

import asyncio
import contextlib
import hmac
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from markupsafe import Markup
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from mycodo.db import Permission
from mycodo.hardware.i2c import identity
from mycodo.methods import Program
from mycodo.module.program import PROGRAM, RUN_MODULE
from mycodo.registry import InvalidOptions, LoadedModule, Registry, pre_output
from mycodo.registry import options as option_tools
from mycodo.registry.commands import commands as declared_commands
from mycodo.registry.commands import offered
from mycodo.services import (
    DeviceInfo,
    DeviceService,
    GroupInfo,
    Incomplete,
    InUse,
    LoginInfo,
    MeasurementInfo,
    MethodService,
    NotFound,
    Places,
    ServiceError,
    rescale,
    waiting,
)
from mycodo.services.devices import (
    START_OVER,
    UNSET,
    ChannelInfo,
    GroupDeleted,
    UsedBy,
    _Unset,
    action_lists,
    can_be_left,
    channel_label,
    commands_of,
    lists_undone,
)
from mycodo.services.notifications import NotificationService
from mycodo.units import UnitError, Units
from mycodo.units.automatic import automatic, number, written
from mycodo.web import forms, graphs, operate
from mycodo.web.ages import age_of, is_old
from mycodo.web.daemon import DaemonClient, DaemonDown, DaemonRefused
from mycodo.web.operate import text as _text
from mycodo.web.operate import typed_number as _number

logger = logging.getLogger("mycodo.web")

# Seconds between the lines that keep an idle stream of events open through nginx
KEEPALIVE = 15.0
# Seconds between looks at whether the browser a stream goes to is still logged in
RECHECK = 15.0


@dataclass(frozen=True)
class Kind:
    """A kind of device that has pages."""

    key: str
    # Its pages' address, and what it's called on them: /inputs, "Inputs", "Input"
    path: str
    plural: str
    singular: str


KINDS = (
    Kind("input", "inputs", "Inputs", "Input"),
    Kind("output", "outputs", "Outputs", "Output"),
    Kind("function", "functions", "Functions", "Function"),
)
# The kinds whose devices can have Actions, where their module says so
WITH_ACTIONS = ("input", "function")
# The address of the page that shows all kinds
OVERVIEW = "devices"


class Told:
    """The open pages, which are told when the arrangement changed: by a line on each one's stream of events.

    The web server is one process, and every change to the arrangement goes through it, the API's too. So
    it says so itself, and the daemon, which uses none of it, isn't asked to pass it on.
    """

    def __init__(self) -> None:
        self._streams: set[asyncio.Queue[dict[str, Any] | None]] = set()
        self._ended = False

    def add(self, stream: "asyncio.Queue[dict[str, Any] | None]") -> None:
        self._streams.add(stream)
        if self._ended:
            stream.put_nowait({"type": "end"})

    def remove(self, stream: "asyncio.Queue[dict[str, Any] | None]") -> None:
        self._streams.discard(stream)

    def tell(self, sender: str = "") -> None:
        """
        :param sender: what the page that made the change calls itself, so that it knows its own
        """
        for stream in self._streams:
            if stream.full():
                stream.get_nowait()
            stream.put_nowait({"type": "arranged", "from": sender[:40]})

    def end(self) -> None:
        """The web server stops: every stream ends, or it would wait for the pages to be closed."""
        self._ended = True
        for stream in self._streams:
            if stream.full():
                stream.get_nowait()
            stream.put_nowait({"type": "end"})


@dataclass(frozen=True)
class Site:
    """What a group of pages needs from the app it's part of."""

    page: Callable[..., Response]
    logged_in: Callable[[Request, Permission | None], LoginInfo]
    checked: Callable[[Request, LoginInfo, str], None]
    refused: type[Exception]
    daemon: DaemonClient
    devices: DeviceService
    methods: MethodService
    places: Places
    registry: Registry
    notifications: NotificationService
    told: Told = field(default_factory=Told)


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
    # It was measured too long ago to be what it is now
    old: bool = False
    # The unit it's stored in, where the one it's written in goes by how large it is (mycodo.units.automatic)
    automatic: str = ""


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
    # An Output's channels, each with what the daemon says it's at
    channels: list["ChannelView"] = field(default_factory=list)
    # When an Output that couldn't be set up is tried again
    next_try: str | None = None
    # A Function's: what it says it's doing, why it can't know yet what it wants, and whether that's the
    # clock. For any device: what Mycodo says of how it's used.
    doing: str = ""
    waiting: str = ""
    waits_for_clock: bool = False
    note: str = ""


def row_of(
    device: DeviceInfo,
    module: LoadedModule | None,
    status: Mapping[str, Any] | None,
    values: list[Value],
    channels: list["ChannelView"],
) -> Row:
    """A device with how the daemon says it's doing (None: it doesn't know it)."""
    if not device.enabled:
        return Row(device, module, "inactive", values=values, channels=channels)
    if status is None:
        # Active, and the daemon doesn't know it: the daemon isn't running, or hasn't taken it up yet
        return Row(device, module, "unknown", values=values, channels=channels)
    return Row(
        device,
        module,
        status["state"],
        status.get("message", ""),
        status.get("errors", 0),
        values,
        channels,
        status.get("next_try_at"),
        str(status.get("doing") or ""),
        str(status.get("waiting") or ""),
        bool(status.get("waits_for_clock")),
        str(status.get("note") or ""),
    )


@dataclass
class ActionView:
    """An Action as the page of its Function or Input shows it."""

    action: DeviceInfo
    module: LoadedModule | None
    # inactive; ready (active, and its parent isn't running); or what the daemon says of it
    state: str
    message: str = ""
    # What its last run said, and when that was
    said: str = ""
    ran_at: str | None = None
    # While it can be moved: the one it comes after when it's moved up, and down ("" first, None can't be)
    up: str | None = None
    down: str | None = None


@dataclass
class ActionList:
    """One of the lists of Actions a device has, in its order."""

    id: str
    # What its module calls it. Nothing where it has only one.
    label: str
    actions: list[ActionView]
    # False for a list the module had once and hasn't any more: what's in it never runs
    there: bool = True
    # What its module says of it
    help: str = ""


@dataclass
class CommandView:
    """One of a device's commands, with the fields it asks for."""

    id: str
    label: str
    help: str
    confirm: str
    fields: list[forms.Field]
    # Folded away below the others
    advanced: bool = False


def chooses_devices(module: LoadedModule | None) -> bool:
    """Whether a module's options choose a device to activate or to run a command of: saving them is a
    way to run that device, and needs the permission that running it does. One that's only read isn't one."""
    if module is None:
        return False

    def has(options: Sequence[Mapping[str, Any]]) -> bool:
        return any(
            (option["type"] == "device" and not option.get("reads")) or has(option.get("options", ()))
            for option in options
        )

    return has(module.options)


def _measured_units(listed: Sequence[DeviceInfo]) -> dict[str, tuple[str, str]]:
    """By measurement ID: the unit its values are stored in, and the one it's shown in."""
    every = (measurement for one in listed for measurement in one.measurements)
    return {one.id: (one.storage_unit, one.display_unit or one.storage_unit) for one in every}


def chooses_a(module: LoadedModule | None, type: str) -> bool:
    """Whether a module has an option of a type, also in the items of a list."""

    def has(options: Sequence[Mapping[str, Any]]) -> bool:
        return any(one["type"] == type or has(one.get("options", ())) for one in options)

    return module is not None and has(module.options)


def _listed(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def without_text(names: Sequence[str]) -> str:
    """What's said under a channel that a Function keeps off, and that others use."""
    return f"{_listed(names)} {'uses' if len(names) == 1 else 'use'} this output too, and can't have it on meanwhile."


def shared_text(names: Sequence[str], decides: str) -> str:
    """What's said under a channel that other Functions use too, as it was decided on 2026-12-25.

    :param decides: who decides alone by the order set on the output's page. Nothing without an order
    """
    said = f"{_listed(names)} {'uses' if len(names) == 1 else 'use'} this output too."
    if decides:
        return f"{said} {decides} decides for it while it works, by the order set on the output's page."
    together = "either of them wants" if len(names) == 1 else "any of them wants"
    return f"{said} It's on while {together} it. To let one decide, set an order on the output's page."


@dataclass
class ChannelView:
    """An Output's channel as a page shows it: its settings, and what it's at now."""

    channel: ChannelInfo
    # The daemon's: state, amount, since, until, by, hold, hold_by, reported, problem. None when it isn't running it.
    live: Mapping[str, Any] | None

    @property
    def name(self) -> str:
        return self.channel.name or f"Channel {self.channel.number}"

    @property
    def state(self) -> str:
        return str(self.live.get("state", "unknown")) if self.live else "unknown"


@dataclass
class Section:
    """The devices of one kind in a group, as a page shows them."""

    kind: Kind
    rows: list[Row]
    # While arranging, for each device: the one it comes after when it's moved up, and when it's moved
    # down. "" is first, None is that it can't be.
    ways: dict[str, tuple[str | None, str | None]]


@dataclass
class Part:
    """A group as a page shows it (``group`` None: what's in no group), with the kinds the page shows."""

    group: GroupInfo | None
    sections: list[Section]
    devices: int
    errors: int
    # Shown open at first, where the browser doesn't remember otherwise
    open: bool
    up: str | None = None
    down: str | None = None


def measurement_picks(units: Units, listed: Sequence[DeviceInfo]) -> forms.Picks:
    """The measurements there are, for a form that chooses some."""
    found = [
        forms.Pick(
            measurement.id,
            graphs.named(units, graphs.Measured(one, measurement)),
            kind=measurement.kind,
            device_kind=one.kind,
        )
        for one in listed
        if one.parent_id is None
        for measurement in one.measurements
    ]
    return forms.Picks(measurements=found, measured=_measured_units(listed))


def device_picks(units: Units, listed: Sequence[DeviceInfo]) -> forms.Picks:
    """The devices there are, their Outputs' channels and their measurements, for a form that chooses some."""
    top = [one for one in listed if one.parent_id is None]
    called = {one.key: one.singular for one in KINDS}
    channels = [
        forms.Pick(
            channel.id, channel_label(one.name, len(one.channels), channel.name, channel.number), type=channel.type
        )
        for one in top
        if one.kind == "output"
        for channel in one.channels
    ]
    names = [
        forms.Pick(one.id, f"{one.name} · {called.get(one.kind, one.kind)}", kind=one.kind, module=one.module)
        for one in top
    ]
    return replace(measurement_picks(units, top), devices=names, channels=channels)


def ways(ids: Sequence[str]) -> dict[str, tuple[str | None, str | None]]:
    """For each of a list: what it comes after when it's moved up one place, and down one. Said as "after
    that one" and not as a place, so two who arrange at once don't undo each other."""
    found = {}
    for at, one in enumerate(ids):
        up = None if at == 0 else "" if at == 1 else ids[at - 2]
        found[one] = (up, ids[at + 1] if at + 1 < len(ids) else None)
    return found


async def arrangement_page(
    site: Site,
    rows: Callable[[list[DeviceInfo]], Any],
    request: Request,
    login: LoginInfo,
    here: str,
    status: int = 200,
    problem: str = "",
    note: Mapping[str, Any] | None = None,
    arranging: bool | None = None,
) -> Response:
    """The overview, or a kind's list: the one arrangement, with the kinds the page shows.

    :param here: the page's address, without the slash: "devices" for the overview, or a kind's
    :param arranging: with what moves things, in place of what shows how they're doing. None: as the
        address says
    """
    shown = [kind for kind in KINDS if here in (OVERVIEW, kind.path)]
    user, asked = login.user, request.query_params
    may_edit = user.may(Permission.EDIT_SETTINGS)
    if arranging is None:
        arranging = "arrange" in asked
    arranging = arranging and may_edit
    words = [] if arranging else asked.get("q", "").casefold().split()
    arranged = await run_in_threadpool(site.devices.arrangement, [kind.key for kind in shown])
    listed = [device for part in arranged for kind in shown for device in part.devices[kind.key]]
    by_id = {row.device.id: row for row in await rows(listed)}
    if note is None and arranging:
        note = await run_in_threadpool(_note, site.devices, asked, login.csrf_token)
    named = [part.group.id for part in arranged if part.group is not None]
    group_ways = ways(named)
    parts = []
    for part in arranged:
        group, found = part.group, []
        whole = bool(words) and group is not None and all(word in group.name.casefold() for word in words)
        for kind in shown:
            its = [by_id[device.id] for device in part.devices[kind.key]]
            if words and not whole:
                its = [row for row in its if _row_matches(row, words)]
            found.append(Section(kind, its, ways([row.device.id for row in its]) if arranging else {}))
        count = sum(len(section.rows) for section in found)
        if not count and not arranging and (group is None or words or here != OVERVIEW):
            # What's in no group is only there when something is in it. A search shows what matches. A
            # kind's list has the groups with that kind in them: the others are on the overview, and here
            # while arranging, for putting something in.
            continue
        errors = sum(row.state == "error" for section in found for row in section.rows)
        opened = arranging or bool(words) or group is None or here != OVERVIEW
        up, down = group_ways[group.id] if group is not None and arranging else (None, None)
        parts.append(Part(group, found, count, errors, opened, up, down))
    more = {
        "active": here,
        "here": here,
        "title": "Overview" if here == OVERVIEW else shown[0].plural,
        "shown": shown,
        "kind": shown[0] if here != OVERVIEW else None,
        "parts": parts,
        "groups": [part.group for part in arranged if part.group is not None],
        "any_rows": bool(listed),
        "arranging": arranging,
        "q": " ".join(words),
        "problem": problem,
        "note": note,
        "daemon_running": await site.daemon.status() is not None,
        "may_edit": may_edit,
        "may_run": user.may(Permission.EDIT_CONTROLLERS),
    }
    template = "partials/arrangement.html" if request.headers.get("HX-Request") else "devices.html"
    return site.page(request, template, login, status=status, **more)


@dataclass
class Order:
    """The Functions that use one channel of an Output, for putting them in an order: each with its place
    in it (0: not in it, so it counts together with the others that aren't)."""

    channel: ChannelInfo
    label: str
    functions: list[tuple[str, str, int]]


def _orders(device: DeviceInfo, used: Sequence[UsedBy]) -> list[Order]:
    """For each channel that more than one Function uses: those Functions, the ones in its order first."""
    found = []
    for channel in device.channels if device.kind == "output" else ():
        names: dict[str, str] = {}
        for line in used:
            # One that uses the Output as a whole may switch any of its channels
            whole = line.channel_id is None and not line.measurement and not line.interlock
            if line.function_id and line.page_kind == "function" and (line.channel_id == channel.id or whole):
                names.setdefault(line.function_id, line.function_name)
        if len(names) < 2:
            continue
        order = [one for one in (channel.settings or {}).get("order") or () if one in names]
        ranked = [(one, names[one], at + 1) for at, one in enumerate(order)]
        ranked += [(one, name, 0) for one, name in names.items() if one not in order]
        found.append(Order(channel, channel.name or f"Channel {channel.number}", ranked))
    return found


def _row_matches(row: Row, words: Sequence[str]) -> bool:
    text = f"{row.device.name} {row.module.name if row.module else row.device.module}".casefold()
    return all(word in text for word in words)


# What an address says of a change that was made, for the note with Undo
NOTE_SAYS = ("moved", "from_group", "from_after", "group_moved", "renamed", "from_name", "to_name", "added", "at")
# How long after a change its address still shows the note: for going back to the page, not for a bookmark
NOTE_LASTS = 600


def _signature(key: str, said: Mapping[str, str]) -> str:
    text = urlencode(sorted(said.items()))
    return hmac.new(key.encode(), text.encode(), "sha256").hexdigest()[:32]


def _signed(key: str, done: Mapping[str, str]) -> dict[str, str]:
    """What was done, for the address of the page that says it: with the time, and signed with something
    only this login's pages have."""
    said = {**done, "at": str(int(time.time()))}
    return {**said, "sig": _signature(key, said)}


def _note(devices: DeviceService, asked: Mapping[str, str], key: str) -> dict[str, Any] | None:
    """What was just done to the arrangement, from the address the page was sent to after it, with what
    undoes it: another change of the same kind, with what it was before. Nothing is kept for it.

    Only for an address this login was sent to a short while ago. A link that someone was given, or one
    that's opened much later, says nothing and offers no Undo: it would undo something else by then, or
    something that never was.
    """
    said = {name: asked[name] for name in NOTE_SAYS if name in asked}
    # As bytes: compared as text, a letter outside ASCII is an error and not a difference
    if not hmac.compare_digest(asked.get("sig", "").encode(), _signature(key, said).encode()):
        return None
    if not said.get("at", "").isascii() or not said.get("at", "").isdecimal():
        return None
    if abs(time.time() - int(said["at"])) > NOTE_LASTS:
        return None
    try:
        if "moved" in asked:
            device = devices.get(asked["moved"])
            group = devices.group(device.group_id).name if device.group_id else None
            was = [("group", asked.get("from_group", "")), ("after", asked.get("from_after", ""))]
            same = asked.get("from_group", "") == (device.group_id or "")
            return {
                "kind": "moved",
                "name": device.name,
                "group": group,
                "same": same,
                "action": f"/devices/{device.id}/move",
                "fields": was,
            }
        for kind, action in (("group_moved", "move"), ("renamed", "rename"), ("added", "delete")):
            if kind in asked:
                group_info = devices.group(asked[kind])
                if kind == "renamed" and group_info.name != asked.get("to_name"):
                    # Someone else gave it another name since: this rename isn't the last one, and isn't
                    # offered to be undone, which would take their name away
                    return None
                fields = {
                    "group_moved": [("after", asked.get("from_after", ""))],
                    # Only while it's still called what this rename called it
                    "renamed": [("name", asked.get("from_name", "")), ("if_name", asked.get("to_name", ""))],
                    "added": [],
                }[kind]
                return {
                    "kind": kind,
                    "name": group_info.name,
                    "was": asked.get("from_name", ""),
                    "action": f"/devices/groups/{group_info.id}/{action}",
                    "fields": fields,
                }
    except ServiceError:
        # Deleted since
        return None
    return None


def unbroken(text: str) -> str:
    """A text in which no number is alone at the end of a line, with its unit on the next."""
    return re.sub(r"(?<=\d) (?=\S)", "\u00a0", text)


def _measured_help(device: DeviceInfo, module: LoadedModule | None) -> dict[str, str]:
    """What the module says of each measurement, by the measurement's ID."""
    declared = module.declaration.get("measurements", ()) if module is not None else ()
    said = {one["channel"]: str(one.get("help", "")) for one in declared}
    return {
        one.id: said[one.channel] for one in device.measurements if one.channel is not None and said.get(one.channel)
    }


def shown_values(
    units: Units, device: DeviceInfo, latest: Mapping[str, Mapping[str, Any]], state: str = "running"
) -> list[Value]:
    """Each measurement of a device with its newest value, in the unit it's shown in, and whether
    that's old.

    :param state: how the device is doing, as the daemon says
    """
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
        value.automatic = automatic(measurement.storage_unit, measurement.display_unit)
        point = latest.get(measurement.id)
        if point is not None and measurement.on_change and float(point["value"]) < 0:
            # Not known from then on, and not a value to show
            point = None
        if point is not None:
            try:
                if value.automatic:
                    value.text, value.symbol = written(float(point["value"]), value.automatic)
                    value.text = unbroken(value.text)
                else:
                    value.text = number(units.convert(float(point["value"]), measurement.storage_unit, unit))
            except (UnitError, TypeError, ValueError):
                value.text = number(float(point["value"]))
                value.symbol = measurement.storage_unit
            value.time = str(point.get("time", ""))
            with contextlib.suppress(ValueError, TypeError):
                value.old = is_old(age_of(value.time), state, device.period, measurement.on_change)
        found.append(value)
    return found


async def look_on_bus(
    site: Site, module: LoadedModule | None, now: Mapping[str, Any], option_id: str, form: FormData
) -> dict[str, Any]:
    """What answers on the I2C bus that's chosen in a form, for partials/bus.html.

    :param now: the options as they are, saved or planned
    """
    options = [one for one in module.options if one["id"] == option_id] if module is not None else []
    if not options or options[0]["type"] != "i2c":
        raise site.refused("There's no such option", 404)
    saved: Any = now.get(option_id)
    chosen: Mapping[str, Any] = forms.read(options, form, now).get(option_id) or {}
    number, address = chosen.get("bus"), str(chosen.get("address") or "")
    # The bus the device was set up on is followed by what it is, under whatever number
    path = chosen.get("path")
    if not path and isinstance(saved, Mapping) and saved.get("bus") == number:
        path = saved.get("path")
    problem, found = "", None
    if not isinstance(number, int) or number < 0:
        problem = "Choose a bus first."
    else:
        try:
            found = await site.daemon.bus(number, path)
        except DaemonDown:
            problem = "The daemon isn't running, so nothing can be asked."
        except DaemonRefused as error:
            problem = str(error)
    users = await run_in_threadpool(_on_bus, site, found["bus"]) if found else {}
    return {"problem": problem, "found": found, "address": address, "users": users}


def _on_bus(site: Site, number: int) -> dict[str, list[DeviceInfo]]:
    """Mycodo's own devices on a bus, by address."""
    users: dict[str, list[DeviceInfo]] = {}
    here = identity(number)
    for one in site.devices.all():
        module = site.registry.find(one.kind, one.module)
        for option in module.options if module is not None else []:
            value = one.options.get(option["id"]) if option["type"] == "i2c" else None
            if not isinstance(value, Mapping) or not value.get("address"):
                continue
            # A device follows its bus by what it is, whatever number it was saved with
            if value["path"] == here if value.get("path") else value.get("bus") == number:
                users.setdefault(str(value["address"]), []).append(one)
    return users


def add_pages(app: FastAPI, site: Site) -> None:
    rows = None
    for kind in KINDS:
        rows = _kind_pages(app, site, kind)
    assert rows is not None
    _arrangement_pages(app, site, rows)

    @app.get("/find/{kind}/{module_id}/{option_id}", response_class=HTMLResponse)
    async def finds(request: Request, kind: str, module_id: str, option_id: str) -> Response:
        """What a module finds on this computer that one of its options can be set to."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        module = site.registry.find(kind, module_id)
        if module is None or not any(one["id"] == option_id and one.get("finds") for one in module.options):
            raise site.refused("There's no such option", 404)
        found, problem = [], ""
        try:
            found = await site.daemon.find(kind, module_id, option_id)
        except DaemonDown:
            problem = "The daemon isn't running, so what's there can't be listed."
        except DaemonRefused as error:
            problem = str(error)
        return site.page(request, "partials/finds.html", login, found=found, problem=problem, option=option_id)

    @app.post("/clock/right")
    async def clock_right(request: Request) -> Response:
        """A user says that the system's clock is right: what waits for the right time goes on."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        # A daemon that isn't running has nothing waiting, and looks at the clock itself when it starts
        with contextlib.suppress(DaemonDown, DaemonRefused):
            await site.daemon.clock_is_right(by=f"the user {login.user.name}")
        # Back to the page the button was on: one of the lists, or a device's own. The address is put together
        # from the list's own name, and never what was sent: "//devices" would be another computer's address.
        empty, _, rest = _text(form, "back").partition("/")
        name, _, device_id = rest.partition("/")
        page = next((one for one in (OVERVIEW, *(kind.path for kind in KINDS)) if one == name), None)
        if empty or page is None or (device_id and not device_id.replace("-", "").isalnum()):
            return RedirectResponse(f"/{OVERVIEW}", 303)
        return RedirectResponse(f"/{page}/{device_id}" if device_id else f"/{page}", 303)

    @app.get("/live/events")
    async def events(request: Request) -> Response:
        """What happens in the daemon, as it happens, for the pages that show devices.

        Only which device and what kind of news: the page then asks for the part that shows it,
        which is checked like any other request.
        """

        def allowed() -> None:
            # Of those who may see either: the stream says no more than that a device has news
            login = site.logged_in(request, None)
            if not login.user.may(Permission.VIEW_SETTINGS):
                site.logged_in(request, Permission.VIEW_STATS)

        await run_in_threadpool(allowed)

        def still_allowed() -> bool:
            try:
                allowed()
            except Exception:
                # Logged out since, or the role was changed: the stream ends
                return False
            return True

        # nginx passes each line on as it comes, and doesn't keep it for a fuller packet
        headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        stream = _relay(site.daemon, request, still_allowed, site.told)
        return StreamingResponse(stream, media_type="text/event-stream", headers=headers)

    @app.get(f"/{OVERVIEW}/{{device_id}}")
    async def by_id(request: Request, device_id: str) -> Response:
        """The page of a device by its ID alone, whatever kind it is: what a message of Mycodo's opens."""
        await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        try:
            device = await run_in_threadpool(site.devices.get, device_id)
            if device.parent_id is not None:
                # An Action is on the page of what it belongs to
                device = await run_in_threadpool(site.devices.get, device.parent_id)
        except NotFound:
            raise site.refused("There's no such device. It was deleted, or the address is wrong", 404) from None
        return RedirectResponse(next(f"/{kind.path}/{device.id}" for kind in KINDS if kind.key == device.kind), 303)


# The readers of the pages' streams, kept until they've closed their connections: nothing else holds on to them
_READERS: set[asyncio.Task[None]] = set()


async def _relay(
    daemon: DaemonClient, request: Request, still_allowed: Callable[[], bool], told: Told
) -> AsyncIterator[str]:
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=200)
    # What the web server itself has to say goes the same way
    told.add(queue)

    async def read() -> None:
        with contextlib.suppress(DaemonDown):
            async for event in daemon.events():
                if queue.full():
                    # A browser that doesn't keep up misses the oldest: its page asks again anyway
                    queue.get_nowait()
                queue.put_nowait(event)
        await queue.put(None)

    reader = asyncio.create_task(read())
    _READERS.add(reader)
    reader.add_done_callback(_READERS.discard)
    try:
        # A browser that lost the stream tries again after this long
        yield "retry: 5000\n\n"
        checked = time.monotonic()
        while True:
            if time.monotonic() - checked >= RECHECK:
                checked = time.monotonic()
                if not await run_in_threadpool(still_allowed):
                    return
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
            if event.get("type") == "end":
                # The browser asks again by itself, of the web server that comes after this one
                return
            if event.get("type") in ("status", "measurements", "log", "channel") and event.get("device"):
                yield f"event: {event['type']}\ndata: {json.dumps({'device': event['device']})}\n\n"
            elif event.get("type") == "arranged":
                yield f"event: arranged\ndata: {json.dumps({'from': event.get('from', '')})}\n\n"
    finally:
        told.remove(queue)
        # Not awaited: when the browser leaves, this is stopped more than once, and awaiting the reader would pass
        # each of those on to it. The second would break off the closing of its connection to the daemon, which
        # then stays open for good.
        reader.cancel()


def _arrangement_pages(app: FastAPI, site: Site, rows: Callable[[list[DeviceInfo]], Any]) -> None:
    """The overview, and what changes the arrangement: from the overview and from each kind's list alike."""
    devices = site.devices
    pages = {OVERVIEW, *(kind.path for kind in KINDS)}

    @app.get(f"/{OVERVIEW}", response_class=HTMLResponse)
    async def overview(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        return await arrangement_page(site, rows, request, login, OVERVIEW)

    async def change(request: Request, do: Callable[[FormData], Mapping[str, str] | GroupDeleted]) -> Response:
        """One change to the arrangement, then the page it was made on again, which says what was done and
        has what undoes it. What can't be done is said on it. Every other open page is told."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        here = _text(form, "back")
        here = here if here in pages else OVERVIEW
        try:
            done = await run_in_threadpool(do, form)
        except ServiceError as error:
            status = 404 if isinstance(error, NotFound) else 400
            return await arrangement_page(site, rows, request, login, here, status, str(error), arranging=True)
        site.told.tell(_text(form, "from"))
        if isinstance(done, GroupDeleted):
            # With every device it had, which is more than an address should carry
            note = {
                "kind": "deleted",
                "name": done.name,
                "count": len(done.devices),
                "action": "/devices/groups/restore",
                "fields": [("name", done.name), ("after", done.after or "")]
                + [("device", one) for one in done.devices],
            }
            return await arrangement_page(site, rows, request, login, here, note=note, arranging=True)
        # To what was changed, so that someone without a mouse goes on from there
        at = done.get("moved") or done.get("group_moved") or done.get("renamed") or done.get("added") or ""
        said = _signed(login.csrf_token, done)
        return RedirectResponse(f"/{here}?{urlencode({'arrange': '1', **said})}#at-{at}", 303)

    def after_of(form: FormData) -> str | None | _Unset:
        """The one to put it after. Empty: first. Not sent at all: last."""
        return (_text(form, "after") or None) if "after" in form else UNSET

    @app.post("/devices/groups/new")
    async def add_group(request: Request) -> Response:
        return await change(request, lambda form: {"added": devices.add_group(_text(form, "name")).id})

    @app.post("/devices/groups/restore")
    async def restore_group(request: Request) -> Response:
        def restore(form: FormData) -> Mapping[str, str]:
            had = [one for one in form.getlist("device") if isinstance(one, str)]
            return {"added": devices.add_group(_text(form, "name"), after_of(form), had).id}

        return await change(request, restore)

    @app.post("/devices/groups/{group_id}/rename")
    async def rename_group(request: Request, group_id: str) -> Response:
        def rename(form: FormData) -> Mapping[str, str]:
            only_from = _text(form, "if_name") or None
            renamed = devices.rename_group(group_id, _text(form, "name"), only_from)
            return {"renamed": group_id, "from_name": renamed.name, "to_name": renamed.group.name}

        return await change(request, rename)

    @app.post("/devices/groups/{group_id}/move")
    async def move_group(request: Request, group_id: str) -> Response:
        def move(form: FormData) -> Mapping[str, str]:
            return {"group_moved": group_id, "from_after": devices.move_group(group_id, after_of(form)).after or ""}

        return await change(request, move)

    @app.post("/devices/groups/{group_id}/delete")
    async def delete_group(request: Request, group_id: str) -> Response:
        return await change(request, lambda form: devices.delete_group(group_id))

    @app.post("/devices/{device_id}/move")
    async def move_device(request: Request, device_id: str) -> Response:
        def move(form: FormData) -> Mapping[str, str]:
            # No group is a choice too: out of every group. Not sent at all: where it is.
            group = (_text(form, "group") or None) if "group" in form else UNSET
            moved = devices.move(device_id, group, after_of(form))
            was = moved.before
            return {"moved": device_id, "from_group": was.group_id or "", "from_after": was.after or ""}

        return await change(request, move)


def _kind_pages(app: FastAPI, site: Site, kind: Kind) -> Callable[[list[DeviceInfo]], Any]:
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

    async def pins_for(options: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
        """The system's pins, for a module that has a pin to choose: from the daemon, which knows who
        has each. None without such an option, and when the daemon isn't running: a pin is typed then."""
        if not any(option["type"] == "gpio_pin" for option in options):
            return None
        return await daemon.pins()

    async def row(device: DeviceInfo, with_values: bool = True) -> Row:
        module = registry.find(device.kind, device.module)
        channels = await channel_views(device)
        if not device.enabled:
            return row_of(device, module, None, shown_values(registry.units, device, {}), channels)
        status = await daemon.device(device.id)
        latest = await daemon.latest([one.id for one in device.measurements]) if with_values else {}
        values = shown_values(registry.units, device, latest, status["state"] if status else "unknown")
        return row_of(device, module, status, values, channels)

    async def channel_views(
        device: DeviceInfo, live: Mapping[str, Mapping[str, Any]] | None = None
    ) -> list[ChannelView]:
        """An Output's channels with what the daemon says each is at. Nothing for another kind."""
        if device.kind != "output":
            return []
        if live is None:
            live = await daemon.channels() if device.enabled else {}
        return [ChannelView(channel, live.get(channel.id)) for channel in device.channels]

    async def rows(listed: list[DeviceInfo]) -> list[Row]:
        states = await daemon.devices()
        live = await daemon.channels() if any(device.kind == "output" for device in listed) else {}
        wanted = [one.id for device in listed if device.enabled for one in device.measurements]
        latest = await daemon.latest(wanted)
        found = []
        for device in listed:
            module = registry.find(device.kind, device.module)
            status = states.get(device.id)
            values = shown_values(registry.units, device, latest, status["state"] if status else "unknown")
            channels = await channel_views(device, live if device.enabled else {})
            found.append(row_of(device, module, status, values, channels))
        return found

    def picks_for(device: DeviceInfo, parent: DeviceInfo | None = None) -> forms.Picks:
        """What the options of a device can choose from: the devices there are, with their channels,
        measurements and commands. And what to say of a channel that another Function uses too.

        :param parent: for an Action: the Function or Input it belongs to
        """
        # Methods and devices are each other's pages' to show, so neither can ask for the other when it's loaded
        from mycodo.web.methods import method_picks, value_picks

        module = registry.find(device.kind, device.module)
        by_method = chooses_a(module, "method")
        listed_methods, draw = method_picks(site) if by_method else ([], None)
        values = value_picks(site) if by_method else {}
        top = [one for one in devices.all() if one.parent_id is None]
        picks = device_picks(registry.units, top)
        commands = {one.id: commands_of(one.kind, registry.find(one.kind, one.module)) for one in top}
        function, shared, without = parent or device, {}, {}
        # Only a Function's request is shared with the others': an Input's Action switches once
        if function.kind == "function":
            names = {one.id: one.name for one in top}
            orders = {
                channel.id: (channel.settings or {}).get("order") or () for one in top for channel in one.channels
            }
            every = [pick.id for pick in picks.channels]
            using = devices.others_using(every, function.id)
            for channel_id, others in using.items():
                # Of those that use it: one that chose another output since is still in the order, and
                # decides nothing here
                users = {function.id, *(other_id for other_id, _ in others)}
                first = next((one for one in orders.get(channel_id, ()) if one in users), "")
                decides = "This Function" if first == function.id else names.get(first, "")
                others_names = [name for _, name in others]
                shared[channel_id] = shared_text(others_names, decides)
                without[channel_id] = without_text(others_names)
            for channel_id, others in devices.others_using(every, function.id, option_tools.KEEPS_OFF).items():
                keeping = f"{_listed([name for _, name in others])} can keep this output off."
                shared[channel_id] = f"{shared.get(channel_id, '')} {keeping}".strip()
        return replace(
            picks, commands=commands, shared=shared, without=without, methods=listed_methods, values=values, draw=draw
        )

    def units_for(options: Sequence[Mapping[str, Any]]) -> Mapping[str, tuple[str, str]]:
        """The units of the measurements there are, for a form with values of one."""
        if not any(option["type"] in ("measurement_value", "group_list") for option in options):
            return {}
        return _measured_units(devices.all())

    def lists_of(device: DeviceInfo) -> list[tuple[str, str]]:
        """The lists of Actions a device has, each as its ID and what its module calls it ("" where
        there's one). None for a device that runs no Actions."""
        module = registry.find(device.kind, device.module)
        declared = module.declaration.get("actions") if module is not None else None
        labels = (
            {one["id"]: str(one.get("label") or one["id"]) for one in declared} if isinstance(declared, list) else {}
        )
        return [(which, labels.get(which, "")) for which in action_lists(device.kind, module)]

    async def action_views(parent: DeviceInfo, may_move: bool = False) -> list[ActionList]:
        """A device's Actions, list by list in their order, each with how it's doing."""
        lists = lists_of(parent)
        if not lists:
            return []
        module = registry.find(parent.kind, parent.module)
        declared = module.declaration.get("actions") if module is not None else None
        helps = {one["id"]: str(one.get("help", "")) for one in declared} if isinstance(declared, list) else {}
        its = await run_in_threadpool(devices.all, None, parent.id)
        states = await daemon.devices() if parent.enabled and any(one.enabled for one in its) else {}
        known = {which for which, _ in lists}
        left = [one for one in its if one.action_list not in known]
        if left:
            # The module had another list once: what's in it never runs, and can be put in one that's there
            lists = [*lists, (left[0].action_list, "In a list that isn't there any more")]
        found = []
        for which, label in lists:
            inside = [one for one in its if one.action_list == which or (one in left and which not in known)]
            moves = ways([one.id for one in inside]) if may_move and which in known else {}
            views = []
            for one in inside:
                status = states.get(one.id) or {}
                state = (
                    "inactive"
                    if not one.enabled
                    else "ready"
                    if not parent.enabled
                    else str(status.get("state", "unknown"))
                )
                up, down = moves.get(one.id, (None, None))
                views.append(
                    ActionView(
                        one,
                        registry.find(one.kind, one.module),
                        state,
                        str(status.get("message") or ""),
                        str(status.get("doing") or ""),
                        status.get("last_run_at"),
                        up,
                        down,
                    )
                )
            found.append(ActionList(which, label, views, which in known, helps.get(which, "")))
        return found

    def command_views(device: DeviceInfo, module: LoadedModule | None, picks: forms.Picks) -> list[CommandView]:
        """The commands of a device, each with the fields it asks for. "Measure now" has a button of its own."""
        found = []
        for command in offered(module, device.options):
            if device.module == RUN_MODULE and command["id"] == "set_value":
                # The run's own part has that, with the program's values by their names and in their units
                continue
            fields = command.get("fields", [])
            begins = option_tools.to_stored(option_tools.validate(option_tools.build_model("fields", fields), {}))
            asked = forms.fields(
                fields, begins, units=registry.units, picks=picks, device_id=device.id, around=device.options
            )
            for one in asked:
                # The device's own form is the one that's drawn again when an option changes
                one.controls = False
            label, says, confirm = (str(command.get(name, "")) for name in ("label", "help", "confirm"))
            found.append(CommandView(command["id"], label, says, confirm, asked, bool(command.get("advanced"))))
        return found

    def context(login: LoginInfo, **more: Any) -> dict[str, Any]:
        user, form_of = login.user, more.get("action") or more.get("device")
        return {
            "active": kind.path,
            "kind": kind,
            # Where the form asks what's there to choose from, for a module that finds it
            "finds_at": f"/find/{form_of.kind}/{form_of.module}" if isinstance(form_of, DeviceInfo) else "",
            "may_edit": user.may(Permission.EDIT_SETTINGS),
            "may_run": user.may(Permission.EDIT_CONTROLLERS),
        } | more

    # The list: the one arrangement, with the other kinds left out

    @app.get(base, response_class=HTMLResponse)
    async def device_list(request: Request) -> Response:
        login = await run_in_threadpool(may_see, request)
        return await arrangement_page(site, rows, request, login, kind.path)

    @app.get(base + "/arrange")
    async def arrange(request: Request) -> Response:
        # Where arranging was before there was one arrangement for all
        return RedirectResponse(f"{base}?arrange=1", 303)

    @app.get(base + "/add", response_class=HTMLResponse)
    async def add_page(request: Request, q: str = "", group: str = "", new_group: str = "") -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        return await add_form(request, login, q, group, new_group)

    async def add_form(
        request: Request,
        login: LoginInfo,
        q: str = "",
        group: str = "",
        new_group: str = "",
        status: int = 200,
        problem: str = "",
    ) -> Response:
        """The modules to add one of, with the group to list it in. Again with what was wrong, when it
        couldn't be added where it was to go."""
        words = q.casefold().split()
        modules = [module for module in registry.all(kind.key) if _matches(module, words)]
        template = "partials/module_list.html" if request.headers.get("HX-Request") else "device_add.html"
        problems = registry.problems if login.user.may(Permission.EDIT_CODE) else {}
        groups = await run_in_threadpool(devices.groups)
        # In no group at first. One that's gone since counts as none.
        chosen = group if group == "new" or any(one.id == group for one in groups) else ""
        more = context(
            login,
            modules=modules,
            q=q,
            problems=problems,
            groups=groups,
            group=chosen,
            new_group=new_group.strip(),
            problem=problem,
        )
        return site.page(request, template, login, status=status, **more)

    @app.post(base + "/add")
    async def add(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        module_id, chosen = _text(form, "module"), _text(form, "group")

        def add_it() -> DeviceInfo:
            if registry.find(kind.key, module_id) is None:
                raise LookupError(f"There's no {kind.singular} module with the ID {module_id}")
            if chosen == "new":
                # A new group is made with the first device that goes in it, or not at all
                return devices.add(kind.key, module_id, new_group=_text(form, "new_group"))
            return devices.add(kind.key, module_id, group_id=chosen or None)

        try:
            device = await run_in_threadpool(add_it)
        except LookupError as error:
            raise site.refused(str(error), 400) from None
        except NotFound:
            # The group was deleted since the page was loaded. Not added to no group in its place: where
            # it goes was chosen, so it's chosen again.
            gone = "The group that was chosen isn't there any more. Choose where to list it, and add it again."
            return await add_form(request, login, status=404, problem=gone)
        except ServiceError as error:
            typed = _text(form, "new_group") if chosen == "new" else ""
            return await add_form(request, login, "", chosen, typed, 400, f"Not added. {error}")
        site.told.tell()
        return RedirectResponse(f"{base}/{device.id}?added=1", 303)

    # A device's own page

    async def run_place(device: DeviceInfo, waits: bool) -> Any:
        """Where a run is in its program, and what goes by it. None for any other device.

        :param waits: it waits until the system's clock is right
        """
        # Imported here: the methods' pages use this module's parts
        from mycodo.web.methods import run_of

        if device.module != RUN_MODULE:
            return None
        kept = (await daemon.runs()).get(device.id) if device.enabled else None
        return await run_in_threadpool(run_of, site, device, waits, kept)

    async def device_page(
        request: Request,
        login: LoginInfo,
        device: DeviceInfo,
        status: int = 200,
        typed: Mapping[str, Any] | None = None,
        errors: Mapping[str, str] | None = None,
        problem: str = "",
        note: str = "",
        confirm: Mapping[str, Any] | None = None,
    ) -> Response:
        """The page, as saved or with what was typed and what's wrong with it."""
        if not login.user.may(Permission.VIEW_SETTINGS):
            # A role that may run devices and not see their settings: what went wrong, and no page
            raise site.refused(problem or "Your role doesn't allow this page", status if status >= 400 else 403)
        found = await row(device)
        module = found.module
        values = dict(device.options) | dict((typed or {}).get("options", {}))
        picks = await run_in_threadpool(picks_for, device)
        option_fields = (
            forms.fields(
                module.options,
                values,
                errors,
                device.saved_secrets,
                login.user.may(Permission.EDIT_CODE),
                typed_again=typed is not None,
                pins=await pins_for(module.options),
                device_id=device.id,
                units=registry.units,
                picks=picks,
                saved=device.options,
            )
            if module is not None
            else []
        )
        may_edit, may_run = login.user.may(Permission.EDIT_SETTINGS), login.user.may(Permission.EDIT_CONTROLLERS)
        lists = await action_views(device, may_edit) if kind.key in WITH_ACTIONS else []
        every = [view for one in lists for view in one.actions]
        units = registry.units
        unit_choices = {
            one.id: [(unit, _unit_name(units, unit)) for unit in devices.display_units(one.kind, one.storage_unit)]
            for one in device.measurements
        }
        used = await run_in_threadpool(devices.used_by_lines, device.id)
        left_out = device.id in await run_in_threadpool(site.notifications.left_out)
        run = await run_place(device, found.waits_for_clock)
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
                channel_confirm=confirm,
                fields=option_fields,
                unit_choices=unit_choices,
                can_be_automatic={one.id: bool(automatic(one.storage_unit, None)) for one in device.measurements},
                periodic=device.period is not None,
                problem=problem,
                note=note,
                may_logs=login.user.may(Permission.VIEW_LOGS),
                others=await run_in_threadpool(other_channels, device) if kind.key == "output" else [],
                used=used,
                left_out=(typed or {}).get("left_out", left_out),
                run=run,
                orders=_orders(device, used),
                may_be_left=module is not None and can_be_left(module),
                pages={one.key: one.path for one in KINDS},
                lines=await daemon.log(device.id) if login.user.may(Permission.VIEW_LOGS) else [],
                # Saving options that choose a device to run needs the permission to run one
                may_save=may_edit and (may_run or not chooses_devices(module)),
                commands=command_views(device, module, picks),
                measured_help=_measured_help(device, module),
                rescaled={
                    one.id: rescale.in_words(one.transform) if one.transform else ""
                    for one in device.measurements
                    if one.can_be_rescaled
                },
                uses=await run_in_threadpool(devices.uses_lines, device.id) if kind.key in WITH_ACTIONS else [],
                list_choices=lists_of(device) if kind.key in WITH_ACTIONS else [],
                in_order=bool(lists_undone(module)),
                lists=lists,
                actions_inactive=sum(not view.action.enabled for view in every),
                actions_count=len(every),
                action_modules=[one for one in registry.all("action") if kind.key in one.declaration["applies_to"]],
                start_over=device.actions_again == START_OVER,
            ),
        )

    def needs_run(login: LoginInfo, module: LoadedModule | None) -> None:
        """Raises a refusal for options that choose a device to activate or to run a command of, from a role
        that may not run devices: what it saved would do it in its place."""
        if chooses_devices(module) and not login.user.may(Permission.EDIT_CONTROLLERS):
            raise site.refused(
                "These options choose a device to activate or to run a command of, so saving them needs the "
                "permission to run devices, which your role hasn't",
                403,
            )

    def added_run(device: DeviceInfo, run_id: str) -> DeviceInfo | None:
        """The run that was added as this was saved, if this goes by it."""
        if not any(value == {"device": run_id} for value in device.options.values()):
            return None
        try:
            return devices.get(run_id)
        except NotFound:
            return None

    @app.get(base + "/{device_id}", response_class=HTMLResponse)
    async def show(request: Request, device_id: str, added: str = "", saved: str = "") -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find, device_id)
        note = ""
        if added:
            note = f"The {kind.singular} is added. Set it up below, then activate it."
        elif saved:
            note = "Saved and activated." if saved == "active" else "Saved."
            run = await run_in_threadpool(added_run, device, request.query_params.get("run", ""))
            if run is not None:
                goes_by = Markup('{} This goes by the Function <a href="/functions/{}">{}</a>, which runs the program.')
                note = goes_by.format(note, run.id, run.name)
                if not run.enabled:
                    note += " Activate that to begin it."
        elif request.query_params.get("deleted"):
            note = "The Action is deleted."
        return await device_page(request, login, device, note=note)

    def add_run(module: LoadedModule, path: str, options: dict[str, Any]) -> tuple[DeviceInfo, bool] | None:
        """Choose a Function that runs the program chosen in an option as the run it goes by: one that's there, or one
        that's added, which the second says. One that's there does unless it goes by another measurement for the value
        this holds: that's another kettle. None where there's no such option, or nothing chosen. Raises InvalidOptions
        where the measurement can't be the one, or several do."""
        declared = option_tools.option_at(module.options, path) or {}
        program = (options.get(path) or {}).get("method")
        if not program or not declared.get("by"):
            return None
        try:
            name, runs = site.methods.get(program).name, site.methods.built(program)[0]
        except NotFound:
            return None
        its: dict[str, Any] = {PROGRAM: {"method": program}}
        of = str(declared.get("values_of", ""))
        which = option_tools.value_of(module.options, options, path)

        def measures(run: DeviceInfo) -> Any:
            """What a run has for the value that this goes by."""
            if not which:
                return run.options.get("measurement")
            listed = run.options.get("others") or []
            return next((one.get("measurement") for one in listed if one.get("value") == which), None)

        its_runs = [
            one for one in devices.all() if one.module == RUN_MODULE and one.options.get(PROGRAM) == its[PROGRAM]
        ]
        waits = bool(of) and isinstance(runs, Program) and which in waiting.waited_for(runs)
        if measured := options.get(of):
            its |= {"others": [{"value": which, "measurement": measured}]} if which else {"measurement": measured}
        same = [run for run in its_runs if measured and measures(run) == measured]
        fits = same[:1] or [run for run in its_runs if not waits or (measured and measures(run) is None)]
        if len(fits) > 1:
            raise InvalidOptions({path: 'Several Functions run this program. Choose one under "Goes by the run"'})
        if fits:
            options[declared["by"]] = {"device": fits[0].id}
            return fits[0], False
        try:
            run = devices.add("function", RUN_MODULE, name=name, options=its)
        except InvalidOptions as error:
            wrong = {}
            for option, why in error.errors.items():
                if option == "measurement" and not which:
                    wrong[of] = why
                elif option in ("measurement", "others"):
                    # It waits for more than what's measured here
                    wrong[path] = (
                        f'{why}. Add the Function "Run a Program" yourself for that, and choose it under "Goes by the '
                        'run"'
                    )
                else:
                    wrong[path] = why
            raise InvalidOptions(wrong) from None
        options[declared["by"]] = {"device": run.id}
        return run, True

    @app.post(base + "/{device_id}", response_class=HTMLResponse)
    async def save(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        module = registry.find(device.kind, device.module)
        needs_run(login, module)
        activate = "activate" in form
        if activate and not login.user.may(Permission.EDIT_CONTROLLERS):
            raise site.refused("Activating needs the permission to run devices, which your role hasn't", 403)
        may_code = login.user.may(Permission.EDIT_CODE)
        typed: dict[str, Any] = {
            "name": _text(form, "name"),
            "period": _text(form, "period"),
            "start_offset": _text(form, "start_offset"),
            "log_level": _text(form, "log_level") or device.log_level,
        }
        if "shown.left_out" in form:
            typed["left_out"] = "left_out" in form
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
            measured = await run_in_threadpool(units_for, module.options)
            typed["options"] = forms.read(
                module.options, form, device.options, may_code, units=registry.units, measured=measured, wrong=errors
            )
            changes["options"] = typed["options"]
        run, before = None, dict(typed.get("options") or {})
        new_run = False
        if module is not None and (path := _text(form, "run_it")) and not errors:
            try:
                if chosen := await run_in_threadpool(add_run, module, path, typed["options"]):
                    run, new_run = chosen
            except InvalidOptions as error:
                errors = dict(error.errors)
        if not errors:
            try:
                await run_in_threadpool(lambda: devices.update(device.id, edit_code=may_code, **changes))
            except InvalidOptions as error:
                errors = dict(error.errors)
            except Incomplete as error:
                errors = dict.fromkeys(error.missing, "The device is active and can't run without this")
            except ServiceError as error:
                said = str(error)
                errors = {"period" if "period" in said else "name" if "name" in said else "refused": said}
        if errors and run is not None:
            if new_run:
                # Nothing goes by it
                await run_in_threadpool(devices.delete, run.id)
            typed["options"] = before
        if errors:
            # What's wrong with the options together, as the module's own check says it, has no field of its own
            together, refused = errors.pop("options", ""), errors.pop("refused", "")
            problem = (
                refused if refused else f"Not saved: {together}" if together else "Not saved: see what's marked below."
            )
            return await device_page(request, login, device, 400, typed, errors, problem=problem)
        if "left_out" in typed:
            leave = typed["left_out"]
            if await run_in_threadpool(site.notifications.leave_out, device.id, leave):
                await daemon.notifications(changed=True)
        if activate:
            # Saved first, so what was typed is kept when it can't be activated yet
            missing: dict[str, str] = {}
            problem = ""
            try:
                await run_in_threadpool(lambda: devices.update(device.id, enabled=True))
            except Incomplete as error:
                missing = dict.fromkeys(error.missing, "Needed before the device can be activated")
                problem = "Saved, and not activated: set what's marked below first."
            except (ServiceError, InvalidOptions) as error:
                problem = f"Saved, and not activated. {error}"
            if problem:
                await daemon.reload(device.id)
                device = await run_in_threadpool(find, device_id)
                return await device_page(request, login, device, 400, errors=missing, problem=problem)
        await daemon.reload(device.id)
        by = f"&run={run.id}" if run is not None else ""
        return RedirectResponse(f"{base}/{device.id}?saved={'active' if activate else '1'}{by}", 303)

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
            picks = await run_in_threadpool(picks_for, device)
            values = forms.read(
                module.options, form, device.options, may_code, units=registry.units, measured=picks.measured
            )
            found = forms.fields(
                module.options,
                values,
                None,
                device.saved_secrets,
                may_code,
                pins=await pins_for(module.options),
                device_id=device.id,
                units=registry.units,
                picks=picks,
                saved=device.options,
                form=form,
            )
        return site.page(request, "partials/option_fields.html", login, **context(login, fields=found, device=device))

    @app.post(base + "/{device_id}/measurements")
    async def save_measurements(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)

        changes = {
            one.id: {
                "name": _text(form, f"name.{one.id}"),
                "enabled": f"enabled.{one.id}" in form,
                "display_unit": _text(form, f"unit.{one.id}") or None,
            }
            for one in device.measurements
        }
        try:
            # All of them or none: one that's wrong doesn't leave the ones before it changed
            await run_in_threadpool(devices.update_measurements, device.id, changes)
        except ServiceError as error:
            return await device_page(request, login, device, 400, problem=str(error))
        if any(changes[one.id]["enabled"] != one.enabled for one in device.measurements):
            # What's recorded is a reason to start it again. The unit it's shown in is only said to the daemon.
            await daemon.reload(device.id)
        elif any(changes[one.id]["display_unit"] != one.display_unit for one in device.measurements):
            await daemon.units_changed(device.id)
        return RedirectResponse(f"{base}/{device.id}?saved=1#measurements", 303)

    def find_rescaled(device_id: str, measurement_id: str) -> tuple[DeviceInfo, MeasurementInfo]:
        """A device with one of its measurements that can be rescaled."""
        device = find(device_id)
        for one in device.measurements:
            if one.id == measurement_id and one.can_be_rescaled:
                return device, one
        raise site.refused("There's no such measurement, or it can't be rescaled", 404)

    def rescale_fields(
        one: MeasurementInfo, values: Mapping[str, Any], errors: Mapping[str, str] | None = None
    ) -> list[forms.Field]:
        return forms.fields(rescale.OPTIONS, values, errors, units=registry.units)

    def rescaling_of(one: MeasurementInfo) -> dict[str, Any]:
        return rescale.as_options(one.kind, one.source_unit, one.transform)

    async def rescale_page(
        request: Request,
        login: LoginInfo,
        device: DeviceInfo,
        one: MeasurementInfo,
        values: Mapping[str, Any],
        errors: Mapping[str, str] | None = None,
        problem: str = "",
    ) -> Response:
        here, units = f"{base}/{device.id}/measurements/{one.id}/rescale", registry.units
        more = context(
            login,
            device=device,
            measurement=one,
            measured_name=one.name or _kind_name(units, one.reported_kind),
            reported=", ".join((_kind_name(units, one.reported_kind), _unit_name(units, one.reported_unit))),
            fields=rescale_fields(one, values, errors),
            form_at=here,
            problem=problem,
            emptied=await run_in_threadpool(devices.dashboards_with_its_values, one.id),
            may_edit=login.user.may(Permission.EDIT_SETTINGS),
        )
        return site.page(request, "rescale.html", login, status=400 if problem else 200, **more)

    @app.get(base + "/{device_id}/measurements/{measurement_id}/rescale", response_class=HTMLResponse)
    async def show_rescale(request: Request, device_id: str, measurement_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        device, one = await run_in_threadpool(find_rescaled, device_id, measurement_id)
        return await rescale_page(request, login, device, one, rescaling_of(one))

    @app.post(base + "/{device_id}/measurements/{measurement_id}/rescale/form", response_class=HTMLResponse)
    async def redraw_rescale(request: Request, device_id: str, measurement_id: str) -> Response:
        """Its fields again, for what's typed so far. Nothing is saved."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device, one = await run_in_threadpool(find_rescaled, device_id, measurement_id)
        found = rescale_fields(one, forms.read(rescale.OPTIONS, form, rescaling_of(one), units=registry.units))
        more = context(login, fields=found, device=device, form_at=request.url.path.removesuffix("/form"))
        return site.page(request, "partials/option_fields.html", login, **more)

    @app.post(base + "/{device_id}/measurements/{measurement_id}/rescale")
    async def save_rescale(request: Request, device_id: str, measurement_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device, one = await run_in_threadpool(find_rescaled, device_id, measurement_id)
        values = forms.read(rescale.OPTIONS, form, rescaling_of(one), units=registry.units)
        try:
            await run_in_threadpool(devices.update_measurements, device.id, {one.id: {"rescale": values}})
        except InvalidOptions as error:
            problem = "Not saved: see what's marked below."
            return await rescale_page(request, login, device, one, values, error.errors, problem)
        except ServiceError as error:
            return await rescale_page(request, login, device, one, values, problem=f"Not saved. {error}")
        await daemon.reload(device.id)
        return RedirectResponse(f"{base}/{device.id}?saved=1#measurements", 303)

    @app.post(base + "/{device_id}/active")
    async def set_active(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        problem, missing = await operate.activate(daemon, devices, device.id, _text(form, "active") == "on")
        if problem:
            return await device_page(request, login, device, 400, errors=missing, problem=problem)
        back = _text(form, "back")
        known = (base, f"{base}/{device.id}", f"/{OVERVIEW}")
        return RedirectResponse(back if back in known else f"{base}/{device.id}", 303)

    @app.post(base + "/{device_id}/measure", response_class=HTMLResponse)
    async def measure_now(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        problem, measured = "", []
        try:
            values = await daemon.measure(device.id, pre_output.seconds(device.options))
        except DaemonDown:
            problem = "The daemon isn't running, so nothing can be measured."
        except DaemonRefused as error:
            problem = str(error)
        else:
            measured = _measured(registry.units, device, values)
        return site.page(request, "partials/measured.html", login, **context(login, problem=problem, measured=measured))

    @app.post(base + "/{device_id}/bus/{option_id}", response_class=HTMLResponse)
    async def bus(request: Request, device_id: str, option_id: str) -> Response:
        """What answers on the I2C bus that's chosen in the form, saved or not."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        found = await look_on_bus(site, registry.find(device.kind, device.module), device.options, option_id, form)
        return site.page(request, "partials/bus.html", login, **context(login, device=device, **found))

    @app.get(base + "/{device_id}/delete", response_class=HTMLResponse)
    async def delete_page(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        device = await run_in_threadpool(find, device_id)
        uses = await run_in_threadpool(devices.used_by_lines, device.id)
        loses = await run_in_threadpool(devices.not_kept_off_without, device.id)
        return site.page(request, "device_delete.html", login, **context(login, device=device, uses=uses, loses=loses))

    @app.post(base + "/{device_id}/delete")
    async def delete(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        try:
            await run_in_threadpool(devices.delete, device.id, "clear" in form)
        except InUse:
            # Something started using it since the page that asked was shown: asked again, with it
            loses = await run_in_threadpool(devices.not_kept_off_without, device.id)
            uses = await run_in_threadpool(devices.used_by_lines, device.id)
            shown = context(login, device=device, uses=uses, loses=loses)
            page = site.page(request, "device_delete.html", login, status=409, **shown)
            return page
        await daemon.reload(device.id)
        site.told.tell()
        return RedirectResponse(base, 303)

    # A device's commands, as its module declares them

    @app.post(base + "/{device_id}/commands/{command_id}", response_class=HTMLResponse)
    async def run_command(request: Request, device_id: str, command_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        device = await run_in_threadpool(find, device_id)
        module = registry.find(device.kind, device.module)
        command = next((one for one in declared_commands(module) if one["id"] == command_id), None)
        if command is None:
            raise site.refused("There's no such command", 404)
        measured = await run_in_threadpool(units_for, command.get("fields", []))
        problem, said, wrong = await operate.command(
            daemon, registry.units, device.id, device.options, command, form, measured, f"the user {login.user.name}"
        )
        more = context(login, problem=problem, said=said, wrong=wrong)
        return site.page(request, "partials/said.html", login, **more)

    if kind.key in WITH_ACTIONS:
        _action_pages(app, site, kind, find, context, picks_for, lists_of, action_views, needs_run, device_page)

    # An Output's channels: switched, held, and set up

    def other_channels(device: DeviceInfo) -> list[tuple[str, str]]:
        """Every Output's channels, for "never on together with": ID, and what it's called."""
        return [
            (channel.id, channel_label(other.name, len(other.channels), channel.name, channel.number))
            for other in devices.all("output")
            for channel in other.channels
        ]

    def own_channel(device: DeviceInfo, channel_id: str) -> ChannelInfo:
        found = next((channel for channel in device.channels if channel.id == channel_id), None)
        if found is None:
            raise site.refused("There's no such channel", 404)
        return found

    async def channels_answer(
        request: Request,
        login: LoginInfo,
        device: DeviceInfo,
        problem: str = "",
        note: str = "",
        confirm: Mapping[str, Any] | None = None,
    ) -> Response:
        """After a switch or a hold: the channels again where the page asked for them. A form sent without the
        page's script goes back to the page, so reloading it sends nothing again; the page itself only when
        there's a problem to show, or something to ask.

        :param confirm: an override that something keeps off: asked once more, with why"""
        if not request.headers.get("HX-Request") and not problem and confirm is None:
            return RedirectResponse(f"{base}/{device.id}#channels", 303)
        if request.headers.get("HX-Request"):
            views = await channel_views(device)
            return site.page(
                request,
                "partials/channels.html",
                login,
                **context(login, device=device, channels=views, channel_problem=problem, channel_confirm=confirm),
            )
        return await device_page(
            request, login, device, 409 if problem or confirm else 200, problem=problem, note=note, confirm=confirm
        )

    if kind.key == "output":

        @app.get(base + "/{device_id}/channels", response_class=HTMLResponse)
        async def channels_part(request: Request, device_id: str) -> Response:
            login = await run_in_threadpool(may_see, request)
            device = await run_in_threadpool(find_for_part, device_id)
            if device is None:
                return gone(request, login)
            views = await channel_views(device)
            return site.page(request, "partials/channels.html", login, **context(login, device=device, channels=views))

        @app.post(base + "/{device_id}/channels/{channel_id}/set", response_class=HTMLResponse)
        async def switch(request: Request, device_id: str, channel_id: str) -> Response:
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            own_channel(device, channel_id)
            problem = await operate.switch(daemon, channel_id, form, f"the user {login.user.name}")
            return await channels_answer(request, login, device, problem)

        @app.post(base + "/{device_id}/channels/{channel_id}/hold", response_class=HTMLResponse)
        async def hold(request: Request, device_id: str, channel_id: str) -> Response:
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            own_channel(device, channel_id)
            problem = await operate.hold(daemon, channel_id, form, f"the user {login.user.name}")
            return await channels_answer(request, login, device, problem)

        @app.post(base + "/{device_id}/channels/{channel_id}/override", response_class=HTMLResponse)
        async def override(request: Request, device_id: str, channel_id: str) -> Response:
            """A manual override: what it's switched to, and for how long. Ended with ``end``."""
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            own_channel(device, channel_id)
            problem, confirm = await operate.override(daemon, channel_id, form, f"the user {login.user.name}")
            return await channels_answer(request, login, device, problem, confirm=confirm)

        @app.post(base + "/{device_id}/channels/{channel_id}/allow", response_class=HTMLResponse)
        async def allow(request: Request, device_id: str, channel_id: str) -> Response:
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            own_channel(device, channel_id)
            problem = await operate.allow(daemon, channel_id)
            return await channels_answer(request, login, device, problem)

        @app.post(base + "/{device_id}/channels/{channel_id}/order")
        async def channel_order(request: Request, device_id: str, channel_id: str) -> Response:
            """Which of the Functions that use a channel decide alone, and in which order."""
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            channel = own_channel(device, channel_id)
            ranked = []
            for at, function in enumerate(one for one in form.getlist("function") if isinstance(one, str)):
                typed = _text(form, f"rank.{function}")
                # isdecimal and not isdigit, which is true for "²" too, and no more digits than a place has
                if typed.isascii() and typed.isdecimal() and len(typed) <= 6 and int(typed) > 0:
                    # Two with the same number stay in the order they were shown in
                    ranked.append((int(typed), at, function))
            order = [function for _, _, function in sorted(ranked)]
            try:
                await run_in_threadpool(lambda: devices.update_channel(channel.id, settings={"order": order}))
            except ServiceError as error:
                return await device_page(request, login, device, 400, problem=f"Not saved. {error}")
            await daemon.reload(device.id)
            return RedirectResponse(f"{base}/{device.id}?saved=order#used-by", 303)

        @app.post(base + "/{device_id}/channels/{channel_id}/settings", response_class=HTMLResponse)
        async def channel_settings(request: Request, device_id: str, channel_id: str) -> Response:
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            channel = own_channel(device, channel_id)
            settings: dict[str, Any] = {}
            problem = ""
            for name in ("default", "shutdown"):
                typed = _text(form, name)
                if typed == "duty":
                    try:
                        settings[name] = float(_text(form, f"{name}_duty"))
                    except ValueError:
                        problem = "A duty cycle is a number from 0 to 100"
                elif typed:
                    settings[name] = typed
            for name in ("force", "record_inverted"):
                # A box that isn't ticked isn't sent: the page says which there are
                if name in form.getlist("flag"):
                    settings[name] = _text(form, name) == "true"
            for name in ("min_on", "min_off", "max_on"):
                typed = _text(form, name)
                try:
                    settings[name] = float(typed) if typed else 0.0
                except ValueError:
                    problem = "A time is a number of seconds"
            after = _text(form, "after_max_on")
            if after == "rest":
                try:
                    settings["after_max_on"] = _number(_text(form, "after_max_on_rest"))
                except ValueError:
                    problem = "The rest after the longest time on is a number of seconds"
            else:
                settings["after_max_on"] = after or None
            if settings.get("max_on") and not after:
                problem = "Choose what happens after the longest time on"
            settings["interlocks"] = []
            for other in form.getlist("interlock"):
                if isinstance(other, str) and other:
                    typed = _text(form, f"interlock_wait_{other}")
                    try:
                        settings["interlocks"].append({"channel": other, "wait": float(typed) if typed else 0.0})
                    except ValueError:
                        problem = "A time is a number of seconds"
            if problem:
                return await device_page(request, login, device, 400, problem=f"Not saved: {problem}")
            try:
                # A form without the name field leaves the name as it is
                named: dict[str, Any] = {"name": _text(form, "name")} if "name" in form else {}
                await run_in_threadpool(lambda: devices.update_channel(channel.id, settings=settings, **named))
            except ServiceError as error:
                return await device_page(request, login, device, 400, problem=f"Not saved: {error}")
            # Taken up as the Output runs: nothing is switched
            await daemon.reload(device.id)
            return RedirectResponse(f"{base}/{device.id}?saved=1#channel-{channel.id}", 303)

    # The parts of those pages that keep themselves up to date

    def find_for_part(device_id: str) -> DeviceInfo | None:
        """A device for a part of a page that shows it. None for one that was deleted since the page was
        shown: the part then says so, where an error wouldn't be put into the page."""
        try:
            return find(device_id)
        except site.refused:
            return None

    def gone(request: Request, login: LoginInfo) -> Response:
        """The part for a device that was deleted since the page was shown. It takes the place of the
        part that asked, so nothing asks again."""
        response = site.page(request, "partials/gone.html", login, as_row=False)
        response.headers["HX-Reswap"] = "outerHTML"
        return response

    @app.get(base + "/{device_id}/row", response_class=HTMLResponse)
    async def row_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find_for_part, device_id)
        if device is None:
            return site.page(request, "partials/gone.html", login, as_row=True)
        # The page the row is on: where its buttons lead back to
        here = OVERVIEW if request.query_params.get("on") == OVERVIEW else kind.path
        return site.page(request, "partials/device_row.html", login, **context(login, row=await row(device), here=here))

    @app.get(base + "/{device_id}/state", response_class=HTMLResponse)
    async def state_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(may_see, request)
        device = await run_in_threadpool(find_for_part, device_id)
        if device is None:
            return gone(request, login)
        return site.page(request, "partials/device_state.html", login, **context(login, row=await row(device)))

    @app.get(base + "/{device_id}/run", response_class=HTMLResponse)
    async def run_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        device = await run_in_threadpool(find_for_part, device_id)
        if device is None:
            return gone(request, login)
        run = await run_place(device, (await row(device)).waits_for_clock)
        if run is None:
            return gone(request, login)
        return site.page(request, "partials/run_place.html", login, **context(login, run=run))

    if kind.key == "function":

        @app.post(base + "/{device_id}/run/{what}", response_class=HTMLResponse)
        async def run_changed(request: Request, device_id: str, what: str) -> Response:
            """Something that's to do in a run's step was done, or a value is to be something else in it: its part of
            the page again."""
            login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
            form = await request.form()
            site.checked(request, login, _text(form, "csrf"))
            device = await run_in_threadpool(find, device_id)
            module = registry.find(device.kind, device.module)
            command = next((one for one in declared_commands(module) if one["id"] == "done"), None)
            if command is None or device.module != RUN_MODULE or what not in ("done", "set"):
                raise site.refused("There's no such command", 404)
            by = f"the user {login.user.name}"
            if what == "set":
                # Imported here: they use this module's parts
                from mycodo.web.programs import set_by_form

                wanted = str((device.options.get("program") or {}).get("method") or "")
                try:
                    program = await run_in_threadpool(site.methods.get, wanted)
                except ServiceError:
                    raise site.refused("It has no program that runs", 409) from None
                problem = await set_by_form(daemon, registry.units, program, device.id, form, by)
            else:
                problem, _, _ = await operate.command(
                    daemon, registry.units, device.id, device.options, command, form, {}, by
                )
            if not request.headers.get("HX-Request") or not login.user.may(Permission.VIEW_SETTINGS):
                if problem:
                    raise site.refused(problem, 400)
                return RedirectResponse(f"{base}/{device.id}", 303)
            run = await run_place(device, (await row(device)).waits_for_clock)
            if run is None:
                return gone(request, login)
            return site.page(request, "partials/run_place.html", login, **context(login, run=run, problem=problem))

    @app.get(base + "/{device_id}/log", response_class=HTMLResponse)
    async def log_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_LOGS)
        device = await run_in_threadpool(find_for_part, device_id)
        if device is None:
            return gone(request, login)
        lines = await daemon.log(device.id)
        return site.page(request, "partials/device_log.html", login, **context(login, lines=lines, device=device))

    return rows


def _action_pages(
    app: FastAPI,
    site: Site,
    kind: Kind,
    find: Callable[[str], DeviceInfo],
    context: Callable[..., dict[str, Any]],
    picks_for: Callable[..., forms.Picks],
    lists_of: Callable[[DeviceInfo], list[tuple[str, str]]],
    action_views: Callable[..., Awaitable[list[ActionList]]],
    needs_run: Callable[[LoginInfo, LoadedModule | None], None],
    device_page: Callable[..., Awaitable[Response]],
) -> None:
    """The Actions of a Function or an Input: added, ordered and run from its page, and each set up on a page
    of its own. An Action isn't active when it's added: it's set up first, and activated when it's right."""
    devices, daemon, registry = site.devices, site.daemon, site.registry
    base = f"/{kind.path}"

    def find_action(device_id: str, action_id: str) -> tuple[DeviceInfo, DeviceInfo]:
        parent = find(device_id)
        try:
            action = devices.get(action_id)
        except ServiceError:
            raise site.refused("There's no such Action", 404) from None
        if action.kind != "action" or action.parent_id != parent.id:
            raise site.refused("There's no such Action", 404)
        return parent, action

    async def view_of(parent: DeviceInfo, action: DeviceInfo) -> ActionView:
        every = [view for one in await action_views(parent) for view in one.actions]
        found = next((view for view in every if view.action.id == action.id), None)
        return found or ActionView(action, registry.find(action.kind, action.module), "unknown")

    async def action_page(
        request: Request,
        login: LoginInfo,
        parent: DeviceInfo,
        action: DeviceInfo,
        status: int = 200,
        typed: Mapping[str, Any] | None = None,
        errors: Mapping[str, str] | None = None,
        problem: str = "",
        note: str = "",
    ) -> Response:
        """An Action's page, as saved or with what was typed and what's wrong with it."""
        user = login.user
        if not user.may(Permission.VIEW_SETTINGS):
            raise site.refused(problem or "Your role doesn't allow this page", status if status >= 400 else 403)
        module = registry.find(action.kind, action.module)
        values = dict(action.options) | dict((typed or {}).get("options", {}))
        fields = (
            forms.fields(
                module.options,
                values,
                errors,
                action.saved_secrets,
                user.may(Permission.EDIT_CODE),
                typed_again=typed is not None,
                device_id=action.id,
                units=registry.units,
                picks=await run_in_threadpool(picks_for, action, parent),
                saved=action.options,
            )
            if module is not None
            else []
        )
        may_edit, may_run = user.may(Permission.EDIT_SETTINGS), user.may(Permission.EDIT_CONTROLLERS)
        more = context(
            login,
            parent=parent,
            device=action,
            module=module,
            view=await view_of(parent, action),
            typed=typed or {},
            errors=errors or {},
            fields=fields,
            lists=lists_of(parent),
            form_at=f"{base}/{parent.id}/actions/{action.id}",
            problem=problem,
            note=note,
            may_save=may_edit and (may_run or not chooses_devices(module)),
            may_logs=user.may(Permission.VIEW_LOGS),
            lines=await daemon.log(action.id) if user.may(Permission.VIEW_LOGS) else [],
        )
        return site.page(request, "action.html", login, status=status, **more)

    def back_to(form: FormData, parent: DeviceInfo, action: DeviceInfo | None = None) -> str:
        """Where a button was pressed: the Action's own page, or the list on the page of its device."""
        own = f"{base}/{parent.id}/actions/{action.id}" if action is not None else ""
        return own if own and _text(form, "back") == own else f"{base}/{parent.id}#actions"

    @app.post(base + "/{device_id}/actions/add")
    async def add_action(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent = await run_in_threadpool(find, device_id)
        module_id, which = _text(form, "module"), _text(form, "list")
        if registry.find("action", module_id) is None:
            return await device_page(request, login, parent, 400, problem="Choose which Action to add.")
        try:
            action = await run_in_threadpool(
                lambda: devices.add("action", module_id, parent_id=parent.id, action_list=which)
            )
        except ServiceError as error:
            return await device_page(request, login, parent, 400, problem=f"Not added. {error}")
        # Only its Actions are taken up: an Input isn't started again for one that was added
        await daemon.reload_actions(parent.id)
        return RedirectResponse(f"{base}/{parent.id}/actions/{action.id}?added=1", 303)

    @app.post(base + "/{device_id}/actions/again")
    async def set_again(request: Request, device_id: str) -> Response:
        """What happens when the Actions are asked for while they still run."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent = await run_in_threadpool(find, device_id)
        # One of the device's own settings, so under the rule for saving them
        needs_run(login, registry.find(parent.kind, parent.module))
        try:
            await run_in_threadpool(lambda: devices.update(parent.id, actions_again=_text(form, "again")))
        except ServiceError as error:
            return await device_page(request, login, parent, 400, problem=f"Not saved. {error}")
        # A setting of the device itself, taken up as any other of its settings
        await daemon.reload(parent.id)
        return RedirectResponse(f"{base}/{parent.id}?saved=1#actions", 303)

    @app.post(base + "/{device_id}/actions/run", response_class=HTMLResponse)
    async def run_list(request: Request, device_id: str) -> Response:
        """Run a whole list now. It isn't waited for: what each Action did is in the log."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent = await run_in_threadpool(find, device_id)
        problem, said = "", "Started. What each Action did is in the log."
        try:
            if not await daemon.run_actions(parent.id, _text(form, "list"), by=f"the user {login.user.name}"):
                problem = "Not started: they still run."
        except DaemonDown:
            problem = "The daemon isn't running, so nothing can be run."
        except DaemonRefused as error:
            problem = str(error)
        return site.page(request, "partials/said.html", login, **context(login, problem=problem, said=said, wrong={}))

    @app.get(base + "/{device_id}/actions", response_class=HTMLResponse)
    async def actions_part(request: Request, device_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        try:
            parent = await run_in_threadpool(find, device_id)
        except site.refused:
            response = site.page(request, "partials/gone.html", login, as_row=False)
            response.headers["HX-Reswap"] = "outerHTML"
            return response
        lists = await action_views(parent, login.user.may(Permission.EDIT_SETTINGS))
        every = [view for one in lists for view in one.actions]
        more = context(
            login,
            device=parent,
            lists=lists,
            actions_inactive=sum(not view.action.enabled for view in every),
            actions_count=len(every),
        )
        return site.page(request, "partials/actions.html", login, **more)

    @app.get(base + "/{device_id}/actions/{action_id}", response_class=HTMLResponse)
    async def show_action(
        request: Request, device_id: str, action_id: str, added: str = "", saved: str = ""
    ) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        parent, action = await run_in_threadpool(find_action, device_id, action_id)
        note = ""
        if added:
            note = "The Action is added, and not active yet. Set it up below, then save and activate it."
        elif saved == "active":
            note = "Saved and activated."
        elif saved:
            note = "Saved." if action.enabled else "Saved. It isn't active yet: it's left out when the list runs."
        return await action_page(request, login, parent, action, note=note)

    @app.post(base + "/{device_id}/actions/{action_id}", response_class=HTMLResponse)
    async def save_action(request: Request, device_id: str, action_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent, action = await run_in_threadpool(find_action, device_id, action_id)
        module = registry.find(action.kind, action.module)
        needs_run(login, module)
        activate = "activate" in form
        if activate and not login.user.may(Permission.EDIT_CONTROLLERS):
            raise site.refused("Activating needs the permission to run devices, which your role hasn't", 403)
        may_code = login.user.may(Permission.EDIT_CODE)
        typed: dict[str, Any] = {
            "name": _text(form, "name"),
            "log_level": _text(form, "log_level") or action.log_level,
            "no_wait": "no_wait" in form,
            "list": _text(form, "list") if "list" in form else action.action_list,
        }
        changes: dict[str, Any] = {"name": typed["name"], "log_level": typed["log_level"], "no_wait": typed["no_wait"]}
        if typed["list"] != action.action_list:
            changes["action_list"] = typed["list"]
        errors: dict[str, str] = {}
        if module is not None:
            picks = await run_in_threadpool(picks_for, action, parent)
            typed["options"] = forms.read(
                module.options,
                form,
                action.options,
                may_code,
                units=registry.units,
                measured=picks.measured,
                wrong=errors,
            )
            changes["options"] = typed["options"]
        try:
            if not errors:
                await run_in_threadpool(lambda: devices.update(action.id, edit_code=may_code, **changes))
        except InvalidOptions as error:
            errors = dict(error.errors)
        except Incomplete as error:
            errors = dict.fromkeys(error.missing, "The Action is active and can't run without this")
        except ServiceError as error:
            return await action_page(request, login, parent, action, 400, typed, problem=f"Not saved. {error}")
        if errors:
            together = errors.pop("options", "")
            problem = f"Not saved: {together}" if together else "Not saved: see what's marked below."
            return await action_page(request, login, parent, action, 400, typed, errors, problem=problem)
        saved = "1"
        if activate:
            # Saved first, so what was typed is kept when it can't be activated yet
            try:
                await run_in_threadpool(lambda: devices.update(action.id, enabled=True))
            except Incomplete as error:
                await daemon.reload(action.id)
                action = await run_in_threadpool(devices.get, action.id)
                missing = dict.fromkeys(error.missing, "Needed before the Action can be activated")
                said = "Saved, and not activated: set what's marked below first."
                return await action_page(request, login, parent, action, 400, errors=missing, problem=said)
            except (ServiceError, InvalidOptions) as error:
                await daemon.reload(action.id)
                action = await run_in_threadpool(devices.get, action.id)
                return await action_page(
                    request, login, parent, action, 400, problem=f"Saved, and not activated. {error}"
                )
            saved = "active"
        await daemon.reload(action.id)
        return RedirectResponse(f"{base}/{parent.id}/actions/{action.id}?saved={saved}", 303)

    @app.post(base + "/{device_id}/actions/{action_id}/form", response_class=HTMLResponse)
    async def redraw_action(request: Request, device_id: str, action_id: str) -> Response:
        """An Action's fields again, for what's chosen so far. Nothing is saved."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent, action = await run_in_threadpool(find_action, device_id, action_id)
        module = registry.find(action.kind, action.module)
        may_code = login.user.may(Permission.EDIT_CODE)
        found = []
        if module is not None:
            picks = await run_in_threadpool(picks_for, action, parent)
            found = forms.fields(
                module.options,
                forms.read(
                    module.options, form, action.options, may_code, units=registry.units, measured=picks.measured
                ),
                None,
                action.saved_secrets,
                may_code,
                device_id=action.id,
                units=registry.units,
                picks=picks,
                saved=action.options,
                form=form,
            )
        more = context(login, fields=found, device=action, form_at=f"{base}/{parent.id}/actions/{action.id}")
        return site.page(request, "partials/option_fields.html", login, **more)

    @app.post(base + "/{device_id}/actions/{action_id}/active")
    async def set_action_active(request: Request, device_id: str, action_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent, action = await run_in_threadpool(find_action, device_id, action_id)
        try:
            await run_in_threadpool(lambda: devices.update(action.id, enabled=_text(form, "active") == "on"))
        except Incomplete as error:
            missing = dict.fromkeys(error.missing, "Needed before the Action can be activated")
            said = "Not activated: set what's marked below first."
            return await action_page(request, login, parent, action, 400, errors=missing, problem=said)
        except (ServiceError, InvalidOptions) as error:
            return await action_page(request, login, parent, action, 400, problem=f"Not activated. {error}")
        await daemon.reload(action.id)
        return RedirectResponse(back_to(form, parent, action), 303)

    @app.post(base + "/{device_id}/actions/{action_id}/move")
    async def move_action(request: Request, device_id: str, action_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent, action = await run_in_threadpool(find_action, device_id, action_id)
        after = (_text(form, "after") or None) if "after" in form else UNSET
        which = _text(form, "list") if "list" in form else UNSET
        try:
            await run_in_threadpool(devices.move_action, action.id, after, which)
        except ServiceError as error:
            return await device_page(request, login, parent, 400, problem=f"Not moved. {error}")
        # The order is nothing an Action's own settings say: the daemon takes it up with its device's others
        await daemon.reload_actions(parent.id)
        return RedirectResponse(f"{base}/{parent.id}#action-{action.id}", 303)

    @app.post(base + "/{device_id}/actions/{action_id}/run", response_class=HTMLResponse)
    async def run_one(request: Request, device_id: str, action_id: str) -> Response:
        """Run one Action now. It isn't waited for: a wait or a ramp can take hours."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent, action = await run_in_threadpool(find_action, device_id, action_id)
        problem, said = "", f"{action.name} is started. What it did is in the log of {parent.name}."
        try:
            await daemon.run_action(action.id, by=f"the user {login.user.name}")
        except DaemonDown:
            problem = "The daemon isn't running, so nothing can be run."
        except DaemonRefused as error:
            problem = str(error)
        return site.page(request, "partials/said.html", login, **context(login, problem=problem, said=said, wrong={}))

    @app.post(base + "/{device_id}/actions/{action_id}/delete")
    async def delete_action(request: Request, device_id: str, action_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, _text(form, "csrf"))
        parent, action = await run_in_threadpool(find_action, device_id, action_id)
        try:
            await run_in_threadpool(devices.delete, action.id)
        except InUse as error:
            users = ", ".join(dict.fromkeys(use.owner_name for use in error.uses))
            said = f"Not deleted: {users} has it chosen. Choose something else there first."
            return await action_page(request, login, parent, action, 409, problem=said)
        await daemon.reload_actions(parent.id)
        return RedirectResponse(f"{base}/{parent.id}?deleted=1#actions", 303)

    @app.get(base + "/{device_id}/actions/{action_id}/state", response_class=HTMLResponse)
    async def action_state(request: Request, device_id: str, action_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        try:
            parent, action = await run_in_threadpool(find_action, device_id, action_id)
        except site.refused:
            response = site.page(request, "partials/gone.html", login, as_row=False)
            response.headers["HX-Reswap"] = "outerHTML"
            return response
        more = context(login, view=await view_of(parent, action), parent=parent)
        return site.page(request, "partials/action_state.html", login, **more)

    @app.get(base + "/{device_id}/actions/{action_id}/log", response_class=HTMLResponse)
    async def action_log(request: Request, device_id: str, action_id: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_LOGS)
        try:
            _, action = await run_in_threadpool(find_action, device_id, action_id)
        except site.refused:
            response = site.page(request, "partials/gone.html", login, as_row=False)
            response.headers["HX-Reswap"] = "outerHTML"
            return response
        lines = await daemon.log(action.id)
        return site.page(request, "partials/device_log.html", login, **context(login, lines=lines, device=action))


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


def _kind_name(units: Units, kind: str) -> str:
    try:
        return str(units.kind(kind).name)
    except UnitError:
        return kind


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
                name = measurement.name or units.kind(measurement.reported_kind).name
            with contextlib.suppress(UnitError):
                symbol = units.unit(measurement.reported_unit).symbol
        found.append((name, number(float(value)), symbol))
    return found


def plain(value: float) -> str:
    """A number as it goes into a form's field: every digit it has, and no .0 on a whole one."""
    value = float(value)
    return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)


def clock(stamp: str) -> str:
    """A time as a page shows it until its script puts it in the browser's own time: the time of day, in UTC."""
    try:
        return datetime.fromisoformat(stamp).strftime("%H:%M:%S UTC")
    except ValueError:
        return stamp
