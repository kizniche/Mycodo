"""The pages for dashboards: looking at one, changing its widgets, and the list of them."""

import asyncio
import html
import json
import re
from datetime import UTC, datetime, timedelta

import pytest

from mycodo import methods as calc
from mycodo.config import Config
from mycodo.db import Role, RolePermission
from mycodo.measurements import MemoryStore, Point, StoreError
from mycodo.registry import Registry
from mycodo.services import DashboardService, DeviceService, MethodService, UserService
from mycodo.web.app import create_app
from mycodo.web.daemon import DaemonRefused

from .conftest import Browser
from .test_devices import GAUGE, QUICK, RUNNING, Daemon, as_role, log_in


@pytest.fixture
def daemon():
    return Daemon()


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def client(database, daemon, store, tmp_path, write_module):
    registry = Registry.with_builtin()
    registry.add_file(write_module(GAUGE, "gauge.py"))
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    app = create_app(config, database=database, daemon=daemon, hasher=QUICK, registry=registry, store=store)
    client = Browser(app)
    client.registry = registry
    client.users = UserService(database, hasher=QUICK)
    client.devices = DeviceService(database, registry)
    client.boards = DashboardService(database, registry)
    client.users.create_first_admin("kyle", "correct horse")
    log_in(client, "kyle", "correct horse")
    yield client
    client.close()


@pytest.fixture
def tank(client):
    return client.devices.add("input", "gauge", name="Tank <1>")


@pytest.fixture
def board(client):
    return client.boards.add("Cellar & co")


def send(client, path, **form):
    return client.post("/dashboards" + path, data={"csrf": client.csrf, **form})


def chosen(measurement, **more):
    return {"measurement": {"measurement": measurement.id}, **more}


def value(at, number):
    return {"time": at.isoformat(), "value": number}


def text(page):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page.text))


def test_the_first_dashboard_is_made_and_opens_after_a_login(client):
    assert client.get("/").headers["location"] == "/devices"
    none = client.get("/dashboards")
    assert none.status_code == 200 and "no dashboard yet" in none.text and "Add dashboard" in none.text
    made = send(client, "/new", name="Cellar")
    (one,) = client.boards.all()
    assert (made.status_code, made.headers["location"]) == (303, f"/dashboards/{one.id}?edit=1")
    editing = client.get(made.headers["location"])
    assert "Add a widget first" in editing.text and f'href="/dashboards/{one.id}/add"' in editing.text
    assert client.get("/").headers["location"] == f"/dashboards/{one.id}"
    assert client.get("/dashboards").headers["location"] == f"/dashboards/{one.id}"
    # What isn't right is said where it was typed
    wrong = send(client, "/new", name="  ")
    assert wrong.status_code == 400 and "A dashboard needs a name" in wrong.text


def test_the_list_renames_moves_copies_and_deletes(client, board):
    second = client.boards.add("House")
    page = client.get("/dashboards/manage")
    assert 'value="Cellar &amp; co"' in page.text and 'value="House"' in page.text
    assert send(client, f"/{board.id}/rename", name="Cellar").status_code == 303
    assert send(client, f"/{board.id}/rename", name="").status_code == 400
    assert send(client, f"/{second.id}/move", after="").status_code == 303
    assert [one.name for one in client.boards.all()] == ["House", "Cellar"]
    assert send(client, f"/{second.id}/copy").status_code == 303
    assert [one.name for one in client.boards.all()] == ["House", "House (copy)", "Cellar"]
    # The list to choose from has the same order: in the menu of every page, and under the name of the one that's open
    listed = re.compile(r'<a href="/dashboards/([0-9a-f-]{36})"([^>]*)>([^<]+)</a>')
    names = [(name, "current" in more) for _, more, name in listed.findall(client.get("/inputs").text)]
    assert names == [("House", False), ("House (copy)", False), ("Cellar", False)]
    opened = listed.findall(client.get(f"/dashboards/{board.id}").text)
    assert [name for _, _, name in opened] == ["House", "House (copy)", "Cellar"] * 2
    assert {name for _, more, name in opened if "current" in more} == {"Cellar"}
    asked = client.get(f"/dashboards/{board.id}/delete")
    assert "Delete Cellar?" in asked.text and len(client.boards.all()) == 3
    gone = send(client, f"/{board.id}/delete")
    assert gone.headers["location"] == "/dashboards/manage?deleted=1"
    assert "The dashboard was deleted" in client.get(gone.headers["location"]).text
    assert client.get(f"/dashboards/{board.id}").status_code == 404


def test_a_user_chooses_what_opens_after_a_login(client, board):
    second = client.boards.add("House")
    account = client.get("/account").text
    assert "After login" in account and "House" in account
    for choice, opens in (
        (second.id, f"/dashboards/{second.id}"),
        ("overview", "/devices"),
        ("first", f"/dashboards/{board.id}"),
    ):
        saved = client.post("/preferences", data={"csrf": client.csrf, "landing_page": choice, "back": "/account"})
        assert saved.status_code == 303
        assert client.get("/").headers["location"] == opens
    # The Dashboards page of the menu opens a dashboard also for one whose login opens the overview
    assert client.get("/dashboards").headers["location"] == f"/dashboards/{board.id}"


