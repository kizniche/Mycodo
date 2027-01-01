"""The pages and the API for a Blueprint that adds a program."""

import html
import re

import pytest

from mycodo.registry.blueprints import read

from ..services.test_setup_programs import DRYING
from .test_api import Api
from .test_blueprints import begin, client, daemon, send  # noqa: F401


@pytest.fixture
def heater(client):  # noqa: F811
    client.blueprints._add(read(f"BLUEPRINT = {DRYING!r}", "drying.py"), "drying.py")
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
    assert "Fill it : until you say it's done" in page and "Open the flap" in page
    assert "Gentle : 2 hours · 32 °C · Lamp on" in page and "· 37 °C" in page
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
