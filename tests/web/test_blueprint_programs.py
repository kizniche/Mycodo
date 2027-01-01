"""The pages and the API for a Blueprint that adds a program."""

import html
import re

import pytest

from mycodo.db import Channel, Device, Permission
from mycodo.registry.blueprints import Blueprints
from mycodo.services import DashboardService, MethodService
from mycodo.services.notifications import NotificationService
from mycodo.services.setups import SetupService

from ..services.test_setup_programs import DRYING
from .test_api import Api
from .test_blueprints import HTMX, begin, client, daemon, send  # noqa: F401
from .test_devices import custom_role
from .test_methods import fields


@pytest.fixture
def heater(client, tmp_path):  # noqa: F811
    client.blueprints._own = tmp_path / "blueprints"
    client.blueprints.save(f"BLUEPRINT = {DRYING!r}")
    return client.devices.add("output", "linked_outputs", name="Heater").channels[0].id


@pytest.fixture
def api(client):  # noqa: F811
    admin = next(one for one in client.users.all() if one.name == "kyle")
    return Api(client, client.users.add_api_key(admin.id, "tests")[0])


def plain(page):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page.text)))


def reviewed(client, heater):  # noqa: F811
    at = begin(client, "drying")
    form = {"name": "Herbs", "shown.heater": "1", "option.heater": heater, "shown.warm": "1", "option.warm": "32"}
    sent = send(client, f"{at}/questions", **form)
    assert sent.status_code == 303 and sent.headers["location"].endswith("/review"), sent.text
    return at


def test_the_steps_are_looked_over_before_theyre_there(client, heater):  # noqa: F811
    at = reviewed(client, heater)
    page = plain(client.get(f"{at}/review"))
    assert "Herbs: Herbs" in page and "Gentle first, then warmer." in page
    assert "Fill it : until what's to do is done" in page and "Open the flap" in page
    assert "Gentle : 2 h · 32 °C · Lamp on" in page and "· 37 °C" in page
    assert "Air it" not in page


def test_a_program_thats_only_planned_can_be_picked_in_the_settings(client, heater):  # noqa: F811
    at = reviewed(client, heater)
    page = client.get(f"{at}/devices/runs").text
    assert re.search(r'<option value="@herbs\.0"[^>]* selected', page), page
    sent = send(client, f"{at}/devices/runs", **{"name": "Runs it", "shown.program": "1", "option.program": "@herbs.0"})
    assert sent.status_code == 303, sent.text
    added = send(client, f"{at}/add")
    assert added.status_code == 303, added.text
    (runs,) = client.devices.all("function")
    page = client.get(at).text
    (href,) = re.findall(r'href="(/methods/[^"]+)"', page)
    assert runs.options["program"]["method"] == href.removeprefix("/methods/")
    assert client.get(href).status_code == 200


def test_what_goes_by_a_run_thats_only_planned_has_its_values_to_choose_from(client, heater):  # noqa: F811
    at = begin(client, "drying")
    fan = client.devices.add("output", "linked_outputs", name="Fan").channels[0].id
    form = {"name": "Herbs", "shown.heater": "1", "option.heater": heater, "shown.fan": "1", "option.fan": fan}
    assert send(client, f"{at}/questions", **form).status_code == 303
    page = client.get(f"{at}/devices/airs").text
    assert re.search(r'<option value="@runs\.0[^"]*"[^>]* selected', page)
    asked = page[page.index('name="option.value"') :].split("</select>")[0]
    assert re.findall(r'<option value="([^"]+)"', asked) == ["fan", "lamp"]


def test_its_program_is_named_before_its_removed(client, heater):  # noqa: F811
    at = reviewed(client, heater)
    assert send(client, f"{at}/add").status_code == 303
    page = client.get(at).text
    (href,) = re.findall(r'href="(/methods/[^"]+)"', page)
    asked = plain(client.get(f"{at}/remove"))
    assert "Herbs: Herbs (Method)" in asked and "These methods stay" not in asked
    client.devices.add("function", "run_program", name="Mine", options={"program": {"method": href.split("/")[-1]}})
    assert "These methods stay, as something else goes by them: Herbs: Herbs" in plain(client.get(f"{at}/remove"))
    assert send(client, f"{at}/remove").status_code == 303
    assert client.get(href).status_code == 200


def test_the_pages_say_which_version_is_which(client, heater):  # noqa: F811
    at = reviewed(client, heater)
    assert send(client, f"{at}/add").status_code == 303
    assert "set up beside that" not in plain(client.get("/blueprints/files/drying"))
    client.blueprints.save(f"BLUEPRINT = {DRYING | {'version': '1.1'}!r}", replace=True)
    assert "Herbs Drying 1.0" in plain(client.get("/blueprints"))
    for page in (client.get("/blueprints/files/drying"), client.get(begin(client, "drying") + "/questions")):
        said = plain(page)
        assert "Version 1.0 is set up as Herbs . This is version 1.1." in said, said
    assert 'value="Drying 1.1"' in page.text