def test_a_widget_is_added_set_up_and_looked_at(client, board, tank, daemon):
    temperature, humidity = tank.measurements
    offered = client.get(f"/dashboards/{board.id}/add").text
    assert all(f"<h2>{name}</h2>" in offered for name in ("Graph", "Measurement", "Text"))
    made = send(client, f"/{board.id}/add", kind="measurement")
    (widget,) = client.boards.get(board.id).widgets
    assert made.headers["location"] == f"/dashboards/widgets/{widget.id}?added=1"
    page = client.get(made.headers["location"])
    assert "Added. Set it up here" in page.text and "Tank &lt;1&gt;: Temperature" in page.text
    # Nothing chosen yet, which the dashboard says with a link to where that's done
    assert "No measurement is chosen yet" in client.get(f"/dashboards/{board.id}").text

    form = {
        "name": "Now",
        "shown.values": "1",
        "option.values.0.id": "",
        "shown.values.0.measurement": "1",
        "option.values.0.measurement": temperature.id,
        "shown.values.0.name": "1",
        "option.values.0.name": "",
        "shown.values.0.decimals": "1",
        "option.values.0.decimals": "1",
        "shown.show_name": "1",
        "option.show_name": "1",
        "x": "3",
        "y": "1",
        "width": "8",
        "height": "4",
    }
    saved = send(client, f"/widgets/{widget.id}", **form)
    assert saved.headers["location"] == f"/dashboards/{board.id}?edit=1#w-{widget.id}"
    now = client.boards.widget(widget.id)
    assert (now.name, now.x, now.y, now.width, now.height) == ("Now", 2, 0, 8, 4)
    assert [one["measurement"] for one in now.options["values"]] == [{"measurement": temperature.id}]

    # Its value, by itself and in the page. An old one is marked.
    assert "No value since Mycodo" in client.get(f"/dashboards/{board.id}").text
    daemon.states[tank.id] = RUNNING
    daemon.values[temperature.id] = value(datetime.now(UTC), 21.234)
    looked = client.get(f"/dashboards/{board.id}")
    assert (
        ">21.2</b>" in looked.text
        and "Tank &lt;1&gt;" in looked.text
        and "<form method" not in looked.text.split('id="dash"')[1]
    )
    assert f'data-devices="{tank.id}"' in looked.text and "gridstack" in looked.text and "echarts" not in looked.text
    part = client.get(f"/dashboards/widgets/{widget.id}/part")
    assert ">21.2</b>" in part.text and "<html" not in part.text and "old" not in text(part)
    daemon.values[temperature.id] = value(datetime.now(UTC) - timedelta(hours=1), 20.0)
    assert "· old" in text(client.get(f"/dashboards/widgets/{widget.id}/part"))
    # The daemon away: the dashboard is still there
    daemon.up = False
    assert client.get(f"/dashboards/{board.id}").status_code == 200


def test_what_isnt_right_on_a_widgets_page_is_said_there(client, board):
    widget = client.boards.add_widget(board.id, "graph")
    form = {"name": "Kept", "shown.length": "1", "option.length": "-3"}
    wrong = send(client, f"/widgets/{widget.id}", **form)
    assert (
        wrong.status_code == 400 and "Not saved" in wrong.text and 'value="Kept"' in wrong.text and "-3" in wrong.text
    )
    for place in (
        {"x": "0", "y": "1", "width": "1", "height": "1"},
        {"x": "24", "y": "1", "width": "2", "height": "1"},
        {"x": "a", "y": "1", "width": "2", "height": "1"},
    ):
        refused = send(client, f"/widgets/{widget.id}", name="New", **place)
        assert refused.status_code == 400 and f'name="x" value="{place["x"]}"' in refused.text
    assert client.boards.widget(widget.id) == widget
    # Redrawn for what's typed so far, saving nothing: a color of one's own asks which
    typed = {"shown.lines": "1", "option.lines.0.id": "", "shown.lines.0.color": "1", "option.lines.0.color": "own"}
    again = send(client, f"/widgets/{widget.id}/form", **typed)
    assert 'type="color"' in again.text and "<html" not in again.text
    assert client.boards.widget(widget.id) == widget


def test_several_measurements_are_added_to_a_graph_with_the_buttons_of_its_page(client, board, tank):
    """As a browser does it: each request goes where the page says it goes."""
    widget = client.boards.add_widget(board.id, "graph")
    page = re.sub(r"<noscript>.*?</noscript>", "", client.get(f"/dashboards/widgets/{widget.id}").text, flags=re.S)
    # The first box is there to fill in, and a button for the next one. A graph needs no marked values.
    assert "Measurement 1</legend>" in page and "Measurement 2</legend>" not in page and "Marked value 1" not in page
    assert ">Add measurement</button>" in page and ">Add marked value</button>" in page
    temperature, humidity = tank.measurements
    form = {
        "csrf": client.csrf,
        "shown.lines": "1",
        "option.lines.0.id": "",
        "shown.lines.0.measurement": "1",
        "option.lines.0.measurement": temperature.id,
    }

    def pressed(page, button):
        """What the page is after one of its buttons, and what it's called."""
        (tag,) = [one for one in re.findall(r"<button [^>]*hx-post[^>]*>", page) if button in one]
        more = json.loads(html.unescape(re.search(r"hx-vals='([^']+)'", tag).group(1)))
        answer = client.post(
            re.search(r'hx-post="([^"]+)"', tag).group(1), data=form | more, headers={"HX-Request": "true"}
        )
        assert answer.status_code == 200 and "<html" not in answer.text
        return answer.text

    # Choosing one asks for the form again, at an address that's there
    asked = re.search(r'<select name="option.lines.0.measurement" hx-post="([^"]+)"', page).group(1)
    assert client.post(asked, data=form).status_code == 200
    page = pressed(page, "add.lines")
    assert "Measurement 2</legend>" in page and "Measurement 3</legend>" not in page
    form |= {"option.lines.1.id": "", "shown.lines.1.measurement": "1", "option.lines.1.measurement": ""}
    # With an empty box there, that's the one to fill in: no second is added
    assert "Measurement 3</legend>" not in pressed(page, "add.lines")
    form["option.lines.1.measurement"] = humidity.id
    assert client.post(f"/dashboards/widgets/{widget.id}", data=form).status_code == 303
    lines = client.boards.widget(widget.id).options["lines"]
    assert [one["measurement"]["measurement"] for one in lines] == [temperature.id, humidity.id]
    # With some saved, the page has an empty box only for a browser without scripts, which can also remove one there
    whole = client.get(f"/dashboards/widgets/{widget.id}").text
    page = re.sub(r"<noscript>.*?</noscript>", "", whole, flags=re.S)
    assert "Measurement 2</legend>" in page and "Measurement 3</legend>" not in page
    assert "Measurement 3</legend>" in whole and 'type="checkbox" name="option.lines.0.remove"' in whole
    assert 'type="checkbox" name="option.lines.0.remove"' not in page
    # One that's removed is gone once the rest is saved
    form |= {f"option.lines.{place}.id": one["id"] for place, one in enumerate(lines)}
    left = pressed(page, "option.lines.0.remove")
    assert "Measurement 2</legend>" not in left and f'value="{lines[1]["id"]}"' in left
    assert client.boards.widget(widget.id).options["lines"] == lines
    # What htmx puts into the page has none of that: there it would be fields like all others
    assert "noscript" in whole and "noscript" not in client.post(asked, data=form, headers={"HX-Request": "true"}).text
    without = {"option.lines.2.id": "", "shown.lines.2.measurement": "1", "option.lines.2.measurement": temperature.id}
    sent = form | without | {"option.lines.0.remove": "1"}
    assert client.post(f"/dashboards/widgets/{widget.id}", data=sent).status_code == 303
    now = client.boards.widget(widget.id).options["lines"]
    assert [one["measurement"]["measurement"] for one in now] == [humidity.id, temperature.id]


