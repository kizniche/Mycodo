"""The System page: how the daemon is doing, and what Mycodo is installed on."""

import platform
import shutil
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.web.devices import Site


def add_pages(app: FastAPI, site: Site, data_dir: Path) -> None:
    """
    :param data_dir: where Mycodo keeps its data, for the space that's left there
    """

    @app.get("/system", response_class=HTMLResponse)
    async def system(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        free = shutil.disk_usage(data_dir if data_dir.exists() else Path("/")).free
        return site.page(
            request,
            "system.html",
            login,
            active="system",
            daemon=await site.daemon.status(),
            python=sys.version.split()[0],
            system=f"{platform.system()} {platform.release()} ({platform.machine()})",
            free_gb=free / 2**30,
            data_dir=data_dir,
        )
