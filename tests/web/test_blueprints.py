"""The pages for Blueprints: its questions, looking it over and trying it, adding it, and taking it away."""

import html
import re

import pytest

from mycodo.config import Config
from mycodo.db import Permission
from mycodo.registry import Registry
from mycodo.registry.blueprints import Blueprints, read
from mycodo.services import DashboardService, DeviceService, UserService
from mycodo.web import blueprints as blueprint_pages
from mycodo.web.app import create_app
from mycodo.web.daemon import DaemonDown, DaemonRefused

from ..conftest import NOTIFY, REGULATOR, RELAYS, SENSOR
from ..services.test_setups import BREWING
from .conftest import Browser
from .test_devices import QUICK, as_role, custom_role, log_in
from .test_devices import Daemon as Plain

HTMX = {"HX-Request": "true"}


class Daemon(Plain):
    """``works`` is what trying an Input comes to, by its module, and ``tried`` what was tried."""

    def __init__(self):
        super().__init__()
        self.works, self.tried, self.finding = {}, [], []
        self.switched = []

    async def switch(self, channel_id, state=None, amount=None, duration=None, by=""):
        if not self.up:
            raise DaemonDown
        self.switched.append((channel_id, {"state": state, "amount": amount, "duration": duration, "by": by}))
        return {}

    async def try_input(self, module, options):
        if not self.up:
            raise DaemonDown
        self.tried.append((module, dict(options)))
        found = self.works.get(module, {"works": True, "said": "", "values": [
            {"channel": 0, "kind": "temperature", "name": "", "unit": "celsius", "value": 21.52}]})  # fmt: skip
        if isinstance(found, Exception):
            raise found
        return found

    async def find(self, kind, module, option):
        if not self.up:
            raise DaemonDown
        if isinstance(self.finding, Exception):
            raise self.finding
        return self.finding


@pytest.fixture
def daemon():
    return Daemon()


@pytest.fixture
def client(database, daemon, tmp_path, write_module):
    registry = Registry.with_builtin()
    for name, code in (("sensor", SENSOR), ("relays", RELAYS), ("regulator", REGULATOR), ("switch", NOTIFY)):
        registry.add_file(write_module(code, f"{name}.py"))
    assert registry.problems == {}
    blueprints = Blueprints.with_builtin()
    blueprints._add(read(f"BLUEPRINT = {BREWING!r}", "brewing.py"), "brewing.py")
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    app = create_app(
        config, database=database, daemon=daemon, hasher=QUICK, registry=registry, blueprints=blueprints
    )  # fmt: skip
    client = Browser(app)
    client.users = UserService(database, hasher=QUICK)
    client.devices, client.boards = DeviceService(database, registry), DashboardService(database, registry)
    client.registry, client.blueprints = registry, blueprints
    client.users.create_first_admin("kyle", "correct horse")
    log_in(client, "kyle", "correct horse")
    yield client
    client.close()


def begin(client, blueprint):
    """Its setup's address, with its questions open."""
    begun = client.post(f"/blueprints/{blueprint}/begin", data={"csrf": client.csrf})
    assert begun.status_code == 303 and begun.headers["location"].endswith("/questions")
    return begun.headers["location"].removesuffix("/questions")


def send(client, address, headers=None, **form):
    return client.post(address, data={"csrf": client.csrf} | form, headers=headers or {})


def answers(**changes):
    """The answers for Brewing as a browser sends them: a new sensor and a new relay."""
    form = {
        "name": "Saturday",
        "parts_shown": "1",
        "part": ["boil"],
        "shown.probe": "1",
        "option.probe": "new:test_sensor:0",
        "shown.city": "1",
        "option.city": "Lier",
        "shown.often": "1",
        "option.often": "",
        "shown.alarm": "1",
        "shown.heater": "1",
        "option.heater": "new:test_relays:0",
    }
    return form | changes


def reviewed(client):
    at = begin(client, "brewing")
    sent = send(client, f"{at}/questions", **answers())
    assert (sent.status_code, sent.headers["location"]) == (303, f"{at}/review")
    return at


def settle(client, at):
    """What the new sensor and the one that comes with Brewing can't do without."""
    options = {"shown.i2c": "1", "option.i2c.bus": "1", "option.i2c.address": "0x76"}
    more = {"shown.city": "1", "option.city": "Lier"}
    saved = send(client, f"{at}/devices/probe", name="Kettle probe", **options, **more)
    assert saved.status_code == 303, re.findall(r'class="error"[^>]*>([^<]+)', saved.text)


