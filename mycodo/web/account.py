"""A user's own account: their password, where they're logged in, and their keys for the API."""

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from mycodo.db import Permission
from mycodo.services import DashboardService, ServiceError, UserService
from mycodo.web.api import describe
from mycodo.web.devices import Site


def add_pages(
    app: FastAPI,
    site: Site,
    users: UserService,
    dashboards: DashboardService,
    login_token: Callable[[Request], str | None],
    known_browser: Callable[[Request, Response, str], None],
    api_schema: Callable[[], dict[str, Any]],
) -> None:
    """
    :param login_token: the token of the login a request comes with (its cookie)
    :param known_browser: gives the browser the token it's known by at its next login
    :param api_schema: the API's description, for the page that documents it
    """

    def account_page(request: Request, status: int = 200, **more: Any) -> Response:
        login = site.logged_in(request, None)
        user = login.user
        context = {
            "active": "account",
            "keys": users.api_keys(user.id),
            "logins": users.logins(user.id),
            "dashboards": dashboards.all() if user.may(Permission.VIEW_STATS) else None,
            "this_login": login.id,
            "problem": "",
            "note": "",
            "new_key": None,
            "key_name": "",
        } | more
        return site.page(request, "account.html", login, status=status, **context)

    @app.get("/account", response_class=HTMLResponse)
    def account(request: Request, changed: str = "", out: str = "", deleted: str = "") -> Response:
        note = ""
        if changed:
            note = "Your password is changed. Your other logins are ended, and your API keys are deleted."
        elif out:
            note = "Every other login of yours is ended."
        elif deleted:
            note = "The key is deleted. Whatever used it can't any more."
        return account_page(request, note=note)

    @app.post("/account/password", response_class=HTMLResponse)
    def change_password(
        request: Request,
        current: str = Form(""),
        new: str = Form(""),
        again: str = Form(""),
        csrf: str = Form(""),
    ) -> Response:
        login = site.logged_in(request, None)
        site.checked(request, login, csrf)
        if new != again:
            return account_page(request, 400, problem="The two new passwords aren't the same")
        try:
            # This login stays: the others, the API keys and the browsers the user was known in go
            browser = users.change_password(login.user.id, current, new, keep_login=login_token(request))
        except ServiceError as error:
            return account_page(
                request, 400, problem=str(error).replace("username or the password", "current password")
            )
        done = RedirectResponse("/account?changed=1", 303)
        # The right password was typed in this browser: it's one of the user's, as after a login
        known_browser(request, done, browser)
        return done

    @app.post("/account/logout-everywhere")
    def log_out_everywhere(request: Request, csrf: str = Form("")) -> Response:
        login = site.logged_in(request, None)
        site.checked(request, login, csrf)
        users.log_out_everywhere(login.user.id, keep_login=login_token(request))
        return RedirectResponse("/account?out=1", 303)

    @app.post("/account/keys", response_class=HTMLResponse)
    def add_key(request: Request, name: str = Form(""), csrf: str = Form("")) -> Response:
        login = site.logged_in(request, None)
        site.checked(request, login, csrf)
        try:
            key, made = users.add_api_key(login.user.id, name)
        except ServiceError as error:
            return account_page(request, 400, problem=str(error), key_name=name[:100])
        # Shown this once, in the answer to the form: it isn't stored, so no page can show it again
        return account_page(request, new_key=key, new_key_name=made.name)

    @app.post("/account/keys/{key_id}/delete")
    def delete_key(request: Request, key_id: str, csrf: str = Form("")) -> Response:
        login = site.logged_in(request, None)
        site.checked(request, login, csrf)
        try:
            users.delete_api_key(login.user.id, key_id)
        except ServiceError as error:
            raise site.refused(str(error), 404) from None
        return RedirectResponse("/account?deleted=1", 303)

    @app.get("/account/api", response_class=HTMLResponse)
    def api_docs(request: Request) -> Response:
        """What the API takes and gives, drawn from its own description: a page without any script."""
        login = site.logged_in(request, None)
        listed = describe(api_schema())
        groups: dict[str, list[dict[str, Any]]] = {}
        for one in listed:
            groups.setdefault(one["group"], []).append(one)
        origin = f"{request.url.scheme}://{request.headers.get('host', 'mycodo')}"
        return site.page(request, "api_docs.html", login, active="account", groups=groups, origin=origin)
