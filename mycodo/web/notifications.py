"""The Notifications page: what Mycodo tells its users of by a message, and how it's sent."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from mycodo.db import Permission
from mycodo.registry import InvalidOptions
from mycodo.services.notifications import EMAIL, NTFY, OPTIONS, NotificationService, new_topic
from mycodo.web import forms
from mycodo.web.daemon import DaemonDown, DaemonRefused
from mycodo.web.devices import Site

# Whoever may read a topic's name can read what's sent to it, so seeing the settings needs this too
NEEDS = Permission.EDIT_SETTINGS
WAY_NAMES = {NTFY: "ntfy", EMAIL: "email"}


def add_pages(app: FastAPI, site: Site, notifications: NotificationService) -> None:
    async def form_of(request: Request) -> tuple[Any, Any]:
        login = await run_in_threadpool(site.logged_in, request, NEEDS)
        form = await request.form()
        site.checked(request, login, str(form.get("csrf") or ""))
        return login, form

    async def shown_page(
        request: Request,
        login: Any,
        status: int = 200,
        typed: dict[str, Any] | None = None,
        errors: dict[str, str] | None = None,
        problem: str = "",
        note: str = "",
        template: str = "notifications.html",
    ) -> Response:
        """The page, as saved or with what was typed."""
        saved = await run_in_threadpool(notifications.shown)
        values = saved.values | (typed or {})
        if not values["ntfy_topic"]:
            # Made up here, and saved with the rest: whoever wants another one types it
            values["ntfy_topic"] = new_topic()

        def left_out() -> list[Any]:
            ids = notifications.left_out()
            return [device for device in site.devices.all() if device.id in ids] if ids else []

        whole = template == "notifications.html"
        return site.page(
            request,
            template,
            login,
            status=status,
            active="notifications",
            fields=forms.fields(OPTIONS, values, errors, saved.saved_secrets, typed_again=bool(errors)),
            form_at="/notifications",
            ways=[(way, WAY_NAMES[way]) for way in WAY_NAMES if saved.values[way]],
            state=await site.daemon.notifications() if whole else None,
            left_out=await run_in_threadpool(left_out) if whole else [],
            pages={"input": "inputs", "output": "outputs", "function": "functions"},
            on=saved.values["problems"],
            problem=problem,
            note=note,
        )

    @app.get("/notifications", response_class=HTMLResponse)
    async def show(request: Request, saved: str = "", tested: str = "") -> Response:
        login = await run_in_threadpool(site.logged_in, request, NEEDS)
        note = "Saved." if saved else ""
        if tested:
            note = "Saved, and a test is sent. Look whether it has arrived."
        return await shown_page(request, login, note=note)

    @app.post("/notifications/form", response_class=HTMLResponse)
    async def redraw(request: Request) -> Response:
        """The fields again, for what's typed so far: one can show others. Nothing is saved."""
        login, form = await form_of(request)
        saved = await run_in_threadpool(notifications.shown)
        typed = forms.read(OPTIONS, form, saved.values)
        return await shown_page(request, login, typed=typed, template="partials/option_fields.html")

    @app.post("/notifications", response_class=HTMLResponse)
    async def save(request: Request) -> Response:
        login, form = await form_of(request)
        saved = await run_in_threadpool(notifications.shown)
        typed = forms.read(OPTIONS, form, saved.values)
        if typed.get("ntfy") and not typed.get("ntfy_topic"):
            # Without the page's script its field wasn't there yet. Emptied, it's another one that's wanted.
            typed["ntfy_topic"] = new_topic()
        try:
            await run_in_threadpool(notifications.save, typed)
        except InvalidOptions as error:
            problem = "Not saved: see what's marked below."
            return await shown_page(request, login, 400, typed, dict(error.errors), problem)
        await site.daemon.notifications(changed=True)
        if "test" not in form:
            return RedirectResponse("/notifications?saved=1", 303)
        ways, failed = await run_in_threadpool(notifications.ways), []
        for way in ways:
            try:
                await site.daemon.test_notification(way)
            except DaemonDown as error:
                failed = [str(error)]
                break
            except DaemonRefused as error:
                failed.append(f"By {WAY_NAMES[way]}: {error}")
        if not ways:
            failed = ["Neither ntfy nor email is switched on"]
        if failed:
            problem = "Saved, and the test isn't sent. " + ". ".join(failed)
            return await shown_page(request, login, 502 if ways else 400, problem=problem)
        return RedirectResponse("/notifications?tested=1", 303)