def test_the_system_is_measured_from_the_first_day(client, daemon):
    """From an empty Overview to a dashboard."""
    assert (
        'href="/blueprints"' in client.get("/devices").text and 'href="/blueprints"' in client.get("/dashboards").text
    )
    page = client.get("/blueprints").text
    assert "System Measurements" in page and "Set up with one" not in page
    at = begin(client, "system_measurements")
    assert "Not added yet" in client.get("/blueprints").text
    assert "Measure every" in client.get(f"{at}/questions").text
    wrong = send(client, f"{at}/questions", name="This Pi", **{"shown.every": "1", "option.every": "often"})
    assert wrong.status_code == 400 and 'value="often"' in wrong.text and 'role="alert"' in wrong.text
    sent = send(client, f"{at}/questions", name="This Pi", **{"shown.every": "1", "option.every": "20"})
    assert sent.headers["location"] == f"{at}/review"
    review = client.get(f"{at}/review").text
    assert "Fan speed" in review and "Dashboard: This Pi" in review and review.count("<rect") > 5
    assert client.devices.all() == [] and client.boards.all() == []
    added = send(client, f"{at}/add")
    assert (added.status_code, added.headers["location"]) == (303, f"{at}?added=1")
    listed = client.devices.all()
    assert len(listed) == 7 and not any(one.enabled for one in listed)
    assert all(one.period == 20 for one in listed if one.module != "raspberry_pi_power")
    page = client.get(f"{at}?added=1").text
    assert (
        "What was added isn't active yet" in html.unescape(page)
        and f'href="/dashboards/{client.boards.all()[0].id}"' in page
    )
    active = send(client, f"{at}/activate")
    assert active.headers["location"] == f"{at}?active=1"
    assert all(one.enabled for one in client.devices.all()) and len(daemon.reloaded) == 7
    page = client.get(at).text
    # The page follows its devices live
    assert "Activate all" not in page and f'hx-get="{at}/state"' in page and " data-live>" in page
    daemon.states[client.devices.all()[0].id] = {"state": "error", "message": "It has no sensor"}
    part = client.get(f"{at}/state", headers=HTMX).text
    assert "It has no sensor" in part and "<html" not in part and part.count("<tr>") == 7
    # What it added stands on the page before it goes
    asked = client.get(f"{at}/remove").text
    assert "Delete This Pi?" in asked and "CPU temperature" in asked and "(Dashboard)" in asked
    assert send(client, f"{at}/remove").headers["location"] == "/blueprints"
    assert client.devices.all() == [] and client.boards.all() == [] and len(daemon.reloaded) == 14
    assert client.get(at).status_code == 404


def test_questions_for_equipment_offer_whats_there_and_whats_new(client):
    there = client.devices.add("input", "test_sensor", name="Old probe")
    at = begin(client, "brewing")
    page = client.get(f"{at}/questions").text
    offered = re.search(r'name="option.probe".*?</select>', page, re.S).group(0)
    assert f'value="{there.measurements[0].id}"' in offered and '<optgroup label="Add a new one">' in offered
    assert 'value="new:test_sensor:0"' in offered and "new:system_temperature:0" in offered
    # Of what's asked for only: no humidity, no uptime
    assert there.measurements[1].id not in offered and "new:test_sensor:1" not in offered
    assert "new:system_uptime" not in offered
    heater = re.search(r'name="option.heater".*?</select>', page, re.S).group(0)
    assert 'value="new:test_relays:0"' in heater and "test_sensor" not in heater
    empty = send(client, f"{at}/questions", **answers(**{"option.probe": "", "option.heater": ""}))
    assert empty.status_code == 400 and empty.text.count("This needs an answer") == 2
    none = send(client, f"{at}/questions", **answers(part=[]))
    assert none.status_code == 400 and "Choose at least one of its parts" in none.text
    kept = send(client, f"{at}/questions", **answers(**{"option.probe": there.measurements[0].id}))
    assert kept.status_code == 303
    assert re.search(rf'value="{there.measurements[0].id}" selected', client.get(f"{at}/questions").text)
    assert "Temperature" not in re.findall(r"<b>([^<]+)</b>", client.get(f"{at}/review").text)


def test_the_questions_follow_the_parts_that_are_ticked(client):
    at = begin(client, "brewing")
    drawn = send(client, f"{at}/questions/form", HTMX, **answers(part=["ferment"]))
    assert drawn.status_code == 200 and "<html" not in drawn.text
    assert 'name="option.probe"' in drawn.text and 'name="option.heater"' not in drawn.text
    assert re.search(r'value="new:test_sensor:0" selected', drawn.text)
    again = send(client, f"{at}/questions/form", HTMX, **answers(part=["boil", "ferment"]))
    # What was answered before the part was left out is still there
    assert 'name="option.heater"' in again.text