def test_the_menus_dashboards_are_never_read_on_the_event_loop(client, board, monkeypatch):
    read = []

    def all_of_them(self, really=DashboardService.all):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            read.append(True)
        else:
            read.append(False)
        return really(self)

    monkeypatch.setattr(DashboardService, "all", all_of_them)
    for page in ("/inputs", "/outputs", "/functions", "/methods", "/system", "/nowhere", f"/dashboards/{board.id}"):
        read.clear()
        assert f'href="/dashboards/{board.id}"' in client.get(page).text, page
        assert read and all(read), page


def test_only_who_may_look_at_dashboards_finds_them_in_the_menu(client, board):
    # One, for a user who may add others: it's in a list, which also leads to where they're added
    page = client.get("/inputs").text
    assert "menu-drop" in page and "Manage dashboards" in page
    # For one who only looks, a list of one is no choice
    as_role(client, "kiosk")
    page = client.get(f"/dashboards/{board.id}").text
    assert "menu-drop" not in page and "Manage dashboards" not in page
    client.boards.add("House")
    page = client.get(f"/dashboards/{board.id}").text
    assert "menu-drop" in page and ">House</a>" in page and "Manage dashboards" not in page


def test_an_empty_item_isnt_added_and_a_chosen_one_begins_with_its_defaults(client, board, tank):
    widget = client.boards.add_widget(board.id, "graph")
    page = client.get(f"/dashboards/widgets/{widget.id}").text
    form = {"csrf": client.csrf}
    # What a browser sends of the page as it is
    for field in re.findall(r"<input [^>]+>", page.split('id="settings"')[1].split("</form>")[0]):
        name = re.search(r'name="([^"]+)"', field).group(1)
        shown = re.search(r'value="([^"]*)"', field)
        if 'type="checkbox"' not in field or " checked" in field:
            form.setdefault(name, shown.group(1) if shown else "")
    for name, choices in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        picked = re.search(r'<option value="([^"]*)" selected', choices)
        form[name] = picked.group(1) if picked else ""
    assert form["option.lines.0.drawn"] == "auto" and form["option.lines.0.color"] == "auto"
    assert client.post(f"/dashboards/widgets/{widget.id}", data=form).status_code == 303
    assert client.boards.widget(widget.id).options["lines"] == []
    form["option.lines.0.measurement"] = tank.measurements[0].id
    assert client.post(f"/dashboards/widgets/{widget.id}", data=form).status_code == 303
    (line,) = client.boards.widget(widget.id).options["lines"]
    assert (line["drawn"], line["color"]) == ("auto", "auto")


def test_a_removed_widget_only_goes_back_to_its_own_dashboard(client, board, tank):
    widget = client.boards.add_widget(
        board.id, "graph", "Climate", {"lines": [chosen(tank.measurements[0])]}, (3, 4, 9, 5)
    )
    gone = send(client, f"/widgets/{widget.id}/remove")
    assert client.boards.get(board.id).widgets == ()
    page = client.get(gone.headers["location"])
    assert "Climate was removed" in page.text
    token = re.search(r'name="undo" value="([^"]+)"', page.text).group(1)
    other = client.boards.add("Other")
    # Not on another dashboard than the one it was on
    assert send(client, f"/{other.id}/restore", undo=token).status_code == 410
    assert client.boards.get(other.id).widgets == ()
    assert send(client, f"/{board.id}/restore", undo=token).status_code == 303


def test_undo_brings_a_widget_back_as_it_was(client, board, tank):
    widget = client.boards.add_widget(
        board.id, "graph", "Climate", {"lines": [chosen(tank.measurements[0])]}, (3, 4, 9, 5)
    )
    page = client.get(send(client, f"/widgets/{widget.id}/remove").headers["location"])
    token = re.search(r'name="undo" value="([^"]+)"', page.text).group(1)
    assert send(client, f"/{board.id}/restore", undo=token).status_code == 303
    (back,) = client.boards.get(board.id).widgets
    assert (back.name, back.x, back.y, back.width, back.height) == ("Climate", 3, 4, 9, 5)
    # Each line has an ID of its own again, and the rest is the same
    assert [one | {"id": ""} for one in back.options["lines"]] == [one | {"id": ""} for one in widget.options["lines"]]
    assert send(client, f"/{board.id}/restore", undo=token).status_code == 410
    # A copy is below
    assert send(client, f"/widgets/{back.id}/copy").status_code == 303
    assert [one.y for one in client.boards.get(board.id).widgets] == [4, 9]


