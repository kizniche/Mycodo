"""Anonymous statistics: turning them on and off on the System page, a page with what's sent, and sending them once a
day."""

import asyncio
import logging

from anyio import to_thread
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.services.statistics import Statistics
from mycodo.web.devices import Site
from mycodo.web.updates import CHECK_EVERY, FIRST_CHECK, MAY_UPDATE

logger = logging.getLogger("mycodo.web")

# Who may turn them on and off: an Admin, as it comes
MAY_SET = MAY_UPDATE
# Seconds that sending them may take, all in all
AT_MOST = 60.0


def add_pages(app: FastAPI, site: Site, statistics: Statistics) -> None:
    @app.get("/system/statistics", response_class=HTMLResponse)
    async def collected(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        found = await run_in_threadpool(statistics.collected)
        return site.page(request, "statistics.html", login, active="system", statistics=found)

    @app.post("/system/statistics")
    async def turn(request: Request) -> Response:
        login = await run_in_threadpool(site.logged_in, request, MAY_SET)
        form = await request.form()
        site.checked(request, login, str(form.get("csrf") or ""))
        await run_in_threadpool(statistics.turn, form.get("send") == "true")
        return RedirectResponse("/system#statistics", 303)


async def send_daily(statistics: Statistics) -> None:
    """Send them once a day, for as long as the web server runs."""
    await asyncio.sleep(FIRST_CHECK)
    while True:
        try:
            # A server that answers a byte now and then would keep this for as long as it likes
            async with asyncio.timeout(AT_MOST):
                await to_thread.run_sync(statistics.send_if_due, abandon_on_cancel=True)
        except TimeoutError:
            logger.info("The anonymous statistics weren't sent: the server took too long")
        except Exception:
            logger.exception("The anonymous statistics couldn't be put together")
        await asyncio.sleep(CHECK_EVERY)