def test_looking_it_over(client, daemon):
    at = reviewed(client)
    page = client.get(f"{at}/review").text
    assert "Boil control" in page and "Dashboard: Saturday" in page and "Try the Inputs" in page
    # The sensor's bus isn't known, so nothing can be added
    assert re.search(r"<button[^>]*disabled>Add all of it", page) or "Set first" in page
    settle(client, at)
    page = client.get(f"{at}/review").text
    assert "Kettle probe" in page
    left = send(client, f"{at}/take", HTMX, device="air", take="leave_out")
    assert left.status_code == 200 and "<html" not in left.text and 'class="left-out"' in left.text
    assert send(client, f"{at}/take", device="air", take="add").headers["location"] == f"{at}/review"
    assert send(client, f"{at}/take", device="air", take="both").status_code == 400
    # One like it that's there can be used
    there = client.devices.add("input", "test_sensor", name="Old probe", options={"city": "Ghent"})
    assert f'value="use:{there.id}"' in client.get(f"{at}/review").text
    used = send(client, f"{at}/take", HTMX, device="air", take=f"use:{there.id}").text
    assert f'href="/inputs/{there.id}"' in used and "The one you have is used" in used


def test_trying_is_asked_for_and_kept(client, daemon):
    at = reviewed(client)
    settle(client, at)
    client.get(f"{at}/review")
    assert daemon.tried == []
    # With a script: the page asks for one after the other
    begun = send(client, f"{at}/try", HTMX, begin="1", device=["probe", "air"]).text
    assert daemon.tried == [] and "Trying…" in begun and "Tried next" in begun and 'hx-trigger="load"' in begun
    daemon.works["test_sensor"] = {"works": False, "said": "Nothing answers at 0x76", "values": []}
    first = send(client, f"{at}/try", HTMX, device=["probe", "air"]).text
    assert [module for module, _ in daemon.tried] == ["test_sensor"] and "Nothing answers at 0x76" in first
    assert daemon.tried[0][1]["i2c"]["address"] == "0x76" and daemon.tried[0][1]["city"] == "Lier"
    del daemon.works["test_sensor"]
    last = send(client, f"{at}/try", HTMX, device=["air"]).text
    assert "Trying…" not in last and "Works" in last and "21.5" in last and "Leave out what doesn" not in last
    # A setting that's changed makes it untried
    settled = send(client, f"{at}/devices/probe", name="Kettle probe", **{
        "shown.i2c": "1", "option.i2c.bus": "1", "option.i2c.address": "0x77"})  # fmt: skip
    assert settled.status_code == 303 and "Nothing answers" not in client.get(f"{at}/review").text
    # Without a script all are tried before the page comes back
    daemon.tried.clear()
    assert send(client, f"{at}/try", device=["probe", "air"], begin="1").status_code == 303
    assert len(daemon.tried) == 2
    # Something else can't be tried by its name, and what the daemon says is shown
    send(client, f"{at}/try", device=["control", "relays", "nothing"])
    assert len(daemon.tried) == 2
    daemon.works["test_sensor"] = DaemonRefused("Another one is being tried")
    assert "Another one is being tried" in send(client, f"{at}/try", HTMX, device="air").text
    daemon.up = False
    assert "daemon isn&#39;t running" in send(client, f"{at}/try", HTMX, device="air").text
    assert client.devices.all() == []


def test_what_doesnt_work_is_left_out_together(client, daemon):
    at = begin(client, "system_measurements")
    send(client, f"{at}/questions", name="This Pi", **{"shown.every": "1", "option.every": ""})
    for module in ("fan_speed", "raspberry_pi_power"):
        daemon.works[module] = {"works": False, "said": "There's none here", "values": []}
    send(client, f"{at}/try", begin="1", device=["heat", "fan", "power"])
    page = client.get(f"{at}/review").text
    assert page.count("There&#39;s none here") == 2 and "Leave out what doesn" in page
    send(client, f"{at}/take", take="leave_out", device=["fan", "power"])
    assert send(client, f"{at}/add").status_code == 303
    assert {one.module for one in client.devices.all()}.isdisjoint({"fan_speed", "raspberry_pi_power"})


