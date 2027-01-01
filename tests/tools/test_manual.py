"""The manual says what Mycodo says: its names are those on the pages, and every module has its page."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mycodo.db import Database, upgrade
from mycodo.registry import Registry, pre_output
from mycodo.registry.blueprints import Blueprints
from mycodo.services import DashboardService, DeviceService, MethodService, notifications, rescale
from mycodo.services.setups import SetupService
from mycodo.web.app import MENU
from mycodo.widgets import WIDGETS
from tools import manual_reference

ROOT = Path(__file__).parents[2]
DOCS = ROOT / "docs"
WRITTEN = sorted(page for page in DOCS.rglob("*.md") if "reference" not in page.relative_to(DOCS).parts)
# What of a module's declaration is shown as a name
SHOWN = ("name", "label", "section")


def _declared(said: Any) -> Iterator[str]:
    """Every name in what a module declares: of itself, its options, their choices, its measurements and commands."""
    if isinstance(said, dict):
        for key, value in said.items():
            if key in SHOWN and isinstance(value, str):
                yield value
            elif key == "item_label":
                # The button that adds one to a list
                yield f"Add {value.lower()}"
            else:
                yield from _declared(value)
    elif isinstance(said, list | tuple):
        for one in said:
            yield from _declared(one)


@pytest.fixture(scope="module")
def names() -> set[str]:
    """Every text on Mycodo's pages, whole."""
    found = {str(entry["label"]) for entry in MENU}
    for module in Registry.with_builtin().all():
        found |= set(_declared(dict(module.declaration)))
    # What Mycodo adds itself to a module's settings, and to its measurements
    found |= {*_declared(pre_output.OPTIONS), *_declared(rescale.OPTIONS), *_declared(notifications.OPTIONS)}
    for widget in WIDGETS.values():
        found |= {widget.name, *_declared(widget.options)}
    in_words = re.compile(r"""_\(\s*(["'])(.+?)(?<!\\)\1\s*[,)]""", re.DOTALL)
    web = ROOT / "mycodo" / "web"
    for file in [*web.rglob("*.html"), *web.rglob("*.py")]:
        found |= {match[2] for match in in_words.finditer(file.read_text(encoding="utf-8"))}
    return found


@pytest.mark.parametrize("page", WRITTEN, ids=lambda page: page.relative_to(DOCS).as_posix())
def test_whats_bold_is_a_name_on_mycodos_pages(page: Path, names: set[str]) -> None:
    """Bold written ``**so**`` is a button, a setting or another name. Emphasis is written ``__so__``."""
    text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.DOTALL)
    bold = [found.rstrip(":") for found in re.findall(r"\*\*(.+?)\*\*", text)]
    assert [name for name in bold if name not in names] == []


def test_every_module_has_its_page(tmp_path: Path) -> None:
    manual_reference.write(tmp_path)
    for module in Registry.with_builtin().all():
        page = tmp_path / f"{module.kind}s" / f"{module.id}.md"
        assert page.read_text(encoding="utf-8").startswith(f"# {module.name}\n"), module.id
        # The list of its kind leads to it
        listed = (tmp_path / "_lists" / f"{module.kind}s.md").read_text(encoding="utf-8")
        assert f"/reference/{module.kind}s/{module.id}.md)" in listed


@pytest.mark.parametrize("kind", ["input", "output", "function", "action"])
def test_every_device_is_in_the_menu(kind: str) -> None:
    """In the order of their names. A new module's page is added to "nav" in mkdocs.yml."""
    menu = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    modules = sorted(Registry.with_builtin().all(kind), key=lambda one: one.name.casefold())
    assert re.findall(rf"- (reference/{kind}s/\w+\.md)\n", menu) == [
        f"reference/{kind}s/{one.id}.md" for one in modules
    ]


def test_every_blueprint_has_its_page(tmp_path: Path) -> None:
    """A written one, which takes in what the file of the Blueprint says."""
    manual_reference.write(tmp_path)
    for blueprint in Blueprints.with_builtin().all():
        page = DOCS / "blueprints" / manual_reference.BLUEPRINT_PAGES[blueprint.id]
        said = page.read_text(encoding="utf-8")
        assert said.startswith(f"# {blueprint.name}\n") and f'--8<-- "blueprint_{blueprint.id}.md"' in said
        asked = (tmp_path / "_lists" / f"blueprint_{blueprint.id}.md").read_text(encoding="utf-8")
        for question in blueprint.questions_of([part.id for part in blueprint.parts]):
            assert manual_reference.text(question["label"]) in asked


def test_the_example_of_a_blueprint_works(tmp_path: Path) -> None:
    """As someone would who copies it: it can be imported, and answered it can be added."""
    page = (DOCS / "blueprints" / "writing.md").read_text(encoding="utf-8")
    example, _ = re.findall(r"```python\n(.*?)```", page, re.DOTALL)
    database = Database(tmp_path / "mycodo.db")
    upgrade(database)
    registry = Registry.with_builtin()
    blueprints = Blueprints(tmp_path / "blueprints")
    blueprints.save(example)
    devices = DeviceService(database, registry)
    setups = SetupService(database, registry, blueprints, devices, DashboardService(database, registry))
    begun = setups.begin("keep_humid")
    sensor = {"new": "htu21d", "channel": 1}
    setups.answer(begun.id, answers={"probe": sensor, "humidifier": {"new": "gpio_on_off", "channel": 0}})
    plan = setups.look(begun.id)
    assert [(one.title, one.problem) for one in plan.devices if one.problem] == []
    assert len(setups.add(begun.id).pieces) == 4


@pytest.mark.parametrize(
    ("fan", "tasks"), [(False, ["Put the herbs in", "Open the flap"]), (True, ["Put the herbs in"])]
)
def test_the_example_of_a_program_works(tmp_path: Path, fan: bool, tasks: list[str]) -> None:
    """Put in a file with the questions it goes by."""
    page = (DOCS / "blueprints" / "writing.md").read_text(encoding="utf-8")
    _, example = re.findall(r"```python\n(.*?)```", page, re.DOTALL)
    questions = [
        {"id": "warm", "type": "number", "label": "Warm", "default": 35},
        {"id": "fan", "type": "channel", "label": "Fan"},
    ]
    about = {"id": "herbs", "name": "Herbs", "version": "1.0", "description": "Dries herbs.", "questions": questions}
    database = Database(tmp_path / "mycodo.db")
    upgrade(database)
    registry = Registry.with_builtin()
    blueprints = Blueprints(tmp_path / "blueprints")
    blueprints.save(f"BLUEPRINT = {about | {'add': 'HERE'}!r}".replace("'HERE'", f"[{example}]"))
    devices, methods = DeviceService(database, registry), MethodService(database, registry)
    boards = DashboardService(database, registry)
    setups = SetupService(database, registry, blueprints, devices, boards, methods)
    begun = setups.begin("herbs")
    setups.answer(begun.id, answers={"fan": {"new": "gpio_on_off", "channel": 0}} if fan else {})
    added = setups.methods_of(setups.add(begun.id))["drying"]
    first, gentle, warmer = (row.options for row in added.rows)
    assert [one["text"] for one in first["tasks"]] == tasks
    assert (gentle["value"], gentle["others"], warmer["value"]) == (35, {"fan": True} if fan else {}, 40)


def test_every_page_is_in_the_menu() -> None:
    menu = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert [page.name for page in WRITTEN if f": {page.relative_to(DOCS).as_posix()}\n" not in menu] == []