def test_the_page_of_a_blueprint_names_its_program(client, heater):  # noqa: F811
    assert "Herbs (Program) Gentle first, then warmer." in plain(client.get("/blueprints/files/drying"))


def test_the_api_says_what_a_program_would_be_and_where_it_is(api, heater):
    begun = api.post("/setups", json={"blueprint": "drying", "answers": {"heater": {"channel": heater}}}).json()
    at = f"/setups/{begun['id']}"
    (planned,) = api.get(f"{at}/plan").json()["methods"]
    assert (planned["name"], planned["type"], planned["take"]) == ("herbs", "program", "add")
    assert [row["name"] for row in planned["rows"]] == ["Fill it", "Gentle", "Warmer"]
    added = api.post(f"{at}/add").json()
    method = added["methods"]["herbs"]
    assert api.get(f"/methods/{method}").json()["name"] == "Drying: Herbs"
    assert api.delete(at).json()["methods"] == [method]
    assert api.get(f"/methods/{method}").status_code == 404


def test_an_output_chosen_twice_is_said_before_its_added(client, heater):  # noqa: F811
    at = begin(client, "drying")
    form = {"name": "Herbs", "shown.heater": "1", "option.heater": heater, "shown.fan": "1", "option.fan": heater}
    assert send(client, f"{at}/questions", **form).status_code == 303
    page = plain(client.get(f"{at}/review"))
    assert "Chosen more than once" in page and "Heater, Fan" in page


# Trying its outputs


@pytest.fixture
def both(client, heater):  # noqa: F811
    """A setup with a heater and a fan that were there before. The address of its page."""
    fan = client.devices.add("output", "linked_outputs", name="Fan").channels[0].id
    at = begin(client, "drying")
    form = {"name": "Herbs", "shown.heater": "1", "option.heater": heater, "shown.fan": "1", "option.fan": fan}
    assert send(client, f"{at}/questions", **form).status_code == 303
    assert send(client, f"{at}/add").status_code == 303
    client.fan, client.heater = fan, heater
    return at


def test_a_setup_that_sends_messages_says_when_nothing_can_be_sent(client, database, both, monkeypatch):  # noqa: F811
    said = "there's no way set up to send you a message yet"
    assert said not in plain(client.get(both))
    timer = client.devices.add("function", "timer", name="Tells me")
    client.devices.add("action", "message", parent_id=timer.id)
    monkeypatch.setattr(SetupService, "added", lambda self, info: client.devices.all("action"))
    page = client.get(both)
    assert said in plain(page) and 'href="/notifications">Set up' in page.text
    NotificationService(database).save({"ntfy": True, "ntfy_topic": "only-for-this-test"})
    assert said not in plain(client.get(both))


def activate(client, database, channel_id):  # noqa: F811
    """As if it were all set up."""
    with database.write() as session:
        session.get(Channel, channel_id).device.enabled = True


def test_an_output_is_switched_on_for_some_seconds_and_said_to_be_right(client, database, both, daemon):  # noqa: F811
    page = plain(client.get(both))
    assert "Try the outputs" in page and "Switch it on" not in page
    # They were there before, so they're activated where they belong, and not along with this setup
    assert "Activate only the outputs" not in page and "You can activate it on its own page." in page
    assert page.index("Try the outputs") < page.index("Devices")
    activate(client, database, client.heater)
    assert "Not active" in plain(client.get(both))
    tried = send(client, f"{both}/outputs/heater/try", seconds="3")
    assert "It's on for 3 s. What happened?" in plain(tried) and "Off now" in tried.text
    channel_id, asked = daemon.switched[-1]
    assert (channel_id, asked["state"], asked["duration"]) == (client.heater, "on", 3)
    off = send(client, f"{both}/outputs/heater/try", HTMX, off="1")
    assert daemon.switched[-1][1]["state"] == "off" and "It was switched off." in plain(off)
    assert "<html" not in off.text
    right = send(client, f"{both}/outputs/heater/said", HTMX, what="right")
    assert "Tried: it's the right one" in plain(right) and plain(client.get(both)).count("Tried: it's") == 1


def test_only_the_outputs_it_added_are_activated_to_try_them(client, api, heater, daemon):  # noqa: F811
    answers = {"heater": {"new": "test_relays", "channel": 0}, "warm": 32}
    begun = api.post("/setups", json={"blueprint": "drying", "name": "New", "answers": answers}).json()
    added = api.post(f"/setups/{begun['id']}/add")
    assert added.status_code == 200, added.text
    at = f"/blueprints/setups/{begun['id']}"
    assert "Activate only the outputs" in plain(client.get(at))
    page = plain(send(client, f"{at}/outputs/activate", HTMX))
    assert "Switch it on" in page and "Activate only the outputs" not in page
    active = {one.kind for one in client.devices.all() if one.enabled}
    assert active == {"output"}


