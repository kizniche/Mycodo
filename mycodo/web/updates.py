"""The pages that update Mycodo: what's new, what happens meanwhile, how it goes, and going back.

The web server changes nothing itself. It asks a service of root's (see mycodo.admin.update), which writes down how it
goes. That's read here on each request, so the page goes on where it was after the web server has started again.
"""

import asyncio
import logging
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mycodo.admin import switch, update
from mycodo.admin.system import UPDATE_SOCKET, UPDATE_STATE, AdminError, System
from mycodo.db import DeviceKind, Permission, changed_since
from mycodo.services import DeviceInfo
from mycodo.services.linked import MODULE_ID as LINKED
from mycodo.services.linked import Link, links
from mycodo.services.settings import LOOK_FOR_UPDATES, SettingsService
from mycodo.web.devices import Site

logger = logging.getLogger("mycodo.web")

# How often it's looked for a newer version, and how often it's seen whether it's time to
LOOK_EVERY = timedelta(days=1)
CHECK_EVERY = 1800.0
# Seconds after the start: the daemon and the pages come first
FIRST_CHECK = 60.0
# Seconds GitHub's answers may take altogether
LOOK_TIMEOUT = 150.0
# Installing is running code: only who may add code may do it. As it comes that's Admin.
MAY_UPDATE = Permission.EDIT_CODE


@dataclass
class Updating:
    """Where the service that updates Mycodo is, and what it wrote. Other places in the tests."""

    system: System = field(default_factory=System)
    # The release this web server runs from. Its own, not "current": that's already another one for a moment.
    release: Path = field(default_factory=lambda: Path(sys.prefix).parent)

    @property
    def _folder(self) -> Path:
        return self.system.path(UPDATE_STATE)

    @property
    def installed(self) -> bool:
        """Whether this Mycodo is one that mycodo-admin installed, and not a checkout that somebody runs."""
        return bool(self.about())

    def about(self) -> dict[str, Any]:
        return update.about_release(self.release)

    def looked(self) -> dict[str, Any] | None:
        return update.looked(self._folder, self.about().get("commit"))

    def progress(self) -> dict[str, Any] | None:
        return update.progress(self._folder, self.system.boot(), self.release.name)

    def before(self) -> tuple[switch.Before, dict[str, Any]] | None:
        """The version that can be gone back to, and what's known of it."""
        found = switch.before(self.system)
        if found is None:
            return None
        return found, update.about_release(switch.release_of(self.system, found.release))

    async def ask(self, request: dict[str, Any], timeout: float = LOOK_TIMEOUT) -> dict[str, Any]:
        return await update.ask(request, self.system.path(UPDATE_SOCKET), timeout)


@dataclass(frozen=True)
class Meanwhile:
    """An Output's channel that is on, or will be, while Mycodo is stopped."""

    name: str
    now: str
    # What it's at while Mycodo is stopped, and once it runs again: "on", "off" or a duty cycle's text
    stopped: str
    after: str
    # Whether that's what it's at now
    same: bool
    # On for a time that ends by itself, and left as it is by the stop and the start: it goes off at that time, or
    # once Mycodo runs again
    ends: bool = False


def _switched(outputs: Sequence[DeviceInfo]) -> dict[str, list[Link]]:
    """What each channel of an Output that switches others switches."""
    return {
        channel.id: links(device.options)
        for device in outputs
        if device.module == LINKED and device.enabled
        for channel in device.channels
    }


def _ending(outputs: Sequence[DeviceInfo], live: dict[str, dict[str, Any]]) -> set[str]:
    """The channels that go off when a time ends, their own or that of an Output that switches them."""
    switched = _switched(outputs)
    waiting = [(channel_id, False) for channel_id, said in live.items() if _until(said) is not None]
    seen = set()
    while waiting:
        one, inverted = waiting.pop()
        if (one, inverted) in seen:
            continue
        seen.add((one, inverted))
        waiting += [(link.channel_id, link.invert != inverted) for link in switched.get(one, ())]
    return {one for one, inverted in seen if not inverted}


def _until(said: dict[str, Any]) -> Any:
    return said.get("until") or ((said.get("wanted") or {}).get("override") or {}).get("until")


