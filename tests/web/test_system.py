"""The System page's location: who sees it, how it's typed, and what the page says of it."""

import pytest

from mycodo.services import SettingsService
from mycodo.sun import Place
from mycodo.web.system import read_place

from .conftest import Browser
from .test_account import client, log_in  # noqa: F401
from .test_account import token as csrf_of

# The fixtures of the other file are used by name
# ruff: noqa: F811


def test_the_location_is_typed_shown_and_taken_out(client, database):
    page = client.get("/system")
    assert "Latitude and longitude" in page.text and "Today the sun" not in page.text
    form = {"location": "51.4779, -0.0015", "csrf": client.csrf}
    done = client.post("/system/location", data=form)
    assert (done.status_code, done.headers["location"]) == (303, "/system?saved=1#location")
    assert client.app.state.told is not None and SettingsService(database).location() == Place(51.4779, -0.0015)
    page = client.get("/system?saved=1")
    assert 'value="51.4779, -0.0015"' in page.text and "Saved." in page.text
    assert "Today the sun rises at" in page.text
    # What's wrong is said, with what was typed kept, and the saved one stays
    for typed, said in (
        ("London", "Type the latitude"),
        ("95, 0", "between -90 and 90"),
        ("51.5", "Type the latitude"),
    ):
        wrong = client.post("/system/location", data=form | {"location": typed})
        assert wrong.status_code == 400 and said in wrong.text and f'value="{typed}"' in wrong.text
    assert SettingsService(database).location() == Place(51.4779, -0.0015)
    assert client.post("/system/location", data=form | {"csrf": "guessed"}).status_code == 403
    assert client.post("/system/location", data=form | {"location": " "}).status_code == 303
    assert SettingsService(database).location() is None and "Today the sun" not in client.get("/system").text


def test_where_the_sun_stays_up_or_down(client, monkeypatch):
    for latitude in ("90", "-90"):
        client.post("/system/location", data={"location": f"{latitude}, 0", "csrf": client.csrf})
        page = client.get("/system").text
        assert ("Today the sun is up all day." in page) != ("Today the sun doesn't rise." in page)


def test_who_may_not_change_it_doesnt_see_it(client, database):
    SettingsService(database).set_location(51.4779, -0.0015)
    monitor = next(role for role in client.users.roles() if role.key == "monitor")
    client.users.add("watcher", "another password", monitor.id)
    other = Browser(client.app)
    log_in(other, "watcher", "another password")
    page = other.get("/system")
    assert page.status_code == 200 and "51.4" not in page.text and "Today the sun" not in page.text
    assert "It's set." in page.text
    sent = other.post("/system/location", data={"location": "1, 1", "csrf": csrf_of(other.get("/account"))})
    assert sent.status_code == 403 and SettingsService(database).location() == Place(51.4779, -0.0015)
    other.close()


@pytest.mark.parametrize(
    "typed",
    [
        "51.4779, -0.0015",
        "51.4779,-0.0015",
        "51.4779 -0.0015",
        " 51,4779  -0,0015 ",
        "51,4779, -0,0015",
        "51,4779; -0,0015",
        "51.4779° N, 0.0015° W",
        "51.4779n 0.0015w",
        "+51.4779, \N{MINUS SIGN}0.0015",
    ],
)
def test_as_maps_write_it(typed):
    assert read_place(typed) == (51.4779, -0.0015)


@pytest.mark.parametrize(
    "typed", ["", "51.4779", "51.4779, ", "a, b", "1e5, 3", "nan, 0", "1, 2, 3", "-51 S, 0", "5147.79, 0"]
)
def test_no_place(typed):
    with pytest.raises(ValueError, match="Type the latitude"):
        read_place(typed)


def test_a_setting_that_makes_no_sense_is_none(database):
    from mycodo.db import Setting

    for value in ("here", {"latitude": 5}, {"latitude": "x", "longitude": 0}, {"latitude": 200, "longitude": 0}, None):
        with database.write() as session:
            session.merge(Setting(key="location", value=value))
        assert SettingsService(database).location() is None
