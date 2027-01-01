"""The System page: how the daemon is doing, and what Mycodo is installed on."""

import platform
import shutil
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.services import LoginInfo, ServiceError
from mycodo.services.settings import LOOK_FOR_UPDATES, SettingsService
from mycodo.services.statistics import Statistics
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

    async def shown(
        request: Request, login: LoginInfo, typed: tuple[str, str] | None = None, wrong: str = ""
    ) -> Response:
        which, name = typed or naming.chosen()
        free = shutil.disk_usage(data_dir if data_dir.exists() else Path("/")).free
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
            free_gb=free / 2**30,
            data_dir=data_dir,
            about=updating.about(),
            looked=updating.looked(),
            before=updating.before(),
            going_on=(updating.progress() or {}).get("state") == "running",
            daily=await run_in_threadpool(settings.get, LOOK_FOR_UPDATES),
            may_update=login.user.may(MAY_UPDATE),
            statistics=await run_in_threadpool(statistics.about),
        )

    @app.get("/system", response_class=HTMLResponse)
    async def system(request: Request) -> Response:
        return await shown(request, await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS))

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