def _kept(outputs: Sequence[DeviceInfo], live: dict[str, dict[str, Any]]) -> tuple[set[str], set[str]]:
    """The channels that a hold or an override keeps off, which lasts over a restart. Also by way of an Output that
    switches them, as the daemon has it when they start and stop. And those that an override switches on once Mycodo
    runs: inverted ones of an Output that's overridden to off."""
    found, overridden = set(), set()
    for channel_id, said in live.items():
        override = (said.get("wanted") or {}).get("override") or {}
        if said.get("hold") == "off":
            found.add(channel_id)
        elif override.get("state") == "off":
            found.add(channel_id)
            overridden.add(channel_id)
    switched = _switched(outputs)
    waiting = [(link.channel_id, link.invert, one in overridden) for one in found for link in switched.get(one, ())]
    seen, goes_on = set(), set()
    while waiting:
        one, inverted, by_override = waiting.pop()
        if (one, inverted, by_override) in seen:
            continue
        seen.add((one, inverted, by_override))
        if not inverted:
            found.add(one)
        elif by_override:
            goes_on.add(one)
        waiting += [(link.channel_id, link.invert != inverted, by_override) for link in switched.get(one, ())]
    return found, goes_on - found


def meanwhile(outputs: Sequence[DeviceInfo], live: dict[str, dict[str, Any]]) -> list[Meanwhile]:
    """What each channel does while Mycodo is stopped, for those that are on now or go on for it."""

    def text(state: Any) -> str:
        if isinstance(state, bool) or not isinstance(state, int | float):
            return str(state)
        return f"{round(state, 1):g} %" if state else "off"

    found, (kept_off, goes_on), ending = [], _kept(outputs, live), _ending(outputs, live)
    for device in outputs:
        if device.module == LINKED or not device.enabled:
            # One that's linked switches others, and each of those does what it's set to itself
            continue
        for channel in device.channels:
            said = live.get(channel.id)
            settings = channel.settings or {}
            now = str(said.get("state", "unknown")) if said else "unknown"
            if now == "on" and said and channel.type == "pwm" and said.get("amount") is not None:
                now = text(said["amount"])
            stopped = settings.get("shutdown", "off")
            stopped = now if stopped == "keep" else "off" if channel.id in kept_off else text(stopped)
            after = settings.get("default", "off")
            left = settings.get("shutdown") == after == "keep"
            after = stopped if after == "keep" else text(after)
            after = "off" if channel.id in kept_off else "on" if channel.id in goes_on else after
            if {now, stopped, after} == {"off"}:
                continue
            name = device.name if len(device.channels) == 1 else f"{device.name}, {channel.name or channel.number}"
            timed = channel.id in ending and channel.id not in kept_off and now not in ("off", "unknown")
            found.append(Meanwhile(name, now, stopped, after, now == stopped == after, left and timed))
    return found