def test_the_settings_of_one_before_its_there(client, daemon):
    at = reviewed(client)
    page = client.get(f"{at}/devices/control").text
    # What it's to use isn't there yet either, and can be chosen by what it's called here
    assert '<optgroup label="Added with it">' in page
    assert re.search(r'value="@probe\.0(:temperature)?" selected', page), page
    assert re.search(r'value="@heater\.0" selected', page)
    drawn = send(client, f"{at}/devices/probe/form", HTMX, **{"shown.city": "1", "option.city": "Gent"})
    assert drawn.status_code == 200 and 'value="Gent"' in drawn.text and "<html" not in drawn.text
    assert 'value="Gent"' not in client.get(f"{at}/devices/probe").text
    wrong = send(client, f"{at}/devices/probe", name="Probe", **{"shown.offset": "1", "option.offset": "50"})
    assert wrong.status_code == 400 and 'value="50"' in wrong.text and 'class="field invalid"' in wrong.text
    daemon.answers = {"found": ["0x76"]}
    seen = send(client, f"{at}/devices/probe/bus/i2c", **{
        "shown.i2c": "1", "option.i2c.bus": "1", "option.i2c.address": "0x76"})  # fmt: skip
    assert "Something answers at 0x76 on bus 1" in seen.text and daemon.asked == (1, None)
    assert send(client, f"{at}/devices/probe/bus/city").status_code == 404
    # What isn't planned has no settings
    assert client.get(f"{at}/devices/nothing").status_code == 303


def test_all_of_it_or_nothing(client, daemon):
    at = reviewed(client)
    send(client, f"{at}/devices/probe", name="Probe", **{"shown.offset": "1", "option.offset": "50"})
    refused = send(client, f"{at}/add")
    assert refused.status_code == 400 and "Nothing was added" in refused.text
    assert client.devices.all() == [] and client.boards.all() == []
    send(client, f"{at}/devices/probe", name="Kettle probe", **{"shown.offset": "1", "option.offset": "0"})
    settle(client, at)
    assert send(client, f"{at}/add").status_code == 303
    assert {one.name for one in client.devices.all()} >= {"Kettle probe", "Air", "Relays", "Boil control"}
    # Added once: the pages for before lead to it
    for page in ("questions", "review", "devices/probe"):
        assert client.get(f"{at}/{page}").headers["location"] == at
    for page in ("questions", "take", "try", "add", "devices/probe", "devices/probe/form"):
        assert send(client, f"{at}/{page}").headers["location"] == at
    assert send(client, f"{at}/try", HTMX).headers["HX-Redirect"] == at
    # All that can be is activated, what's switched first
    count = len(client.devices.all())
    assert send(client, f"{at}/activate").status_code == 303
    listed = {one.id: one for one in client.devices.all()}
    assert len(listed) == count and all(one.enabled for one in listed.values())
    kinds = [listed[one].kind for one in daemon.reloaded if one in listed]
    assert kinds.index("function") > max(place for place, kind in enumerate(kinds) if kind != "function")


def test_a_part_later_and_a_part_away(client, daemon):
    at = reviewed(client)
    settle(client, at)
    send(client, f"{at}/add")
    page = client.get(at).text
    assert "More of it" in page and "Ferment" in page
    assert send(client, f"{at}/more").status_code == 400
    assert send(client, f"{at}/more", part="ferment").headers["location"] == f"{at}/questions"
    # What's asked for all parts was answered
    page = client.get(f"{at}/questions").text
    assert 'name="option.probe"' not in page and "What it adds is listed in a group" not in page
    assert send(client, f"{at}/questions", parts_shown="1", part="ferment").status_code == 303
    assert "There already" in client.get(f"{at}/review").text
    assert send(client, f"{at}/add").status_code == 303
    assert [one.name for one in client.boards.all()] == ["Saturday: Boil", "Saturday: Fermenter"]
    asked = client.get(f"{at}/remove?part=ferment").text
    assert "Delete Ferment of Saturday?" in asked and "Fermenter" in asked
    assert send(client, f"{at}/remove", part="ferment").headers["location"] == at
    assert [one.name for one in client.boards.all()] == ["Saturday: Boil"]


def test_what_else_uses_it_is_asked_about(client):
    at = begin(client, "system_measurements")
    send(client, f"{at}/questions", name="This Pi", **{"shown.every": "1", "option.every": ""})
    send(client, f"{at}/add")
    heat = next(one for one in client.devices.all() if one.module == "system_temperature")
    keeps = {"measurement": {"measurement": heat.measurements[0].id}}
    mine = client.devices.add("function", "test_regulator", name="Mine", options=keeps)
    asked = client.get(f"{at}/remove").text
    assert "Mine" in asked and 'name="clear"' in asked and "empty those options" in asked
    # It began to use it after the page was shown
    refused = send(client, f"{at}/remove")
    assert refused.status_code == 409 and "Mine" in refused.text and len(client.devices.all()) == 8
    assert send(client, f"{at}/remove", clear="1").status_code == 303
    assert [one.id for one in client.devices.all()] == [mine.id]