def on_phone(page):
    """The widgets of a page as its script puts them on a phone, a left out one with a star."""
    tags = re.findall(r'<section class="grid-stack-item"[^>]*>', page.text)
    placed = sorted((int(re.search(r'data-phone-at="(\d+)"', one).group(1)), one) for one in tags)
    return [
        re.search(r'aria-label="([^"]*)"', one).group(1) + ("*" if "data-phone-hidden" in one else "")
        for _, one in placed
    ]


def test_a_phone_has_an_order_of_its_own(client, board):
    a, b, c = (client.boards.add_widget(board.id, "text", name) for name in "ABC")
    path, headers = f"/dashboards/{board.id}/phone", {"X-CSRF-Token": client.csrf}
    here = f"/dashboards/{board.id}"
    assert on_phone(client.get(here)) == ["A", "B", "C"]
    # Arranged on a page of its own while editing, with nothing to go back from yet
    page = client.get(here + "?edit=phone").text
    assert "data-phone-view" in page and re.search(r"data-phone-automatic hidden", page)
    assert "data-phone-view" not in client.get(here + "?edit=1").text and "data-phone=" not in client.get(here).text
    moved = client.post(path, json={"order": [c.id, a.id, b.id]}, headers=headers)
    assert moved.json() == {"order": [c.id, a.id, b.id], "own": True}
    assert client.post(path, json={"hidden": {a.id: True}}, headers=headers).status_code == 200
    assert client.post(path, json={"heights": {c.id: 200}}, headers=headers).status_code == 200
    page = client.get(here)
    assert on_phone(page) == ["C", "A*", "B"] and 'data-phone-height="200"' in page.text
    # The wide screen has them where they were
    assert [one.name for one in client.boards.get(board.id).widgets] == ["A", "B", "C"]
    # A page of another site, and what isn't an order or a height
    assert client.post(path, json={"order": []}).status_code == 403
    for wrong in ([], 3, {"order": 3}, {"hidden": [a.id]}, {"heights": {a.id: "high"}}, {"heights": {a.id: 3}}):
        assert client.post(path, json=wrong, headers=headers).status_code == 400, wrong
    assert client.post(path, content=b"{", headers=headers).status_code == 400
    assert on_phone(client.get(here)) == ["C", "A*", "B"]

    # All automatic again, and back
    gone = send(client, f"/{board.id}/phone/automatic", edit="phone")
    page = client.get(gone.headers["location"])
    assert on_phone(page) == ["A", "B", "C"] and "data-phone-view" in page.text
    token = re.search(r'name="undo" value="([^"]+)"', page.text).group(1)
    assert send(client, f"/{client.boards.add('Other').id}/restore", undo=token).status_code == 410
    back = send(client, f"/{board.id}/restore", undo=token, edit="phone")
    assert back.headers["location"] == here + "?edit=phone"
    assert on_phone(client.get(here)) == ["C", "A*", "B"]


def test_a_widgets_page_sets_what_a_phone_shows_of_it(client, board):
    widget = client.boards.add_widget(board.id, "text", "Notes")
    page = client.get(f"/dashboards/widgets/{widget.id}?edit=phone").text
    assert f'href="/dashboards/{board.id}?edit=phone#w-{widget.id}"' in page
    form = {"name": "Notes", "edit": "phone", "phone": "1", "phone_height": "300", "phone_hidden": "1"}
    saved = send(client, f"/widgets/{widget.id}", **form)
    assert saved.headers["location"] == f"/dashboards/{board.id}?edit=phone#w-{widget.id}"
    now = client.boards.widget(widget.id)
    assert (now.phone_height, now.phone_hidden) == (300, True)
    page = client.get(f"/dashboards/widgets/{widget.id}").text
    assert 'name="phone_height" value="300"' in page and re.search(r'name="phone_hidden" value="1" checked', page)
    for wrong in ("49", "2001", "high", "-60", "²"):
        refused = send(client, f"/widgets/{widget.id}", **form | {"phone_height": wrong})
        assert refused.status_code == 400 and f'name="phone_height" value="{wrong}"' in refused.text
    # A form without these fields leaves them, and an emptied height is automatic
    assert send(client, f"/widgets/{widget.id}", name="Notes").status_code == 303
    assert client.boards.widget(widget.id).phone_height == 300
    assert send(client, f"/widgets/{widget.id}", name="Notes", phone="1", phone_height="").status_code == 303
    now = client.boards.widget(widget.id)
    assert (now.phone_height, now.phone_hidden) == (None, False)


def test_the_view_that_is_edited_stays_the_one(client, board):
    """Each thing done in the phone view leads back to it."""
    add = client.get(f"/dashboards/{board.id}/add?edit=phone").text
    assert 'name="edit" value="phone"' in add
    made = send(client, f"/{board.id}/add", kind="text", edit="phone")
    assert made.headers["location"].endswith("?added=1&edit=phone")
    (widget,) = client.boards.get(board.id).widgets
    here = f"/dashboards/{board.id}?edit="
    copied = send(client, f"/widgets/{widget.id}/copy", edit="phone")
    assert copied.headers["location"].startswith(here + "phone#w-")
    assert send(client, f"/widgets/{widget.id}/remove", edit="phone").headers["location"].startswith(here + "phone&")
    # And nothing else is taken for one
    (copy,) = client.boards.get(board.id).widgets
    assert send(client, f"/widgets/{copy.id}/copy", edit="x&y").headers["location"].startswith(here + "1#w-")