def add_pages(app: FastAPI, site: Site, updating: Updating, settings: SettingsService, database: Path) -> None:
    """
    :param database: the settings database, to see whether going back would undo changes to it
    """

    async def outputs() -> list[Meanwhile]:
        listed = await run_in_threadpool(lambda: site.devices.all(DeviceKind.OUTPUT))
        return meanwhile(listed, await site.daemon.channels())

    async def form_of(request: Request) -> tuple[Any, Any]:
        login = await run_in_threadpool(site.logged_in, request, MAY_UPDATE)
        form = await request.form()
        site.checked(request, login, str(form.get("csrf") or ""))
        return login, form

    def being_done() -> bool:
        how = updating.progress()
        return how is not None and how["state"] == "running"

    async def ask(request: dict[str, Any]) -> dict[str, Any]:
        try:
            return await updating.ask(request)
        except AdminError as error:
            raise site.refused(str(error), 503) from None

    @app.post("/system/look")
    async def look(request: Request) -> Response:
        """Ask GitHub now. What it answers, or why it can't, is on the System page."""
        await form_of(request)
        await ask({"ask": "look"})
        return RedirectResponse("/system#updates", 303)

    @app.post("/system/look/daily")
    async def daily(request: Request) -> Response:
        _, form = await form_of(request)
        await run_in_threadpool(settings.set, LOOK_FOR_UPDATES, form.get("daily") == "true")
        return RedirectResponse("/system#updates", 303)

    async def update_page(request: Request, login: Any, status: int = 200, problem: str = "") -> Response:
        found = updating.looked()
        if found is None or found.get("state") != "update":
            return RedirectResponse("/system#updates", 303)
        return site.page(
            request,
            "update.html",
            login,
            status=status,
            active="system",
            found=found,
            about=updating.about(),
            shown=update.TITLES_SHOWN,
            outputs=await outputs(),
            problem=problem,
        )

    @app.get("/system/update", response_class=HTMLResponse)
    async def before_updating(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, MAY_UPDATE)
        if being_done():
            return RedirectResponse("/system/updating", 303)
        return await update_page(request, login)

    @app.post("/system/update", response_class=HTMLResponse)
    async def begin(request: Request) -> Response:
        login, form = await form_of(request)
        found = updating.looked() or {}
        if form.get("read") != "true":
            return await update_page(request, login, 400, "Tick the box once you've read what happens")
        if not found.get("commit") or form.get("commit") != found["commit"]:
            return await update_page(
                request, login, 409, "There's a newer version since. This is what's new in that one"
            )
        logger.info("%s updates Mycodo to commit %s", login.user.name, found["commit"])
        await ask({"ask": "update", "commit": found["commit"]})
        return RedirectResponse("/system/updating", 303)

    def settings_go_back(found: switch.Before) -> bool | None:
        """Whether going back undoes changes to the settings. None when that can't be told."""
        if found.copy is None:
            return False
        try:
            return changed_since(database, database.with_name(Path(found.copy).name))
        except (OSError, sqlite3.Error):
            return None

    async def back_page(request: Request, login: Any, status: int = 200, problem: str = "") -> Response:
        found = updating.before()
        if found is None:
            return RedirectResponse("/system#updates", 303)
        return site.page(
            request,
            "update_back.html",
            login,
            status=status,
            active="system",
            before=found[0],
            about=found[1],
            changed=await run_in_threadpool(settings_go_back, found[0]),
            outputs=await outputs(),
            problem=problem,
        )

    @app.get("/system/back", response_class=HTMLResponse)
    async def before_going_back(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, MAY_UPDATE)
        if being_done():
            return RedirectResponse("/system/updating", 303)
        return await back_page(request, login)

    @app.post("/system/back", response_class=HTMLResponse)
    async def go_back(request: Request) -> Response:
        login, form = await form_of(request)
        found = updating.before()
        if form.get("read") != "true" or found is None or form.get("release") != found[0].release:
            return await back_page(request, login, 400, "Tick the box once you've read what happens")
        logger.info("%s has Mycodo go back to release %s", login.user.name, found[0].release)
        await ask({"ask": "back"})
        return RedirectResponse("/system/updating", 303)

    async def how_it_goes(request: Request, template: str) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        how = updating.progress()
        if how is None:
            return RedirectResponse("/system", 303)
        # Of those that ran before: the ones the daemon hasn't got running yet, and the ones that don't run, with why
        starting: list[DeviceInfo] = []
        not_running: list[tuple[DeviceInfo, str]] = []
        states = await site.daemon.devices() if how["state"] != "running" else {}
        # Without it nothing is starting, and nothing will by itself
        daemon_down = how["state"] != "running" and not states and await site.daemon.status() is None
        if how["state"] != "running" and how.get("ran") and not daemon_down:
            listed = await run_in_threadpool(lambda: {one.id: one for one in site.devices.all()})
            for one in how["ran"]:
                if one not in listed or not listed[one].enabled:
                    continue
                # One the daemon doesn't name is one it hasn't come to yet: those it can't load are in error
                now = states.get(one, {"state": "starting"})
                if now.get("state") == "starting":
                    starting.append(listed[one])
                elif now.get("state") != "running":
                    not_running.append((listed[one], str(now.get("message") or "")))
        steps = update.STEPS if how.get("kind") == "update" else update.STEPS[2:]
        step = how.get("step")
        return site.page(
            request,
            template,
            login,
            active="system",
            how=how,
            steps=steps,
            at=steps.index(step) if step in steps else 0,
            daemon_down=daemon_down,
            starting=starting,
            not_running=not_running,
        )

    @app.get("/system/updating", response_class=HTMLResponse)
    async def being_updated(request: Request) -> Response:
        return await how_it_goes(request, "updating.html")

    @app.get("/system/updating/state", response_class=HTMLResponse)
    async def state(request: Request) -> Response:
        """The part of that page that changes, which its script asks for."""
        return await how_it_goes(request, "partials/updating.html")


async def look_daily(updating: Updating, settings: SettingsService) -> None:
    """Have it looked for a newer version once a day, for as long as the web server runs. Nothing is ever installed
    by itself."""
    await asyncio.sleep(FIRST_CHECK)
    while True:
        try:
            if await run_in_threadpool(_is_time, updating, settings):
                await updating.ask({"ask": "look"})
        except AdminError as error:
            logger.info("It couldn't be looked for a newer version: %s", error)
        except Exception:
            logger.exception("It couldn't be looked for a newer version")
        await asyncio.sleep(CHECK_EVERY)


def _is_time(updating: Updating, settings: SettingsService) -> bool:
    if not updating.installed or not settings.get(LOOK_FOR_UPDATES):
        return False
    found = updating.looked() or {}
    last = found.get("tried") or found.get("at")
    try:
        since = datetime.now(UTC) - datetime.fromisoformat(str(last))
    except (TypeError, ValueError):
        return True
    # One from the future: the clock was wrong then
    return since >= LOOK_EVERY or since < timedelta(0)
