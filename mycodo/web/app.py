"""Mycodo's web interface.

Pages are rendered on the server from templates. What's on a page comes from two places: the
settings, through the service layer, and anything live (how the daemon and its devices are
doing, the newest values), from the daemon over its socket. The web server never touches
hardware.

A browser is known by a cookie that holds a random token (see mycodo.services.users). Every
form carries a second token that only the page it came from knows, so another site can't
submit one in the user's name.
"""

import asyncio
import contextlib
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

from argon2 import PasswordHasher
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from mycodo import __version__
from mycodo.config import Config
from mycodo.db import Database, DeviceKind, Permission, current_revision, upgrade
from mycodo.measurements import InfluxDBStore, MeasurementStore
from mycodo.registry import Registry
from mycodo.registry.blueprints import Blueprints
from mycodo.registry.kept import KeptRegistry
from mycodo.services import (
    DashboardInfo,
    DashboardService,
    DeviceService,
    LoginInfo,
    MethodService,
    Places,
    ServiceError,
    UserInfo,
    UserService,
)
from mycodo.services.making import BlueprintMaker
from mycodo.services.notifications import NotificationService
from mycodo.services.runs import RunLog
from mycodo.services.settings import SettingsService
from mycodo.services.setups import SetupService
from mycodo.services.statistics import Statistics
from mycodo.services.users import DENSITIES, MENU_PLACES, NAME_MAX, OVERVIEW, THEMES
from mycodo.text import is_sound, sound
from mycodo.units.database import load_units
from mycodo.web import account as account_pages
from mycodo.web import blueprint_files as blueprint_file_pages
from mycodo.web import blueprints as blueprint_pages
from mycodo.web import dashboards as dashboard_pages
from mycodo.web import devices as device_pages
from mycodo.web import methods as method_pages
from mycodo.web import notifications as notification_pages
from mycodo.web import runs as run_pages
from mycodo.web import statistics as statistics_pages
from mycodo.web import system as system_pages
from mycodo.web import updates as update_pages
from mycodo.web.api import create_api
from mycodo.web.daemon import DaemonChecks, DaemonClient
from mycodo.web.files import OwnFiles
from mycodo.web.naming import Naming
from mycodo.web.updates import Updating, look_daily

logger = logging.getLogger("mycodo.web")
HERE = Path(__file__).parent
# The browser's login: a random token, of which the server keeps only the hash
LOGIN_COOKIE = "mycodo_login"
# For the two forms a browser sees before it's logged in
FORM_COOKIE = "mycodo_form"
COOKIE_DAYS = 30
# Kept by a browser a user has logged in from, also after logging out, so wrong passwords from
# elsewhere can't keep the user out of it (see UserService.log_in). Only sent with a login.
BROWSER_COOKIE = "mycodo_browser"
BROWSER_COOKIE_DAYS = 400

# What a browser may load and do on Mycodo's pages: its own files only, and no page of another
# site may show Mycodo's inside it
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'self'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
}

# The side menu. Each page says which permission it needs; None means every user who's logged in.
MENU: list[dict[str, Any]] = [
    {
        "id": "dashboards",
        "label": "Dashboards",
        "href": "/dashboards",
        "icon": "tiles",
        "needs": Permission.VIEW_STATS,
    },
    {"id": "devices", "label": "Overview", "href": "/devices", "icon": "groups", "needs": Permission.VIEW_SETTINGS},
    {"id": "inputs", "label": "Inputs", "href": "/inputs", "icon": "chip", "needs": Permission.VIEW_SETTINGS},
    {"id": "outputs", "label": "Outputs", "href": "/outputs", "icon": "switch", "needs": Permission.VIEW_SETTINGS},
    {"id": "functions", "label": "Functions", "href": "/functions", "icon": "flow", "needs": Permission.VIEW_SETTINGS},
    {"id": "methods", "label": "Methods", "href": "/methods", "icon": "curve", "needs": Permission.VIEW_SETTINGS},
    {
        "id": "blueprints",
        "label": "Blueprints",
        "href": "/blueprints",
        "icon": "plan",
        "needs": Permission.VIEW_SETTINGS,
    },
    {
        "id": "notifications",
        "label": "Notifications",
        "href": "/notifications",
        "icon": "bell",
        "needs": Permission.EDIT_SETTINGS,
    },
    {"id": "system", "label": "System", "href": "/system", "icon": "gauge", "needs": Permission.VIEW_SETTINGS},
]


