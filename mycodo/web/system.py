"""The System page: how the daemon is doing, where Mycodo is, and what it's installed on."""

import platform
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.services import ServiceError, SettingsService
from mycodo.sun import Place, sun
from mycodo.web.devices import Site
from mycodo.zone import system_zone

# As a map gives a place: "51.4779, -0.0015", "51,4779 -0,0015", "51.4779° N, 0.0015° W"
_DEGREES = r"([+-]?\d{1,3}(?:[.,]\d+)?)\s*°?\s*"
_PLACE = re.compile(_DEGREES + r"([NS]?)(?:\s*[,;]\s*|\s+)" + _DEGREES + r"([EW]?)", re.IGNORECASE)
NOT_A_PLACE = "Type the latitude and then the longitude, in degrees: 51.4779, -0.0015"


def add_pages(app: FastAPI, site: Site, settings: SettingsService, data_dir: Path) -> None:
    """
    :param data_dir: where Mycodo keeps its data, for the space that's left there
    """

    async def system_page(request: Request, status: int = 200, **more: Any) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.VIEW_SETTINGS)
        place = await run_in_threadpool(settings.location)
        free = shutil.disk_usage(data_dir if data_dir.exists() else Path("/")).free
        may_edit = login.user.may(Permission.EDIT_SETTINGS)
        context = {
            "active": "system",
            "daemon": await site.daemon.status(),
            "python": sys.version.split()[0],
            "system": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "free_gb": free / 2**30,
            "data_dir": data_dir,
            "may_edit": may_edit,
            "is_placed": place is not None,
            # Where it is, and today's sunrise and sunset, are only for who may change it. Others can tell roughly
            # from the times a Function shows
            "typed": in_words(place) if place is not None and may_edit else "",
            "sun_today": sun_today(place) if place is not None and may_edit else None,
            "zone": str(system_zone()),
            "saved": "saved" in request.query_params,
            "problem": "",
        } | more
        return site.page(request, "system.html", login, status=status, **context)

    @app.get("/system", response_class=HTMLResponse)
    async def system(request: Request) -> Response:
        return await system_page(request)

    @app.post("/system/location", response_class=HTMLResponse)
    async def set_location(request: Request, location: str = Form(""), csrf: str = Form("")) -> Response:
        login = await run_in_threadpool(site.logged_in, request, Permission.EDIT_SETTINGS)
        site.checked(request, login, csrf)
        typed = location.strip()[:100]
        try:
            latitude, longitude = read_place(typed) if typed else (None, None)
            await run_in_threadpool(settings.set_location, latitude, longitude)
        except (ServiceError, ValueError) as error:
            return await system_page(request, 400, typed=typed, problem=str(error))
        await site.daemon.location_changed()
        return RedirectResponse("/system?saved=1#location", 303)


def read_place(text: str) -> tuple[float, float]:
    """The latitude and the longitude in what was typed. Raises ValueError with what to type."""
    found = _PLACE.fullmatch(text.strip().replace("\N{MINUS SIGN}", "-"))
    if found is None:
        raise ValueError(NOT_A_PLACE)
    degrees = []
    for number, side in ((found[1], found[2]), (found[3], found[4])):
        if side and number[0] in "+-":
            raise ValueError(NOT_A_PLACE)
        value = float(number.replace(",", "."))
        degrees.append(-value if side.upper() in ("S", "W") and side else value)
    return degrees[0], degrees[1]


def in_words(place: Place) -> str:
    return f"{place.latitude:.10g}, {place.longitude:.10g}"


def sun_today(place: Place) -> dict[str, Any]:
    """The sun's times today by the system's clock, to see whether the location is right."""
    zone = system_zone()
    found = sun(place, datetime.now(zone).date(), zone)
    return {
        "rise": found.rise.astimezone(zone).strftime("%H:%M") if found.rise else "",
        "set": found.set.astimezone(zone).strftime("%H:%M") if found.set else "",
        "up": found.up,
    }
