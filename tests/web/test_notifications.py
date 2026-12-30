# The fixtures of other files are used by name
# ruff: noqa: F811
"""The Notifications page, a device's own tick box, and the same through the API."""

import re

import pytest

from mycodo.services.notifications import NotificationService

from .test_api import api, key_of, store  # noqa: F401
from .test_devices import client, daemon, log_in, token  # noqa: F401


@pytest.fixture
def service(database):
    return NotificationService(database)


def form_of(page):
    """What a browser would send of the page's settings as they're shown."""
    text = page.text[page.text.index('action="/notifications"') :]
    form = {name: "1" for name in re.findall(r'name="(shown\.[^"]+)"', text)}
    for tag in re.findall(r"<input[^>]+>", text):
        name, value = re.search(r'name="(option\.[^"]+)"', tag), re.search(r'value="([^"]*)"', tag)
        if name and ("checkbox" not in tag or " checked" in tag):
            form[name[1]] = value[1] if value else ""
    return form | {"csrf": token(page)}


def switched_on(client, *ways):
    """The page with these ways on, as the page draws it again once one is ticked."""
    page = client.get("/notifications")
    form = form_of(page) | {f"option.{way}": "1" for way in ways}
    drawn = client.post("/notifications/form", data=form, headers={"HX-Request": "true"})
    assert drawn.status_code == 200
    text = drawn.text
    form |= {name: "1" for name in re.findall(r'name="(shown\.[^"]+)"', text)}
    for tag in re.findall(r"<input[^>]+>", text):
        name, value = re.search(r'name="(option\.[^"]+)"', tag), re.search(r'value="([^"]*)"', tag)
        if name and "checkbox" not in tag:
            form[name[1]] = value[1] if value else ""
    return form


def test_ntfy_is_set_up_with_a_topic_mycodo_makes_up(client, daemon, service):
    form = switched_on(client, "ntfy", "problems")
    topic = form["option.ntfy_topic"]
    assert re.fullmatch("mycodo-[a-z2-7]{20}", topic)
    # Nothing is saved by drawing it
    assert service.ways() == []
    saved = client.post("/notifications", data=form | {"option.after_others": "60"})
    assert (saved.status_code, saved.headers["location"]) == (303, "/notifications?saved=1")
    values = service.values()
    assert values["ntfy_topic"] == topic and values["after_others"] == 60 and values["problems"]
    assert daemon.reloaded == ["notifications"] and daemon.tested == []
    # It stays the same from then on
    assert topic in client.get("/notifications").text


def test_a_test_is_sent_once_its_saved(client, daemon, service):
    form = switched_on(client, "ntfy")
    done = client.post("/notifications", data=form | {"test": "1"})
    assert done.headers["location"] == "/notifications?tested=1" and daemon.tested == ["ntfy"]
    daemon.cant_send = "https://ntfy.sh refused it (403): <no>"
    failed = client.post("/notifications", data=form_of(client.get("/notifications")) | {"test": "1"})
    assert failed.status_code == 502 and "Saved, and the test isn&#39;t sent. By ntfy: https://ntfy.sh" in failed.text
    assert "&lt;no&gt;" in failed.text
    daemon.up = False
    down = client.post("/notifications", data=form_of(client.get("/notifications")) | {"test": "1"})
    assert down.status_code == 502 and "Mycodo&#39;s daemon isn&#39;t running" in down.text
    assert "The daemon isn't running, so nothing is sent." in down.text
    service.save({"ntfy": False})
    nothing = client.post("/notifications", data=form_of(client.get("/notifications")) | {"test": "1"})
    assert nothing.status_code == 400 and "Neither ntfy nor email is switched on" in nothing.text


def test_what_is_wrong_is_said_at_its_field_and_a_password_is_never_sent_back(client, service):
    form = switched_on(client, "email") | {
        "option.email_to": "me@example.org",
        "option.email_server": "smtp.example.org",
        "option.email_encryption": "starttls",
        "option.email_user": "me",
        "option.email_password": "hunter2-hunter2",
    }
    wrong = client.post("/notifications", data=form)
    assert wrong.status_code == 400 and "An email address is needed: the user isn&#39;t one" in wrong.text
    assert "hunter2" not in wrong.text and "Type it again" in wrong.text and service.ways() == []
    assert client.post("/notifications", data=form | {"option.email_from": "me@example.org"}).status_code == 303
    page = client.get("/notifications")
    assert "hunter2" not in page.text and "Saved. Leave empty to keep it." in page.text
    again = form | {"option.email_password": "", "option.email_from": "you@example.org"}
    assert client.post("/notifications", data=again).status_code == 303
    assert service.values()["email_password"] == "hunter2-hunter2"
    elsewhere = client.post("/notifications", data=again | {"option.email_server": "smtp.elsewhere.example"})
    assert elsewhere.status_code == 400 and "the saved one is only for the server it was saved with" in elsewhere.text