class NotLoggedIn(Exception):
    """The page needs a login, and the browser has none."""


class Refused(Exception):
    """The request can't be done, with what to show and the HTTP status."""

    def __init__(self, message: str, status: int = 403) -> None:
        super().__init__(message)
        self.status = status


def _shown(value: Any) -> Any:
    """A value as a page shows it: a text with half a character in it (see ``mycodo.text``) has a question
    mark for each."""
    if isinstance(value, str) and not is_sound(value):
        return Markup(sound(value)) if isinstance(value, Markup) else sound(value)
    return value


def create_app(
    config: Config,
    *,
    database: Database | None = None,
    daemon: DaemonClient | None = None,
    hasher: PasswordHasher | None = None,
    registry: Registry | None = None,
    store: MeasurementStore | None = None,
    updating: Updating | None = None,
    blueprints: Blueprints | None = None,
) -> FastAPI:
    """The web interface of an installation.

    :param database: the settings database, when it's open already (the tests')
    :param daemon: the line to the daemon, when not the installation's own socket
    :param hasher: how passwords are hashed. The tests give a quick one.
    :param registry: the modules, when not the ones that come with Mycodo and the installation's own
    :param store: where past values are read from, when not the installation's InfluxDB
    :param updating: where the service that updates Mycodo is, when not this computer's (the tests')
    :param blueprints: the Blueprints, when not the ones that come with Mycodo
    """
    if database is None:
        database = Database(config.database)
        if current_revision(database) is None:
            # Whichever of the daemon and the web server starts first on a new installation
            upgrade(database)
    users = UserService(database, hasher=hasher)
    own_settings, updating = SettingsService(database), updating or Updating()
    naming = Naming(own_settings)
    statistics = Statistics(own_settings, lambda: len(devices.all(DeviceKind.OUTPUT)), lambda: updating.installed)
    # Where past values are read from. Made when first asked for, inside the server's own loop, and
    # not at all where InfluxDB isn't set up.
    stores: dict[str, MeasurementStore] = {"store": store} if store is not None else {}

    def past_values() -> MeasurementStore | None:
        if "store" not in stores and config.influxdb_token:
            stores["store"] = InfluxDBStore(
                config.influxdb_url, config.influxdb_token, config.influxdb_org, config.influxdb_bucket
            )
        return stores.get("store")

    if registry is None:
        with database.read() as session:
            units = load_units(session)
        # The pages read what each module declares. Of a user's modules that's what the daemon has read of them:
        # none of their files is run here
        registry = KeptRegistry(Registry.with_builtin(units), config.kept_modules)
        for where, problems in registry.problems.items():
            logger.warning("A module can't be used: %s: %s", where, "; ".join(str(one) for one in problems))
    daemon = daemon or DaemonClient(config.daemon_socket)
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.add_extension("jinja2.ext.i18n")
    # English only for now: the texts are marked, so translations can be added without touching the pages
    templates.env.install_null_translations(newstyle=True)  # type: ignore[attr-defined]
    # What's shown can always be sent: a name or a module's words with half a character don't fail the page
    templates.env.finalize = _shown
    templates.env.filters["clock"] = device_pages.clock
    templates.env.filters["plain"] = device_pages.plain

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        once_a_day = [
            asyncio.create_task(look_daily(updating, own_settings)),
            asyncio.create_task(statistics_pages.send_daily(statistics)),
        ]
        yield
        for task in once_a_day:
            task.cancel()
        await asyncio.gather(*once_a_day, return_exceptions=True)
        # The web server stops: so do its lines to the daemon and to InfluxDB
        for line in (daemon, stores.get("store")):
            close = getattr(line, "close", None)
            if close is not None:
                await close()

    # The API's own documentation comes with the API
    app = FastAPI(
        title="Mycodo", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.users, app.state.daemon, app.state.database = users, daemon, database
    own_files = OwnFiles(HERE / "static", "/static")
    app.mount("/static", own_files, name="static")

    @app.middleware("http")
    async def headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        # A page shows settings and values: not kept by the browser or anything in between. The files
        # the pages load say for themselves how long they're kept
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(NotLoggedIn)
    async def to_login(request: Request, error: NotLoggedIn) -> Response:
        if request.headers.get("HX-Request"):
            # A part of a page was asked for: the whole page goes to the login
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        wanted = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        if request.method not in ("GET", "HEAD") or wanted == "/":
            # What a form was sent to isn't a page to come back to
            return RedirectResponse("/login", 303)
        return RedirectResponse(f"/login?next={quote(wanted, safe='')}", 303)

    @app.exception_handler(Refused)
    async def refused(request: Request, error: Refused) -> Response:
        login = await run_in_threadpool(_login, request)
        # A part of a page that asked gets a line to show, not a page inside the page
        template = "partials/refused.html" if request.headers.get("HX-Request") else "refused.html"
        return _page(request, template, login, status=error.status, message=str(error))

    @app.exception_handler(HTTPException)
    async def no_such_page(request: Request, error: HTTPException) -> Response:
        """An address that isn't a page, or isn't asked the way it answers: said as a page, not as JSON."""
        if error.status_code == 404:
            message = "There's no page at this address"
        elif error.status_code == 405:
            message = "This address isn't a page to open"
        else:
            message = str(error.detail)
        login = await run_in_threadpool(_login, request)
        response = _page(request, "refused.html", login, status=error.status_code, message=message)
        response.headers.update(error.headers or {})
        return response

    def _login(request: Request) -> LoginInfo | None:
        login = users.login(request.cookies.get(LOGIN_COOKIE))
        if login is not None and not request.headers.get("HX-Request"):
            # For the menu of a whole page. Read here, in a thread: a page can be made on the event loop.
            request.state.dashboards = _dashboards_of(login)
        return login

    def _dashboards_of(login: LoginInfo) -> list[DashboardInfo]:
        return dashboards.all() if login.user.may(Permission.VIEW_STATS) else []

    def _logged_in(request: Request, permission: Permission | None = None) -> LoginInfo:
        login = _login(request)
        if login is None:
            raise NotLoggedIn
        if permission is not None and not login.user.may(permission):
            raise Refused("Your role doesn't allow this page")
        return login

    def _checked(request: Request, login: LoginInfo, sent: str) -> None:
        """A form has to carry its login's own token: one sent from another site doesn't."""
        sent = sent or request.headers.get("X-CSRF-Token", "")
        # As bytes: compared as text, a letter outside ASCII is an error and not a difference
        if not sent or not secrets.compare_digest(sent.encode(), login.csrf_token.encode()):
            raise Refused("The form was sent from a page that is out of date. Go back, reload the page and try again")

    def _checked_before_login(request: Request, sent: str) -> None:
        expected = request.cookies.get(FORM_COOKIE, "")
        if not sent or not expected or not secrets.compare_digest(sent.encode(), expected.encode()):
            raise Refused("The form was sent from a page that is out of date. Reload the page and try again")

    def _page(request: Request, template: str, login: LoginInfo | None, status: int = 200, **context: Any) -> Response:
        user = login.user if login else None
        context |= {
            "user": user,
            "csrf": login.csrf_token if login else "",
            "theme": user.theme if user else None,
            "density": (user.density if user else None) or DENSITIES[0],
            "menu_place": (user.menu_place if user else None) or MENU_PLACES[0],
            "version": __version__,
            "title_front": naming.front(),
            "own_file": own_files.address,
            "menu": [item for item in MENU if user and (item["needs"] is None or user.may(item["needs"]))],
            "menu_dashboards": getattr(request.state, "dashboards", []) if user else [],
            "themes": THEMES,
            "densities": DENSITIES,
        }
        response = templates.TemplateResponse(request, template, context, status_code=status)
        if login is not None and login.renewed and request.cookies.get(LOGIN_COOKIE):
            # The login lasts longer now, and the browser's cookie has to last as long
            _login_cookie(request, response, request.cookies[LOGIN_COOKIE])
        return response

    def _form_page(request: Request, template: str, status: int = 200, **context: Any) -> Response:
        """A page with a form for a browser that isn't logged in, and the token its form has to carry."""
        token = request.cookies.get(FORM_COOKIE) or secrets.token_urlsafe(24)
        response = _page(request, template, None, status=status, form_token=token, **context)
        response.set_cookie(
            FORM_COOKIE, token, httponly=True, samesite="strict", secure=request.url.scheme == "https", path="/"
        )
        return response

    def _login_cookie(request: Request, response: Response, token: str) -> None:
        response.set_cookie(
            LOGIN_COOKIE,
            token,
            max_age=COOKIE_DAYS * 86400,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            path="/",
        )

    def _start_login(request: Request, response: Response, token: str, login: LoginInfo) -> None:
        _login_cookie(request, response, token)
        response.delete_cookie(FORM_COOKIE, path="/")
        if login.browser_token:
            _browser_cookie(request, response, login.browser_token)

    def _browser_cookie(request: Request, response: Response, token: str) -> None:
        response.set_cookie(
            BROWSER_COOKIE,
            token,
            max_age=BROWSER_COOKIE_DAYS * 86400,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            # Only the login reads it
            path="/login",
        )

    def _address(request: Request) -> str | None:
        return request.client.host if request.client else None

    @app.get("/ready")
    def ready() -> dict[str, bool]:
        """Asked by mycodo-admin, on the socket and through nginx: whether it's Mycodo that answers."""
        return {"mycodo": True}

    def _landing(user: UserInfo) -> str:
        """What opens after a login: what the user chose, or else the first dashboard, and the overview while there's
        no dashboard. Of these what the user's role may open."""
        listed = [one.id for one in dashboards.all()] if user.may(Permission.VIEW_STATS) else []
        overview = user.may(Permission.VIEW_SETTINGS)
        if listed and not (overview and user.landing_page == OVERVIEW):
            return f"/dashboards/{user.landing_page if user.landing_page in listed else listed[0]}"
        return f"/{device_pages.OVERVIEW}" if overview else "/"

    # Getting in

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> Response:
        if not users.has_users():
            return RedirectResponse("/setup", 303)
        login = _logged_in(request)
        landing = _landing(login.user)
        if landing != "/":
            return RedirectResponse(landing, 303)
        # Nothing yet that the role may open: told so, in place of a refusal
        return _page(request, "home.html", login)

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request) -> Response:
        if users.has_users():
            return RedirectResponse("/login", 303)
        return _form_page(request, "setup.html", values={})

    @app.post("/setup", response_class=HTMLResponse)
    def setup(
        request: Request,
        name: str = Form(""),
        email: str = Form(""),
        password: str = Form(""),
        password_again: str = Form(""),
        csrf: str = Form(""),
    ) -> Response:
        _checked_before_login(request, csrf)
        if users.has_users():
            return RedirectResponse("/login", 303)
        values = {"name": name, "email": email}
        if password != password_again:
            return _form_page(request, "setup.html", 400, values=values, error="The two passwords aren't the same")
        try:
            users.create_first_admin(name, password, email or None)
        except ServiceError as error:
            return _form_page(request, "setup.html", 400, values=values, error=str(error))
        try:
            token, made = users.log_in(name, password, request.headers.get("User-Agent"), _address(request))
            # A new installation: this browser is the first the Admin is known in
        except ServiceError:
            # The Admin is made. Logging in right away was refused (wrong tries from this address
            # before there was a user): the login page says why.
            return RedirectResponse("/login", 303)
        response = RedirectResponse("/", 303)
        _start_login(request, response, token, made)
        return response

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "") -> Response:
        if not users.has_users():
            return RedirectResponse("/setup", 303)
        login = _login(request)
        if login is not None:
            return RedirectResponse(_safe(next), 303)
        return _form_page(request, "login.html", next=_safe(next, ""), name="")

    @app.post("/login", response_class=HTMLResponse)
    def log_in(
        request: Request,
        name: str = Form(""),
        password: str = Form(""),
        next: str = Form(""),
        csrf: str = Form(""),
    ) -> Response:
        _checked_before_login(request, csrf)
        try:
            token, login = users.log_in(
                name,
                password,
                request.headers.get("User-Agent"),
                _address(request),
                browser=request.cookies.get(BROWSER_COOKIE),
            )
        except ServiceError as error:
            # In the web server's log, where guessing shows. A name that isn't a user's isn't written
            # there: it may be a password typed into the wrong field.
            who = repr(name.strip().lower()[:NAME_MAX]) if getattr(error, "known_name", False) else "someone"
            logger.warning("A login as %s from %s was refused: %s", who, _address(request), error)
            # Wrong, or too many tries: said on the form, with the name kept and the password not
            kept = _safe(next, "")
            return _form_page(request, "login.html", 401, next=kept, name=name[:NAME_MAX], error=str(error))
        response = RedirectResponse(_safe(next), 303)
        _start_login(request, response, token, login)
        return response

    @app.post("/logout")
    def log_out(request: Request, csrf: str = Form("")) -> Response:
        login = _logged_in(request)
        _checked(request, login, csrf)
        users.log_out(request.cookies.get(LOGIN_COOKIE))
        response = RedirectResponse("/login", 303)
        response.delete_cookie(LOGIN_COOKIE, path="/")
        return response

    @app.post("/preferences")
    def preferences(
        request: Request,
        theme: str | None = Form(None),
        density: str | None = Form(None),
        menu_place: str | None = Form(None),
        landing_page: str | None = Form(None),
        back: str = Form(""),
        csrf: str = Form(""),
    ) -> Response:
        """A user's own look: light or dark (or as the device has it), how dense the pages are, and where the
        menu is. And what opens after a login."""
        login = _logged_in(request)
        _checked(request, login, csrf)
        changes: dict[str, Any] = {}
        if theme is not None:
            # "auto" is the theme the user's device has: an empty field would read as not sent
            changes["theme"] = None if theme == "auto" else theme
        if density is not None:
            changes["density"] = density
        if menu_place is not None:
            changes["menu_place"] = menu_place
        if landing_page is not None:
            changes["landing_page"] = None if landing_page == "first" else landing_page
        try:
            users.update(login.user.id, **changes)
        except ServiceError as error:
            raise Refused(str(error), 400) from None
        return RedirectResponse(_safe(back), 303)

    # Pages

    @app.get("/live/daemon", response_class=HTMLResponse)
    async def live_daemon(request: Request) -> Response:
        """The daemon's state for the top bar, asked for again every few seconds by every page."""
        login = await run_in_threadpool(_logged_in, request)
        return _page(request, "partials/daemon.html", login, daemon=await daemon.status())

    devices = DeviceService(database, registry, checks=DaemonChecks(daemon))
    dashboards = DashboardService(database, registry)
    methods = MethodService(database, registry)
    site = device_pages.Site(
        page=_page,
        logged_in=_logged_in,
        checked=_checked,
        refused=Refused,
        daemon=daemon,
        devices=devices,
        methods=methods,
        places=Places(database, registry, methods),
        registry=registry,
        notifications=NotificationService(database),
    )
    app.state.told = site.told
    dashboard_pages.add_pages(app, site, dashboards, past_values)
    device_pages.add_pages(app, site)
    method_pages.add_pages(app, site)
    runs = RunLog(database)
    run_pages.add_pages(app, site, runs, past_values)
    setups = SetupService(
        database, registry, blueprints or Blueprints.with_builtin(config.blueprints), devices, dashboards, methods
    )
    maker = BlueprintMaker(registry, devices, dashboards, methods)
    blueprint_file_pages.add_pages(app, site, setups, maker)
    blueprint_pages.add_pages(app, site, setups)
    notification_pages.add_pages(app, site, site.notifications)
    system_pages.add_pages(app, site, config.data_dir, updating, own_settings, statistics, naming)
    statistics_pages.add_pages(app, site, statistics)
    update_pages.add_pages(app, site, updating, own_settings, config.database)
    # The API is an application of its own: its description lists its addresses and none of the pages'
    api = create_api(
        users,
        devices,
        methods,
        dashboards,
        registry,
        daemon,
        past_values,
        __version__,
        site.notifications,
        setups,
        site.told.tell,
        runs,
    )
    account_pages.add_pages(
        app, site, users, dashboards, lambda request: request.cookies.get(LOGIN_COOKIE), _browser_cookie, api.openapi
    )
    app.mount("/api/v1", api)
    return app


def _safe(target: str, otherwise: str = "/") -> str:
    """Where to go after a login: a page of this site, never another site's address.

    :param otherwise: what to give for a target that isn't one. The start leads to the user's first page.
    """
    # A browser reads a backslash as a slash, and drops tabs and line ends before it reads the address:
    # so the first is made what the browser makes of it, and nothing with the others is a target
    wanted = target.replace("\\", "/")
    try:
        if (
            not urlparse(wanted).netloc
            and not urlparse(wanted).scheme
            and wanted.startswith("/")
            and not wanted.startswith("//")
            and not any(ord(one) < 0x20 or ord(one) == 0x7F for one in wanted)
        ):
            return wanted
    except ValueError:
        # Not an address at all
        pass
    return otherwise
