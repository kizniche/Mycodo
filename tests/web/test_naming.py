# The fixtures of other files are used by name
# ruff: noqa: F811
"""The name in front of the title of every page."""

import re

import pytest

from mycodo.web import naming
from tests.web.test_devices import client, daemon, token  # noqa: F401


@pytest.fixture(autouse=True)
def called(monkeypatch):
    monkeypatch.setattr(naming.socket, "gethostname", lambda: "green-pi.local")


def title(page):
    return re.search(r"<title>([^<]*)</title>", page.text).group(1)


def choose(client, which, name=""):
    form = {"csrf": token(client.get("/system")), "which": which, "name": name}
    return client.post("/system/title", data=form)


def test_every_title_begins_with_the_name_thats_chosen(client):
    assert title(client.get("/system")) == "System · Mycodo"
    assert choose(client, "computer").status_code == 303
    assert title(client.get("/system")) == "green-pi · System · Mycodo"
    assert "this computer: green-pi" in client.get("/system").text
    assert choose(client, "name", "  Tent <1> ").status_code == 303
    assert title(client.get("/inputs")).startswith("Tent &lt;1&gt; · ")
    client.cookies.clear()
    assert title(client.get("/login")).startswith("Tent &lt;1&gt; · ")


def test_one_thats_refused_changes_nothing_and_stays_typed(client):
    for which, name, why in (
        ("name", " ", "Enter a name"),
        ("name", "x" * 41, "40 characters"),
        ("other", "a", "Select"),
    ):
        page = choose(client, which, name)
        assert page.status_code == 400 and why in page.text
    assert title(client.get("/system")) == "System · Mycodo"
    assert client.post("/system/title", data={"which": "computer"}).status_code == 403


def test_it_is_still_there_after_a_start(client, database):
    choose(client, "name", "Tent")
    assert naming.Naming(naming.SettingsService(database)).front() == "Tent"