def test_another_one_came_on(client, database, both, daemon):  # noqa: F811
    activate(client, database, client.heater)
    asks = send(client, f"{both}/outputs/heater/said", HTMX, what="other")
    assert "What came on instead?" in plain(asks) and 'value="fan"' in asks.text and 'value="heater"' not in asks.text
    told = len(daemon.reloaded)
    limited = client.devices.device_of_channel(client.heater).id
    done = send(client, f"{both}/outputs/heater/said", HTMX, what="other", other="fan", why="connected")
    assert "Heater and Fan are exchanged. Try both again." in plain(done) or "Fan and Heater" in plain(done)
    assert limited in daemon.reloaded[told:]
    assert client.devices.device_of_channel(client.heater).name == "Fan"
    refused = send(client, f"{both}/outputs/heater/said", HTMX, what="other", other="nothing")
    assert "data-refused" in refused.text and "no such output" in refused.text


@pytest.mark.parametrize(("what", "said"), [("nothing", "Is it connected"), ("inverted", "the other way around")])
def test_what_can_be_done_about_it(client, both, what, said):  # noqa: F811
    assert said in plain(send(client, f"{both}/outputs/heater/said", what=what))


@pytest.mark.parametrize("seconds", ["0", "61", "-1", "soon", "nan"])
def test_its_tried_for_a_short_time(client, database, both, daemon, seconds):  # noqa: F811
    activate(client, database, client.heater)
    refused = send(client, f"{both}/outputs/heater/try", HTMX, seconds=seconds)
    assert "data-refused" in refused.text and "1 to 60 seconds" in refused.text and daemon.switched == []


def test_an_output_thats_used_by_something_active_isnt_tried(client, both, daemon, database):  # noqa: F811
    activate(client, database, client.heater)
    options = {"output": {"channel": client.heater}}
    mine = client.devices.add("function", "follow", name="Mine", options=options)
    with database.write() as session:
        session.get(Device, mine.id).enabled = True
    assert "Mine is active and uses it." in plain(client.get(both))
    refused = send(client, f"{both}/outputs/heater/try", HTMX)
    assert "data-refused" in refused.text and "deactivate that before you try it" in refused.text
    assert daemon.switched == []


def test_trying_an_output_takes_the_permission_to_run_things(client, both, daemon, database):  # noqa: F811
    activate(client, database, client.heater)
    custom_role(client, database, "Editors", Permission.VIEW_SETTINGS, Permission.EDIT_SETTINGS)
    assert send(client, f"{both}/outputs/heater/try").status_code == 403 and daemon.switched == []
    assert "Switch it on" not in plain(client.get(both))


def test_two_outputs_are_exchanged_through_the_api(api, both, client):  # noqa: F811
    at = "/setups/" + both.rsplit("/", 1)[-1]
    done = api.post(f"{at}/exchange", json={"questions": ["heater", "fan"]})
    assert done.status_code == 200, done.text
    now = {one["question"]: one["now"]["channel"] for one in done.json()["equipment"] if "channel" in one["now"]}
    assert now["heater"] == client.fan and now["fan"] == client.heater
    assert api.post(f"{at}/exchange", json={"questions": ["heater", "mine"]}).status_code == 404


def test_a_large_program_saved_on_its_page_stays_as_it_was(client, database):  # noqa: F811
    """The brewing Blueprint's, which has all that a step can have: what's shut or isn't in a step isn't lost."""
    registry, devices = client.registry, client.devices
    methods = MethodService(database, registry)
    boards = DashboardService(database, registry)
    setups = SetupService(database, registry, Blueprints.with_builtin(), devices, boards, methods)

    def output(name):
        return {"channel": devices.add("output", "linked_outputs", name=name).channels[0].id}

    def sensor(name, module="htu21d"):
        return {"measurement": devices.add("input", module, name=name).measurements[0].id}

    answers = {"vessels": "three", "stand": True, "one_heater": True}
    outputs = ("kettle_heater", "hot_heater", "water_pump", "wort_pump", "valve", "cooling", "buzzer")
    answers |= {name: output(name) for name in outputs}
    answers |= {name: sensor(name) for name in ("kettle_probe", "hot_probe", "mash_probe")}
    answers |= {name: sensor(name, "gpio_switch") for name in ("hot_covered", "mash_full", "covered", "kettle_full")}
    begun = setups.begin("all_grain_brewing")
    setups.answer(begun.id, answers=answers)
    added = setups.methods_of(setups.add(begun.id))
    assert set(added) == {"recipe", "trial"}
    for method in added.values():
        page = client.get(f"/methods/{method.id}").text
        form = fields(page, 'id="rows-form"')
        given = sum(len(row.options["others"]) for row in method.rows)
        assert sum(1 for name in form if re.fullmatch(r"row\.\d+\.other\d+", name)) == given
        sent = client.post(f"/methods/{method.id}/rows", data=form)
        assert sent.status_code == 303, plain(sent)
        assert [row.options for row in methods.get(method.id).rows] == [row.options for row in method.rows]