def test_how_sending_goes_is_on_the_page(client, daemon, service):
    service.save({"problems": True})
    assert "Nothing is sent yet: switch on ntfy or email below." in client.get("/notifications").text
    service.save({"ntfy": True, "ntfy_topic": "mycodo-abc"})
    time = "2026-12-30T10:00:00+00:00"
    daemon.sending = {"ntfy": {"last_sent": None, "error": "no <route>", "failed_at": time, "waiting": 2}}
    page = client.get("/notifications").text
    assert "no &lt;route&gt;" in page and "2 messages wait and are tried again." in page


def test_only_who_may_change_settings_sees_the_page(client, service):
    service.save({"ntfy": True, "ntfy_topic": "mycodo-abc"})
    guest = next(role for role in client.users.roles() if role.key == "guest")
    client.users.add("guest", "another password", guest.id)
    log_in(client, "guest", "another password")
    assert client.get("/notifications").status_code == 403
    assert "/notifications" not in client.get("/inputs").text
    form = {"csrf": token(client.get("/inputs"))}
    for path in ("/notifications", "/notifications/form"):
        assert client.post(path, data=form).status_code == 403


def test_a_form_from_elsewhere_changes_nothing(client, service):
    form = switched_on(client, "ntfy") | {"csrf": "guessed"}
    assert client.post("/notifications", data=form).status_code == 403 and service.ways() == []


def test_a_device_is_left_out_on_its_own_page(client, daemon, service):
    device = client.devices.add("input", "gauge", name="Tank")
    here = f"/inputs/{device.id}"
    form = {"csrf": token(client.get(here)), "name": "Tank", "period": "60"}
    assert client.post(here, data=form | {"shown.left_out": "1", "left_out": "1"}).status_code == 303
    assert service.left_out() == {device.id} and "notifications" in daemon.reloaded
    assert re.search(r'name="left_out" value="1" checked', client.get(here).text)
    page = client.get("/notifications").text
    assert f'href="{here}"' in page and "Nothing is sent about these." in page
    # A form without the box doesn't change it, and one that isn't saved doesn't either
    client.post(here, data=form)
    assert service.left_out() == {device.id}
    wrong = client.post(here, data=form | {"shown.left_out": "1", "period": "often"})
    assert wrong.status_code == 400 and service.left_out() == {device.id}
    assert not re.search(r'name="left_out" value="1" checked', wrong.text)
    client.post(here, data=form | {"shown.left_out": "1"})
    assert service.left_out() == set()


def test_through_the_api(api, daemon, database, service):
    device = api.post("/devices", json={"kind": "input", "module": "gauge"}).json()["id"]
    before = api.get("/notifications").json()
    assert before["settings"]["ntfy"] is False and before["left_out"] == [] and before["sending"] == {}
    settings = {"problems": True, "ntfy": True, "ntfy_topic": "mycodo-abc", "ntfy_token": "tk_secret"}
    changed = api.patch("/notifications", json={"settings": settings, "left_out": {device: True}})
    assert changed.status_code == 200 and "tk_secret" not in changed.text
    changed = changed.json()
    assert changed["settings"]["ntfy_token"] is None and changed["saved_secrets"] == ["ntfy_token"]
    assert changed["left_out"] == [device] and "notifications" in daemon.reloaded
    assert service.values()["ntfy_token"] == "tk_secret"
    wrong = api.patch("/notifications", json={"settings": {"most": 0, "nothing": 1}})
    assert wrong.status_code == 400 and set(wrong.json()["errors"]) <= {"most", "nothing"}
    # Nothing is saved when a part of it isn't right
    unknown = api.patch("/notifications", json={"settings": {"most": 5}, "left_out": {"nobody": True}})
    assert unknown.status_code == 404 and service.values()["most"] == 10
    assert api.post("/notifications/test/ntfy").status_code == 200 and daemon.tested == ["ntfy"]
    assert api.post("/notifications/test/pigeon").status_code == 404
    daemon.cant_send = "no route"
    failed = api.post("/notifications/test/ntfy")
    assert (failed.status_code, failed.json()) == (502, {"error": "no route"})
    guest = key_of(api, "guest")
    assert api.get("/notifications", key=guest).status_code == 403
    assert api.patch("/notifications", json={}, key=guest).status_code == 403
    assert api.post("/notifications/test/ntfy", key=guest).status_code == 403


def test_without_the_pages_script(client, service):
    """ntfy is ticked and saved at once: its fields weren't there to fill in."""
    form = form_of(client.get("/notifications")) | {"option.ntfy": "1"}
    assert client.post("/notifications", data=form).status_code == 303
    topic = service.values()["ntfy_topic"]
    assert re.fullmatch("mycodo-[a-z2-7]{20}", topic) and topic in client.get("/notifications").text
