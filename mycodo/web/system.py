"""The System page: how the daemon is doing, the computer with its pins and buses, and what Mycodo is installed on."""

import asyncio
import platform
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.services import LoginInfo, ServiceError
from mycodo.services.settings import LOOK_FOR_UPDATES, SettingsService
from mycodo.services.statistics import Statistics
from mycodo.web import hardware
from mycodo.web.devices import Site
from mycodo.web.naming import Naming, computer
from mycodo.web.updates import MAY_UPDATE, Updating


def add_pages(
    app: FastAPI,
    site: Site,
    data_dir: Path,
    updating: Updating,
    settings: SettingsService,
    statistics: Statistics,
    naming: Naming,
) -> None:
    """
    :param data_dir: where Mycodo keeps its data, for the space that's left there
    """

    found = hardware.Search()

    async def of_pins() -> dict[str, Any]:
        listed = await run_in_threadpool(site.devices.all)
        pins = await hardware.header(site, listed)
        return {"pins": pins, "daemon_up": pins is not None or await site.daemon.status() is not None}

    async def of_i2c(login: LoginInfo) -> dict[str, Any]:
        listed, states = await run_in_threadpool(site.devices.all), await site.daemon.devices()
        return {
            "i2c": await run_in_threadpool(found.view, site, listed, states),
            "may_search": login.user.may(Permission.EDIT_CONTROLLERS),
            "may_add": login.user.may(Permission.EDIT_SETTINGS),
        }

    async def shown(
        request: Request, login: LoginInfo, typed: tuple[str, str] | None = None, wrong: str = ""
    ) -> Response:
        which, name = typed or naming.chosen()
        pins, i2c, of_it = await asyncio.gather(
            of_pins(), of_i2c(login), run_in_threadpool(hardware.computer, data_dir)
        )
        return site.page(
            request,
            "system.html",
            login,
            status=400 if wrong else 200,
            active="system",
            may_edit=login.user.may(Permission.EDIT_SETTINGS),
            which=which,
            name=name,
            computer=computer(),
            title_problem=wrong,
            daemon=await site.daemon.status(),
            python=sys.version.split()[0],
            system=f"{platform.system()} {platform.release()} ({platform.machine()})",
            data_dir=data_dir,
            about=updating.about(),
            looked=updating.looked(),
            before=updating.before(),
            going_on=(updating.progress() or {}).get("state") == "running",
            daily=await run_in_threadpool(settings.get, LOOK_FOR_UPDATES),
            may_update=login.user.may(MAY_UPDATE),
            statistics=await run_in_threadpool(statistics.about),
            of=of_it,
            **pins,
            **i2c,
        )

    @app.get("/system", response_class=HTMLResponse)
    async def system(request: Request) -> Response:
        return await shown(request, await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS))

    @app.get("/system/pins", response_class=HTMLResponse)
    async def pins(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        return site.page(request, "partials/pins.html", login, **await of_pins())

    @app.get("/system/i2c", response_class=HTMLResponse)
    async def i2c(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        if not request.headers.get("HX-Request"):
            # Where a login leads back to after a search
            return RedirectResponse("/system#i2c", 303)
        return await the_i2c(request, login, "i2c_lines")

    async def the_i2c(request: Request, login: LoginInfo, part: str) -> Response:
        shown_of = await of_i2c(login)
        if shown_of["i2c"] is None:
            return HTMLResponse("")
        return site.page(request, f"partials/{part}.html", login, **shown_of)

    @app.post("/system/i2c", response_class=HTMLResponse)
    async def search(request: Request) -> Response:
        """Ask the I2C buses what's on them."""
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_CONTROLLERS)
        form = await request.form()
        site.checked(request, login, str(form.get("csrf") or ""))
        await found.search(site.daemon)
        if request.headers.get("HX-Request") and login.user.may(Permission.VIEW_SETTINGS):
            return await the_i2c(request, login, "i2c")
        return RedirectResponse("/system#i2c", 303)

    @app.get("/system/computer", response_class=HTMLResponse)
    async def of_computer(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        of_it = await run_in_threadpool(hardware.computer, data_dir)
        return site.page(request, "partials/computer.html", login, of=of_it)

    @app.post("/system/title", response_class=HTMLResponse)
    async def title(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        form = await request.form()
        site.checked(request, login, str(form.get("csrf") or ""))
        typed = str(form.get("which") or ""), str(form.get("name") or "")
        try:
            await run_in_threadpool(naming.choose, *typed)
        except ServiceError as error:
            if not login.user.may(Permission.VIEW_SETTINGS):
                raise site.refused(str(error), 400) from None
            return await shown(request, login, typed, str(error))
        return RedirectResponse("/system#title", 303)