def test_places_are_sent_by_the_page(client, board):
    widget = client.boards.add_widget(board.id, "text")
    path, headers = f"/dashboards/{board.id}/places", {"X-CSRF-Token": client.csrf}
    second = client.boards.add_widget(board.id, "text")
    # The answer has the order on a phone, which follows the grid
    answer = client.post(path, json={widget.id: [4, 20, 10, 6]}, headers=headers)
    assert answer.status_code == 200 and answer.json() == {"order": [second.id, widget.id], "own": False}
    assert client.post(path, json={widget.id: [4, 2, 10, 6]}, headers=headers).status_code == 200
    placed = client.boards.widget(widget.id)
    assert (placed.x, placed.y, placed.width, placed.height) == (4, 2, 10, 6)
    # From a page of another site
    assert client.post(path, json={widget.id: [0, 0, 1, 1]}).status_code == 403
    for wrong in ([], {widget.id: 3}, {widget.id: [1, 2]}, {widget.id: [20, 0, 9, 1]}, {widget.id: ["a", 0, 1, 1]}):
        assert client.post(path, json=wrong, headers=headers).status_code == 400
    for wrong in (b"{", b'{"' + widget.id.encode() + b'": [Infinity, 0, 1, 1]}'):
        assert client.post(path, content=wrong, headers=headers).status_code == 400
    assert client.boards.widget(widget.id) == placed
    assert send(client, f"/{board.id}/rows", row_height="40").status_code == 303
    assert client.boards.get(board.id).row_height == 40
    assert [send(client, f"/{board.id}/rows", row_height=one).status_code for one in ("5", "a")] == [400, 400]


def test_a_graph_asks_for_its_values(client, board, tank, store):
    import asyncio

    temperature = tank.measurements[0]
    now = datetime.now(UTC)
    points = [Point(temperature.id, now - timedelta(seconds=20 * n + 5), 20.0 + n) for n in range(30)]
    asyncio.run(store.write(points))
    widget = client.boards.add_widget(
        board.id, "graph", "Climate", {"lines": [chosen(temperature)], "slider": True, "length": 1}
    )
    page = client.get(f"/dashboards/{board.id}")
    assert "echarts.min.js" in page.text and f'data-graph="/dashboards/widgets/{widget.id}/values"' in page.text
    path = f"/dashboards/widgets/{widget.id}/values"
    found = client.get(path).json()
    assert len(found["lines"][0]["points"]) == 30 and found["look"]["slider"] is True and found["look"]["span"] == 3600
    assert found["to"] - found["from"] == 3600 * 1000
    # For as long as was chosen for the whole page, and a part of the time
    assert len(client.get(path, params={"span": 100}).json()["lines"][0]["points"]) == 5
    part = {"start": now.timestamp() - 300, "end": now.timestamp() - 200}
    assert len(client.get(path, params=part).json()["lines"][0]["points"]) == 5
    for wrong in ({"start": "nan"}, {"end": "1e300"}, {"start": 10, "end": 5}, {"span": -4}):
        refused = client.get(path, params=wrong)
        assert refused.status_code == 400 and "problem" in refused.json(), wrong

    async def down(*args, **more):
        raise StoreError("no answer")

    store.range = store.aggregate = down
    failed = client.get(path)
    assert failed.status_code == 503 and failed.json()["problem"] == "InfluxDB didn't give the values."


def test_a_widget_whose_device_is_gone_asks_for_another(client, board, tank):
    client.boards.add_widget(board.id, "measurement", "", {"values": [chosen(tank.measurements[0])]})
    graph = client.boards.add_widget(board.id, "graph", "", {"lines": [chosen(tank.measurements[0])]})
    client.devices.delete(tank.id, clear_uses=True)
    page = client.get(f"/dashboards/{board.id}")
    assert (
        page.status_code == 200
        and page.text.count("1 measurement isn&#39;t there any more")
        + page.text.count("1 measurement isn't there any more")
        == 2
    )
    assert client.get(f"/dashboards/widgets/{graph.id}/values").json()["missing"] == 1
    assert client.get(f"/dashboards/widgets/{graph.id}").status_code == 200


def test_text_is_shown_as_it_was_typed(client, board):
    client.boards.add_widget(board.id, "text", "", {"text": "<b>Open</b>\nat eight", "align": "center"})
    page = client.get(f"/dashboards/{board.id}").text
    assert "&lt;b&gt;Open&lt;/b&gt;\nat eight</div>" in page and "at-center up-middle" in page
    # One without text is room between others, and only while editing says what it is
    client.boards.add_widget(board.id, "text", "", {"text": "", "height": "top"})
    page = client.get(f"/dashboards/{board.id}").text
    assert "up-top" in page and "Empty text" not in page
    assert "Empty text" in client.get(f"/dashboards/{board.id}?edit=1").text


def test_a_role_that_may_only_look_changes_nothing(client, board, tank):
    widget = client.boards.add_widget(board.id, "measurement", "", {"values": [chosen(tank.measurements[0])]})
    as_role(client, "kiosk")
    assert client.get("/").headers["location"] == f"/dashboards/{board.id}"
    page = client.get(f"/dashboards/{board.id}")
    assert page.status_code == 200 and "?edit=1" not in page.text and "/manage" not in page.text
    assert client.get(f"/dashboards/widgets/{widget.id}/part").status_code == 200
    for path in (f"/{board.id}?edit=1", "/manage", f"/{board.id}/add", f"/{board.id}/delete", f"/widgets/{widget.id}"):
        assert client.get("/dashboards" + path).status_code == 403, path
    for path in (
        "/new", f"/{board.id}/rename", f"/{board.id}/copy",
        f"/{board.id}/move", f"/{board.id}/delete",
        f"/{board.id}/rows", f"/{board.id}/add", f"/{board.id}/restore", f"/widgets/{widget.id}",
        f"/widgets/{widget.id}/form",
        f"/widgets/{widget.id}/copy", f"/widgets/{widget.id}/remove",
    ):  # fmt: skip
        assert send(client, path, name="x").status_code == 403, path
    assert (
        client.post(f"/dashboards/{board.id}/phone", json={}, headers={"X-CSRF-Token": client.csrf}).status_code == 403
    )
    assert (
        client.post(f"/dashboards/{board.id}/places", json={}, headers={"X-CSRF-Token": client.csrf}).status_code == 403
    )
    assert client.boards.get(board.id).widgets == (widget,)
    # A guest has no page of dashboards at all
    log_in(client, "kyle", "correct horse")
    as_role(client, "guest")
    assert client.get(f"/dashboards/{board.id}").status_code == 403
    assert client.get(f"/dashboards/widgets/{widget.id}/values").status_code == 403