def test_what_a_module_finds_is_listed_at_its_option(client, daemon):
    at = begin(client, "system_measurements")
    send(client, f"{at}/questions", name="This Pi", **{"shown.every": "1", "option.every": ""})
    page = client.get(f"{at}/devices/heat").text
    assert 'hx-get="/find/input/system_temperature/zone"' in page and 'list="found-zone"' in page
    daemon.finding = [{"value": "cpu-thermal", "label": "cpu-thermal, 48 °C"}]
    found = client.get("/find/input/system_temperature/zone", headers=HTMX).text
    assert '<option value="cpu-thermal">' in found and "48 °C" in found
    daemon.finding = []
    assert "None was found" in client.get("/find/input/system_temperature/zone").text
    daemon.finding = DaemonRefused("It took too long")
    assert "It took too long" in client.get("/find/input/system_temperature/zone").text
    assert client.get("/find/input/system_temperature/other").status_code == 404
    assert client.get("/find/input/nothing/zone").status_code == 404
    # And on the page of one that's there
    heat = client.devices.add("input", "system_temperature")
    assert 'hx-get="/find/input/system_temperature/zone"' in client.get(f"/inputs/{heat.id}").text


def test_who_may(client, database, daemon):
    at = reviewed(client)
    settle(client, at)
    pages = (f"{at}/questions", f"{at}/review", f"{at}/devices/probe", f"{at}/remove")
    as_role(client, "monitor")
    assert client.get("/blueprints").status_code == 200 and ">Set up<" not in client.get("/blueprints").text
    assert all(client.get(page).status_code == 403 for page in pages)
    assert client.get("/find/input/system_temperature/zone").status_code == 403
    for page in ("questions", "take", "try", "add", "forget", "activate", "more", "remove", "devices/probe"):
        assert send(client, f"{at}/{page}").status_code == 403
    assert client.post("/blueprints/brewing/begin", data={"csrf": client.csrf}).status_code == 403
    as_role(client, "kiosk")
    assert client.get("/blueprints").status_code == 403
    # One who may change settings and not run anything adds it, and tries and activates nothing
    custom_role(client, database, "Planner", Permission.VIEW_SETTINGS, Permission.EDIT_SETTINGS)
    assert "Try the Inputs" not in client.get(f"{at}/review").text
    assert send(client, f"{at}/try", device="probe").status_code == 403 and daemon.tried == []
    assert send(client, f"{at}/add").status_code == 303
    assert "Activate all" not in client.get(at).text and send(client, f"{at}/activate").status_code == 403
    # A form from elsewhere does nothing
    assert client.post(f"{at}/remove", data={"csrf": "wrong"}).status_code == 403


def test_a_draft_is_given_up(client):
    at = begin(client, "brewing")
    assert client.get(at).headers["location"] == f"{at}/questions"
    assert send(client, f"{at}/forget").headers["location"] == "/blueprints"
    assert client.get(f"{at}/questions").status_code == 404 and "Not added yet" not in client.get("/blueprints").text
    assert client.post("/blueprints/nothing/begin", data={"csrf": client.csrf}).status_code == 404


def test_a_device_that_was_there_keeps_its_period_and_stays_inactive(client, daemon):
    mine = client.devices.add("input", "system_uptime", name="Mine")
    period = f"{client.devices.get(mine.id).period:g}"
    at = begin(client, "system_measurements")
    form = {"name": "This computer", "shown.every": "1", "option.every": "10"}
    assert send(client, f"{at}/questions", **form).status_code == 303
    assert f"It keeps its own period: {period} seconds" in client.get(f"{at}/review").text
    send(client, f"{at}/add")
    assert send(client, f"{at}/activate").headers["location"] == f"{at}?active=1"
    assert [one.name for one in client.devices.all() if not one.enabled] == ["Mine"]
    page = client.get(f"{at}?active=1").text
    assert "All that was added is active" in page and "Not active, and it was there before: Mine" in page
    assert "Activate all" not in page


def test_without_a_script_a_request_doesnt_wait_for_all_of_them(client, daemon, monkeypatch):
    monkeypatch.setattr(blueprint_pages, "AT_ONCE", -1)
    at = begin(client, "system_measurements")
    send(client, f"{at}/questions", name="This computer")
    names = ["heat", "load", "memory"]
    for tried in (1, 2, 3):
        assert send(client, f"{at}/try", device=names).status_code == 303
        assert len({module for module, _ in daemon.tried}) == tried
