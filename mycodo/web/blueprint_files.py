"""The pages for the files of Blueprints: what's in one, importing, downloading, changing and deleting those of one's
own, and making one from what there is.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile

from mycodo.db import DeviceKind, Permission
from mycodo.module.loading import ModuleLoadError
from mycodo.registry.blueprints import EQUIPMENT, FILE_MOST, Blueprint, CantSave, IsThere, Item, read
from mycodo.services import DeviceInfo, LoginInfo, ServiceError
from mycodo.services.making import BlueprintMaker, asked_for
from mycodo.services.setups import SetupService
from mycodo.web.devices import KINDS, Site
from mycodo.web.operate import text as _text

PATH = "/blueprints"
FILES = PATH + "/files"
NAMES = {one.key: one.singular for one in KINDS} | {DeviceKind.ACTION: "Action"}
# A text can take four bytes for a character, and a form more than its text
_BYTES_MOST = FILE_MOST * 4


@dataclass(frozen=True)
class ItemView:
    """What a Blueprint adds, on its page."""

    item: Item
    kind: str
    # What its module is called, or its id when it isn't installed
    module: str
    missing: bool


@dataclass
class ChosenView:
    """A device that can be in a Blueprint, on the page that makes one."""

    device: DeviceInfo
    kind: str
    chosen: bool
    # Whether it can be asked for, and whether it is
    can_ask: bool
    asked: bool


@dataclass
class GroupView:
    name: str
    devices: list[ChosenView] = field(default_factory=list)


def add_pages(app: FastAPI, site: Site, setups: SetupService, maker: BlueprintMaker) -> None:
    blueprints, registry, devices = setups.blueprints, site.registry, site.devices

    def edits(request: Request) -> LoginInfo:
        return site.logged_in(request, Permission.EDIT_SETTINGS)

    async def sent(request: Request) -> tuple[LoginInfo, FormData]:
        login = await run_in_threadpool(edits, request)
        form = await request.form(max_files=1, max_part_size=_BYTES_MOST)
        site.checked(request, login, _text(form, "csrf"))
        return login, form

    def context(login: LoginInfo, **more: Any) -> dict[str, Any]:
        may_edit = login.user.may(Permission.EDIT_SETTINGS)
        return {"active": "blueprints", "path": PATH, "files": FILES, "may_edit": may_edit, "problem": ""} | more

    def find(blueprint_id: str, own: bool = False) -> Blueprint:
        found = blueprints.find(blueprint_id)
        if found is None:
            raise site.refused("There's no such Blueprint: its file was deleted", 404)
        if own and found.source == "builtin":
            raise site.refused(f"{found.name} comes with Mycodo, and stays as it is", 400)
        return found

    def text_of(blueprint: Blueprint) -> str:
        try:
            return blueprints.text_of(blueprint)
        except CantSave as error:
            raise site.refused(str(error), 404) from None

    # One of them

    @app.get(FILES + "/{blueprint_id}", response_class=HTMLResponse)
    def blueprint_page(request: Request, blueprint_id: str, saved: str = "", beside: str = "") -> Response:
        login = site.logged_in(request, Permission.VIEW_SETTINGS)
        one = find(blueprint_id)

        def views(items: Sequence[Item]) -> list[ItemView]:
            found = []
            for item in items:
                module = registry.find(item.kind, item.module)
                named = module.name if module is not None else item.module
                found.append(ItemView(item, NAMES.get(item.kind, item.kind), named, module is None))
            return found

        note, other = "It's saved." if saved else "", blueprints.find(beside) if saved and beside else None
        if other is not None and other.id != one.id:
            note = f"It's saved as a Blueprint of its own, as its id is another one. {other.name} is still there."
        shared = views(one.items)
        parts = [(part, views(part.items)) for part in one.parts]
        more = context(
            login,
            blueprint=one,
            asks=[one.get("label", one["id"]) for one in one.questions_of([part.id for part in one.parts])],
            shared=shared,
            parts=parts,
            missing=sorted(
                {view.module for listed in (shared, *(own for _, own in parts)) for view in listed if view.missing}
            ),
            own=one.source != "builtin",
            text=text_of(one),
            used=[info for info in setups.all() if info.blueprint_id == one.id],
            beside=setups.other_versions(one),
            note=note,
        )
        return site.page(request, "blueprint.html", login, **more)

    @app.get(FILES + "/{blueprint_id}/download")
    def download(request: Request, blueprint_id: str) -> Response:
        site.logged_in(request, Permission.VIEW_SETTINGS)
        one = find(blueprint_id)
        # An id is letters, digits and underscores
        named = {"Content-Disposition": f'attachment; filename="{one.id}.py"'}
        return Response(text_of(one), media_type="text/x-python", headers=named)

    # Importing and changing one

    def file_page(request: Request, login: LoginInfo, status: int = 200, **more: Any) -> Response:
        known: dict[str, Any] = {"text": "", "wrong": [], "there": None, "blueprint": None}
        known |= more
        return site.page(request, "blueprint_file.html", login, status=status, **context(login, **known))

    def save(
        request: Request, login: LoginInfo, text: str, replace: bool, blueprint: Blueprint | None = None
    ) -> Response:
        """
        :param blueprint: the one whose file was changed. None: it's a new one
        """
        try:
            made = read(text, "the file")
            saved = blueprints.save(text, replace=replace or (blueprint is not None and made.id == blueprint.id))
        except ModuleLoadError as error:
            wrong = [str(one) for one in error.problems]
            return file_page(request, login, 400, text=text, wrong=wrong, blueprint=blueprint)
        except IsThere as error:
            return file_page(request, login, 409, text=text, there=error.blueprint, blueprint=blueprint)
        except CantSave as error:
            return file_page(request, login, 400, text=text, problem=str(error), blueprint=blueprint)
        beside = f"&beside={blueprint.id}" if blueprint is not None and blueprint.id != saved.id else ""
        return RedirectResponse(f"{FILES}/{saved.id}?saved=1{beside}", 303)

    @app.get(PATH + "/import", response_class=HTMLResponse)
    def import_page(request: Request) -> Response:
        return file_page(request, edits(request))

    @app.post(PATH + "/import", response_class=HTMLResponse)
    async def import_file(request: Request) -> Response:
        login, form = await sent(request)
        text, file = _typed(form), form.get("file")
        if isinstance(file, UploadFile) and file.filename:
            content = await file.read(_BYTES_MOST + 1)
            try:
                text = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                return file_page(request, login, 400, problem="That file isn't text, so it isn't a Blueprint")
        if not text.strip():
            return file_page(request, login, 400, problem="Choose a file, or paste its text")
        return await run_in_threadpool(save, request, login, text, "replace" in form)

    @app.get(FILES + "/{blueprint_id}/edit", response_class=HTMLResponse)
    def edit_page(request: Request, blueprint_id: str) -> Response:
        login = edits(request)
        one = find(blueprint_id, own=True)
        return file_page(request, login, blueprint=one, text=text_of(one))

    @app.post(FILES + "/{blueprint_id}/edit", response_class=HTMLResponse)
    async def edit(request: Request, blueprint_id: str) -> Response:
        login, form = await sent(request)
        one = await run_in_threadpool(find, blueprint_id, True)
        return await run_in_threadpool(save, request, login, _typed(form), "replace" in form, one)

    @app.get(FILES + "/{blueprint_id}/delete", response_class=HTMLResponse)
    def ask_delete(request: Request, blueprint_id: str) -> Response:
        login = edits(request)
        one = find(blueprint_id, own=True)
        used = [info for info in setups.all() if info.blueprint_id == one.id]
        return site.page(request, "blueprint_delete.html", login, **context(login, blueprint=one, used=used))

    @app.post(FILES + "/{blueprint_id}/delete")
    async def delete(request: Request, blueprint_id: str) -> Response:
        await sent(request)
        one = await run_in_threadpool(find, blueprint_id, True)
        try:
            await run_in_threadpool(blueprints.delete, one.id)
        except CantSave as error:
            raise site.refused(str(error), 400) from None
        return RedirectResponse(PATH, 303)

    # Making one from what there is

    def make_page(
        request: Request,
        login: LoginInfo,
        chosen: set[str],
        boards: set[str],
        status: int = 200,
        asked: dict[str, bool] | None = None,
        **more: Any,
    ) -> Response:
        groups = []
        for part in devices.arrangement():
            listed = [
                ChosenView(
                    one,
                    NAMES.get(kind, kind),
                    one.id in chosen,
                    can_ask=kind in EQUIPMENT.values(),
                    asked=(asked or {}).get(one.id, asked_for(registry.find(one.kind, one.module), one.kind)),
                )
                for kind, of_kind in part.devices.items()
                for one in of_kind
            ]
            if listed:
                groups.append(GroupView(part.group.name if part.group else "", listed))
        known = {"name": "", "description": "", "author": ""} | more
        shown = [(one, one.id in boards) for one in maker.dashboards()]
        return site.page(
            request, "blueprint_make.html", login, status=status, **context(login, groups=groups, boards=shown, **known)
        )

    @app.get(PATH + "/make", response_class=HTMLResponse)
    def make_from(request: Request, group: str = "") -> Response:
        login = edits(request)
        part = next((one for one in devices.arrangement() if one.group is not None and one.group.id == group), None)
        chosen = {one.id for listed in part.devices.values() for one in listed} if part is not None else set()
        name = part.group.name if part is not None and part.group is not None else ""
        return make_page(request, login, chosen, maker.showing(chosen), name=name)

    @app.post(PATH + "/make", response_class=HTMLResponse)
    async def make(request: Request) -> Response:
        login, form = await sent(request)
        chosen = [one for one in form.getlist("device") if isinstance(one, str)]
        boards = [one for one in form.getlist("dashboard") if isinstance(one, str)]
        asked = {name.removeprefix("how-"): value == "ask" for name, value in form.items() if name.startswith("how-")}
        about: dict[str, Any] = {name: _text(form, name) for name in ("name", "description", "author")}

        def do() -> Response:
            try:
                made = maker.make(
                    devices=chosen, asked=[one for one, ask in asked.items() if ask], dashboards=boards, **about
                )
            except ServiceError as error:
                found = set(chosen), set(boards)
                return make_page(request, login, *found, status=400, asked=asked, problem=str(error), **about)
            return file_page(request, login, text=made.text, made=made)

        return await run_in_threadpool(do)


def _typed(form: FormData) -> str:
    """The text of a file as it was typed: a browser sends each line's end as two characters."""
    typed = form.get("text")
    found = typed.replace("\r\n", "\n").strip() if isinstance(typed, str) else ""
    return found + "\n" if found else ""