def test_no_form_of_another_site_changes_a_dashboard(client, board):
    for path in ("/new", f"/{board.id}/delete", f"/{board.id}/copy", f"/{board.id}/add"):
        assert client.post("/dashboards" + path, data={"name": "x", "kind": "text"}).status_code == 403
    assert client.boards.all() == [client.boards.get(board.id)]


def test_a_role_that_may_change_settings_but_not_look(client, board, tank, database):
    """No built-in role is like that. Its graphs would be refused, on a page that opens."""
    client.boards.add_widget(board.id, "graph", "", {"lines": [chosen(tank.measurements[0])]})
    with database.write() as session:
        role = Role(name="Odd", permissions=[RolePermission(permission="edit_settings")])
        session.add(role)
        session.flush()
        role_id = role.id
    client.users.add("odd", "another password", role_id)
    log_in(client, "odd", "another password")
    for path in ("", "/manage", f"/{board.id}", f"/{board.id}?edit=1"):
        assert client.get("/dashboards" + path).status_code == 403, path
    assert send(client, "/new", name="More").status_code == 403


def test_a_guest_isnt_told_which_dashboards_there_are(client, board):
    as_role(client, "guest")
    page = client.get("/account").text
    assert "Your account" in page and "Cellar" not in page and "After login" not in page


def test_the_page_of_a_rescaled_measurement_says_what_is_emptied(client, board, tank):
    one = tank.measurements[0]
    path = f"/inputs/{tank.id}/measurements/{one.id}/rescale"
    assert "these are emptied" not in client.get(path).text
    client.boards.add_widget(board.id, "graph", "Level", {"lines": [chosen(one, axis_min=1)]})
    page = text(client.get(path))
    assert "these are emptied" in page and "Level (dashboard Cellar &amp; co)" in page


STEPS = [
    {"name": "Mash in", "length": 0, "value": 66, "ends": "user"},
    {
        "name": "Mash",
        "length": 3600,
        "value": 66,
        "tasks": [
            {"text": "Stir <it>", "after": 0, "of": "begin"},
            {"text": "Check the pH", "after": 900, "of": "begin"},
        ],
    },
    {"name": "Boil", "length": 1800, "value": 98, "tasks": [{"text": "Hops", "after": 600, "of": "end"}]},
]


@pytest.fixture
def brew(client, database, daemon):
    """A program that runs, its three widgets on a dashboard, and a way to put it somewhere."""
    methods = client.methods = MethodService(database, client.registry)
    made = methods.set_rows(methods.add("program", "Brew", {"kind": "temperature", "unit": "celsius"}).id, STEPS)
    run = client.devices.add("function", "run_program", name="Brewing <1>")
    run = client.devices.update(run.id, options={"program": {"method": made.id}}, enabled=True)
    program, _ = methods.built(made.id)

    class Brew:
        device, method, tasks = run, made, [task.id for step in program.steps for task in step.tasks]

        def put(self, step, seconds=0, **more):
            """In a step since so many seconds, as the daemon keeps it."""
            began = datetime.now(UTC) - timedelta(seconds=seconds)
            record = calc.begin(began)
            for _ in range(step):
                record = calc.next_step(program, record, began).record
            kept = {"method": made.id, "start": began.isoformat(), "record": record.plain()}
            daemon.kept_runs[run.id] = kept | more
            daemon.states[run.id] = RUNNING

    return Brew()


def seen(page):
    """What a page says, as it's read."""
    return re.sub(r"\s+([,.:])", r"\1", html.unescape(text(page)))


def widgets_of(client, board, device, **options):
    return {
        kind: client.boards.add_widget(board.id, kind, "", {"device": {"device": device.id}} | options.get(kind, {}))
        for kind in ("program", "steps", "to_do")
    }


def test_a_program_that_runs_has_its_widgets(client, board, brew, daemon):
    made = widgets_of(client, board, brew.device)
    brew.put(1, 60)
    page = client.get(f"/dashboards/{board.id}").text
    assert "echarts.min.js" in page and f'data-graph="/dashboards/widgets/{made["program"].id}/values"' in page
    # Only a graph follows how far back the whole page looks
    assert "Graphs show" not in page
    part = {kind: client.get(f"/dashboards/widgets/{one.id}/part") for kind, one in made.items()}
    said = seen(part["program"])
    assert "Mash, 66 °C" in said and "59 min left" in said and "Then: Boil" in said and "in 1 h 29 min" in said
    assert "Freeze" in said and "Resume" not in said and "+ 5 min" in said and "End this step now?" in said
    listed = seen(part["steps"])
    assert "Mash in (over)" in listed and "59 min left" in listed and "30 min" in listed
    assert part["steps"].text.count("aria-current") == 1
    # The buttons say which step they were pressed in, and "Done" which round
    assert part["program"].text.count('name="option.step" value="2"') == 2
    assert 'name="option.round" value="1"' in part["to_do"].text
    to_do = seen(part["to_do"])
    assert "Stir <it>" in to_do and "Now, in Mash" in to_do and "in 14 min" in to_do and "Hops Boil" in to_do
    # One that waits for "Next step" isn't asked whether it's sure
    brew.put(0, 60)
    said = seen(client.get(f"/dashboards/widgets/{made['program'].id}/part"))
    assert 'Waits for "Next step"' in said and "End this step now?" not in said and "at the earliest" in said


def test_a_gauge_marks_what_the_program_says(client, board, brew, tank, daemon):  # noqa: F811
    by = chosen(tank.measurements[0])
    gauge = client.boards.add_widget(board.id, "gauge", "", by | {"setpoint_of": {"device": brew.device.id}})
    at = f"/dashboards/widgets/{gauge.id}/part"
    brew.put(1, 60)
    # Not before the run knows that this measurement is its value's
    assert "g-mark" not in client.get(at).text
    options = client.devices.get(brew.device.id).options
    client.devices.update(brew.device.id, options=options | by)
    assert "g-mark" in client.get(at).text and "Setpoint 66 °C" in seen(client.get(at))


def test_what_it_waits_for_is_said_once(client, board, brew):
    made = widgets_of(client, board, brew.device)
    quiet = client.boards.add_widget(board.id, "steps", "", {"device": {"device": brew.device.id}, "show_why": False})
    brew.put(0, 60)
    loud, calm = (seen(client.get(f"/dashboards/widgets/{one.id}/part")) for one in (made["steps"], quiet))
    assert "aits for" in loud and "aits for" not in calm and "Mash in" in calm


# The step a button of the Program widget was pressed in
HERE = {"shown.step": "1", "option.step": "2", "shown.round": "1", "option.round": "1"}


def test_the_buttons_of_a_program_give_its_commands(client, board, brew, daemon):
    made = widgets_of(client, board, brew.device)
    brew.put(1, 60)
    at = f"/widgets/{made['program'].id}/command"
    for command, fields in (
        ("freeze", {}), ("resume", {"sure": "1"}),
        ("next_step", {"sure": "1", **HERE}), ("previous_step", {"sure": "1", **HERE}),
        ("more_time", {"shown.minutes": "1", "option.minutes": "5"}),
    ):  # fmt: skip
        assert send(client, f"{at}/{command}", **fields).status_code in (200, 303), command
    assert send(client, f"/widgets/{made['to_do'].id}/command/done", **tick(brew.tasks[0])).status_code in (200, 303)
    assert [(one[2], one[3]) for one in daemon.asked_for] == [
        ("freeze", {}),
        ("resume", {}),
        ("next_step", {"step": 2, "round": 1}),
        ("previous_step", {"step": 2, "round": 1}),
        ("more_time", {"minutes": 5}),
        ("done", {"task": brew.tasks[0], "round": 3}),
    ]
    # Each kind only has its own
    for kind, command in (("program", "done"), ("program", "start_over"), ("to_do", "freeze"), ("steps", "done")):
        assert send(client, f"/widgets/{made[kind].id}/command/{command}").status_code == 404, (kind, command)
    # What it's refused with is said in the widget
    daemon.refuse = DaemonRefused("There's nothing to do now")
    said = client.post(
        f"/dashboards/widgets/{made['to_do'].id}/command/done",
        data={"csrf": client.csrf, **tick("x")},
        headers={"HX-Request": "true"},
    )
    assert "There's nothing to do now" in seen(said)


def test_a_program_is_stopped_and_says_what_comes_on(client, board, brew, daemon):
    made = widgets_of(client, board, brew.device)
    brew.put(1, 60)
    at, part = f"/widgets/{made['program'].id}", f"/dashboards/widgets/{made['program'].id}/part"
    assert "Stop" in seen(client.get(part)) and send(client, f"{at}/command/stop").status_code in (200, 303)
    assert daemon.asked_for[-1][2] == "stop"
    program, _ = client.methods.built(brew.method.id)
    kept = daemon.kept_runs[brew.device.id]
    record = calc.stop(program, calc.Record.from_plain(kept["record"]), datetime.now(UTC)).record
    daemon.kept_runs[brew.device.id] = kept | {"record": record.plain()}
    said = seen(client.get(part))
    assert "Stands since it was stopped" in said and "It goes on with Mash: 66 °C. 59 min left. Yes, go on" in said
    assert "Freeze" not in said and "Stop" not in said and "Set a value" not in said


def test_a_value_is_set_for_the_step(client, board, brew, daemon):
    made = widgets_of(client, board, brew.device)
    client.methods.change(brew.method.id, settings={"unit": "fahrenheit"})
    brew.put(1, 60)
    at, part = f"/widgets/{made['program'].id}/set", f"/dashboards/widgets/{made['program'].id}/part"
    assert 'name="number." value="150.8"' in client.get(part).text
    assert f'name="method" value="{brew.method.id}"' in client.get(part).text
    form = {"method": brew.method.id, "step": "2", "round": "1", "was.": "150.8", "symbol.": "°F", "for": "300"}
    assert send(client, at, **form, **{"set": "number:", "number.": "158"}).status_code in (200, 303)
    what = {"value": "", "how": "number", "number": pytest.approx(70), "step": 2, "round": 1, "seconds": 300.0}
    assert daemon.asked_for[-1][1:4] == (brew.device.id, "set_value", what)
    # Enter in a field, without a time
    send(client, at, **(form | {"set": "number", "number.": "167", "for": ""}))
    assert daemon.asked_for[-1][3]["number"] == pytest.approx(75) and "seconds" not in daemon.asked_for[-1][3]
    send(client, at, **form, set="nothing:")
    assert daemon.asked_for[-1][3]["how"] == "nothing"
    send(client, at, **form, set="program:")
    assert daemon.asked_for[-1][3] == {"value": "", "how": "program", "step": 2, "round": 1}
    asked = len(daemon.asked_for)
    headers = {"HX-Request": "true"}
    for wrong, why in (
        ({"set": "number", "number.": "150.8"}, "No other number was typed"),
        ({"set": "number:", "number.": "hot"}, "The value needs a number"),
        ({"set": "number:", "number.": "70", "symbol.": "°C"}, "It's shown in another unit now"),
        ({"set": "on:pump"}, "The program was changed meanwhile"),
        ({"set": "explode:"}, "The program was changed meanwhile"),
        ({"set": "nothing:", "method": "another"}, "Another program was begun meanwhile"),
    ):
        answer = client.post(f"/dashboards{at}", data={"csrf": client.csrf, **form, **wrong}, headers=headers)
        assert why in seen(answer), wrong
    assert len(daemon.asked_for) == asked
    client.boards.update_widget(made["program"].id, options=made["program"].options | {"set_values": False})
    assert "Set a value" not in seen(client.get(part)) and send(client, at, **form, set="nothing:").status_code == 404


def test_another_program_is_picked_there(client, board, brew, daemon):
    made = widgets_of(client, board, brew.device)
    clean = client.methods.copy(brew.method.id, "Clean")
    client.methods.add("program", "Without steps", {"kind": "temperature"})
    client.methods.add("schedule", "Days", {"cycle": "day"})
    brew.put(1, 60)
    at, part = f"/widgets/{made['program'].id}/begin", f"/dashboards/widgets/{made['program'].id}/part"
    page = client.get(part)
    assert "Brew ends, with what its Actions switched" in seen(page) and "Choose a program" in seen(page)
    listed = page.text[page.text.index('name="program"') :]
    assert "Clean" in listed and "Days" not in listed and "Without steps" not in listed
    assert send(client, at, program=clean.id).status_code in (200, 303)
    assert daemon.asked_for[-1][1:4] == (brew.device.id, "begin", {"program": {"method": clean.id}})
    # One that isn't active is activated with it
    dated = {**client.devices.get(brew.device.id).options, "starts_on": "2026-01-01"}
    client.devices.update(brew.device.id, options=dated, enabled=False)
    assert "Pick a program" in seen(client.get(part)) and "Begin" in seen(client.get(part))
    daemon.reloaded.clear()
    assert send(client, at, program=clean.id).status_code in (200, 303)
    device = client.devices.get(brew.device.id)
    assert device.enabled and device.options["program"] == {"method": clean.id} and daemon.reloaded == [device.id]
    assert not device.options["starts_on"], "it begins now, and not at the day it would be at since that date"
    headers = {"HX-Request": "true"}
    answer = client.post(f"/dashboards{at}", data={"csrf": client.csrf, "program": ""}, headers=headers)
    assert "Choose a program first" in seen(answer)
    client.devices.update(brew.device.id, enabled=False)
    answer = client.post(f"/dashboards{at}", data={"csrf": client.csrf, "program": "x"}, headers=headers)
    assert "Not begun" in seen(answer) and not client.devices.get(brew.device.id).enabled
    as_role(client, "kiosk")
    assert send(client, at, program=clean.id).status_code == 403


def tick(task):
    return {"shown.task": "1", "option.task": task, "shown.round": "1", "option.round": "3"}


def test_what_was_missed_stays_until_the_program_is_over(client, board, brew):
    made = widgets_of(client, board, brew.device)
    missed = [{"task": brew.tasks[0], "text": "Stir <it>", "number": 2, "name": "Mash"}]
    brew.put(2, 60, missed=missed)
    path = f"/dashboards/widgets/{made['to_do'].id}/part"
    assert (
        "Not done in step 2, Mash" in seen(client.get(path)) and "Nothing to do right now" not in client.get(path).text
    )
    brew.put(2, 7200, missed=missed)
    said = seen(client.get(path))
    assert "Finished" in said and "Not done" not in said and "Nothing to do" not in said


def test_a_program_widget_shows_only_what_was_chosen(client, board, brew):
    off = {
        "program": {"show_step": False, "show_next": False, "controls": False},
        "steps": {"show_value": False, "show_length": False, "show_over": False},
        "to_do": {"controls": False, "show_later": False},
    }
    made = widgets_of(client, board, brew.device, **off)
    brew.put(1, 60)
    part = {kind: client.get(f"/dashboards/widgets/{one.id}/part") for kind, one in made.items()}
    assert "Then:" not in seen(part["program"]) and "<form" not in part["program"].text
    assert "Mash in" not in seen(part["steps"]) and "°C" not in seen(part["steps"]) and "Boil" in seen(part["steps"])
    assert "Stir" in seen(part["to_do"]) and "<form" not in part["to_do"].text and "Hops" not in seen(part["to_do"])


def test_a_program_that_isnt_active_can_be_activated_there(client, board, brew):
    made = widgets_of(client, board, brew.device)
    client.devices.update(brew.device.id, enabled=False)
    part = client.get(f"/dashboards/widgets/{made['program'].id}/part")
    assert "Inactive" in seen(part) and "Activate" in seen(part) and "Freeze" not in seen(part)
    assert send(client, f"/widgets/{made['program'].id}/active", active="on").status_code in (200, 303)
    assert client.devices.get(brew.device.id).enabled
    assert send(client, f"/widgets/{made['steps'].id}/active", active="off").status_code == 404


def test_a_program_is_drawn_with_what_is_to_come(client, board, brew, daemon, store):
    made = widgets_of(client, board, brew.device)
    brew.put(1, 60)
    path = f"/dashboards/widgets/{made['program'].id}/values"
    found = client.get(path).json()
    assert [step["name"] for step in found["steps"]] == ["Mash", "Boil"] and found["steps"][0]["now"]
    assert [task["text"] for task in found["tasks"]] == ["Check the pH", "Hops"] and found["note"] == ""
    assert found["lines"][0]["points"][-1][1] == 98 and found["look"]["legend"] is True
    part = {"start": datetime.now(UTC).timestamp(), "end": datetime.now(UTC).timestamp() + 600}
    assert [step["name"] for step in client.get(path, params=part).json()["steps"]] == ["Mash"]
    assert client.get(path, params={"start": 10, "end": 5}).status_code == 400

    # Its Function is gone: said, not drawn
    client.devices.update(brew.device.id, enabled=False)
    client.devices.delete(brew.device.id, clear_uses=True)
    assert client.get(path).status_code == 409
    assert client.get(f"/dashboards/{board.id}").status_code == 200


def test_a_role_that_may_only_look_has_no_buttons_of_a_program(client, board, brew):
    made = widgets_of(client, board, brew.device)
    brew.put(1, 60)
    as_role(client, "kiosk")
    for one in made.values():
        page = client.get(f"/dashboards/widgets/{one.id}/part")
        assert page.status_code == 200 and "<form" not in page.text and "Mash" in page.text
    assert send(client, f"/widgets/{made['program'].id}/command/freeze").status_code == 403
    assert send(client, f"/widgets/{made['to_do'].id}/command/done", **tick("x")).status_code == 403
