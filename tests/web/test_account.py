"""A user's own account: their password, where they're logged in, and their keys for the API."""

import re

import pytest
from argon2 import PasswordHasher

from mycodo.config import Config
from mycodo.registry import Registry
from mycodo.services import UserService
from mycodo.services.users import TooManyTries, WrongLogin
from mycodo.web.app import create_app

from .conftest import Browser
from .test_devices import Daemon

QUICK = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@pytest.fixture
def client(database, tmp_path):
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    registry = Registry.with_builtin()
    app = create_app(config, database=database, daemon=Daemon(), hasher=QUICK, registry=registry)
    client = Browser(app)
    client.app = app
    client.users = UserService(database, hasher=QUICK)
    client.admin = client.users.create_first_admin("kyle", "correct horse", "kyle@example.com")
    log_in(client, "kyle", "correct horse")
    yield client
    client.close()


def token(page):
    return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)


def log_in(client, name, password):
    page = client.get("/login")
    done = client.post("/login", data={"name": name, "password": password, "csrf": token(page)})
    assert done.status_code == 303
    client.csrf = token(client.get("/account"))


def test_the_account_page_is_every_users_own(client):
    page = client.get("/account")
    assert page.status_code == 200 and ">kyle<" in page.text and "kyle@example.com" in page.text
    # Reached from the menu at the top of every page
    assert '<a href="/account">Your account</a>' in client.get("/inputs").text
    # Also a user whose role opens no other page
    guest = next(role for role in client.users.roles() if role.key == "guest")
    client.users.add("visitor", "another password", guest.id)
    other = Browser(client.app)
    log_in(other, "visitor", "another password")
    assert ">visitor<" in other.get("/account").text and "kyle@example.com" not in other.get("/account").text
    other.close()
    client.cookies.clear()
    assert client.get("/account").headers["location"] == "/login?next=%2Faccount"


def test_a_user_changes_their_own_password_with_the_one_they_have(client):
    key, _ = client.users.add_api_key(client.admin.id, "a script")
    elsewhere, _ = client.users.log_in("kyle", "correct horse")
    form = {"current": "correct horse", "new": "battery staple", "again": "battery staple", "csrf": client.csrf}
    for change, said in (
        ({"current": "a guess"}, "The current password isn&#39;t right"),
        ({"again": "battery stable"}, "The two new passwords aren&#39;t the same"),
        ({"new": "short", "again": "short"}, "A password has at least 8 characters"),
    ):
        wrong = client.post("/account/password", data=form | change)
        assert wrong.status_code == 400 and said in wrong.text, said
    assert client.post("/account/password", data=form | {"csrf": "guessed"}).status_code == 403
    # A token with a letter that a token never has is a wrong one like any other, and no error
    assert client.post("/account/password", data=form | {"csrf": "gu\u00e9ssed"}).status_code == 403
    client.users.log_in("kyle", "correct horse")
    done = client.post("/account/password", data=form)
    assert (done.status_code, done.headers["location"]) == (303, "/account?changed=1")
    # This browser stays logged in. The other logins are ended, and the keys for the API are gone.
    page = client.get("/account?changed=1")
    assert page.status_code == 200 and "Your other logins are ended, and your API keys are deleted." in page.text
    assert client.users.login(elsewhere) is None and client.users.api_key_user(key) is None
    assert len(client.users.logins(client.admin.id)) == 1
    with pytest.raises(WrongLogin):
        client.users.log_in("kyle", "correct horse", address="192.0.2.99")
    # Guessing at the current password from a login that was left open is limited too
    form = {"current": "a guess", "new": "another one!", "again": "another one!", "csrf": token(page)}
    answers = [client.post("/account/password", data=form) for _ in range(6)]
    assert "Too many wrong passwords" in answers[-1].text
    assert (
        "Too many wrong passwords" in client.post("/account/password", data=form | {"current": "battery staple"}).text
    )


def test_keys_for_the_api_are_made_shown_once_and_deleted(client):
    made = client.post("/account/keys", data={"name": " Greenhouse script ", "csrf": client.csrf})
    assert made.status_code == 200 and "Copy it now: it isn&#39;t shown again." not in made.text
    assert "Copy it now: it isn't shown again." in made.text
    key = re.search(r'<code class="key">(mycodo_[A-Za-z0-9_-]{40,})</code>', made.text).group(1)
    # Listed by its name from then on, and never shown again
    page = client.get("/account")
    assert "Greenhouse script" in page.text and key not in page.text and "never" in page.text
    assert client.users.api_key_user(key).name == "kyle"
    assert "never" not in client.get("/account").text
    again = client.post("/account/keys", data={"name": "Greenhouse script", "csrf": client.csrf})
    assert again.status_code == 400 and "You have a key called Greenhouse script already" in again.text
    assert client.post("/account/keys", data={"name": " ", "csrf": client.csrf}).status_code == 400
    assert client.post("/account/keys", data={"name": "x"}).status_code == 403
    # Another user's key isn't this user's to delete
    editor = next(role for role in client.users.roles() if role.key == "editor")
    sam = client.users.add("sam", "another password", editor.id)
    _, sams = client.users.add_api_key(sam.id, "sam's")
    assert client.post(f"/account/keys/{sams.id}/delete", data={"csrf": client.csrf}).status_code == 404
    (own,) = client.users.api_keys(client.admin.id)
    done = client.post(f"/account/keys/{own.id}/delete", data={"csrf": client.csrf})
    assert (done.status_code, done.headers["location"]) == (303, "/account?deleted=1")
    assert client.users.api_key_user(key) is None and len(client.users.api_keys(sam.id)) == 1


def test_where_a_user_is_logged_in_and_logging_out_everywhere_else(client):
    elsewhere, _ = client.users.log_in("kyle", "correct horse", user_agent="Firefox on a phone", address="192.0.2.44")
    page = client.get("/account").text
    assert "Firefox on a phone" in page and "192.0.2.44" in page and page.count("this one") == 1
    assert "Log out everywhere else" in page
    done = client.post("/account/logout-everywhere", data={"csrf": client.csrf})
    assert (done.status_code, done.headers["location"]) == (303, "/account?out=1")
    assert client.users.login(elsewhere) is None
    page = client.get("/account?out=1").text
    assert "Every other login of yours is ended." in page and "Log out everywhere else" not in page


def test_the_page_that_documents_the_api_is_drawn_without_a_script(client):
    page = client.get("/account/api")
    assert page.status_code == 200
    # Every address, with what it takes and gives, from the API's own description
    for part in (
        "/devices/{device_id}",
        "/measurements/{measurement_id}/values",
        "Add a device of a module, not active yet",
    ):
        assert part in page.text, part
    assert "Authorization: Bearer mycodo_..." in page.text and "http://mycodo.test/api/v1" in page.text
    assert "<code>clear_uses</code>" in page.text and "The ID of a module, from /modules" in page.text
    # Only Mycodo's own two scripts, and nothing in the page itself
    for own in ("/static/vendor/htmx.min.js", "/static/app.js"):
        assert re.search(rf'<script src="{own}\?v=[0-9a-f]{{16}}" defer></script>', page.text)
    assert page.text.lower().count("<script") == 2
    client.cookies.clear()
    assert client.get("/account/api").status_code == 303


def test_the_browser_a_password_was_changed_in_is_one_of_the_users(client):
    form = {"current": "correct horse", "new": "battery staple", "again": "battery staple", "csrf": client.csrf}
    done = client.post("/account/password", data=form)
    assert done.status_code == 303
    kept = [one for one in done.headers.get_list("set-cookie") if one.startswith("mycodo_browser=")]
    assert len(kept) == 1 and "Path=/login" in kept[0] and "HttpOnly" in kept[0] and "SameSite=strict" in kept[0]
    # Someone guesses at the name from elsewhere until strangers are refused
    served = client.app.state.users
    for _ in range(5):
        with pytest.raises(WrongLogin):
            served.log_in("kyle", "a guess", address="203.0.113.66")
    with pytest.raises(TooManyTries):
        served.log_in("kyle", "battery staple", address="203.0.113.66")
    # This browser, where the right password was just typed, still gets in with the new one
    client.cookies.delete("mycodo_login")
    assert client.get("/account").status_code == 303
    page = client.get("/login")
    answer = client.post("/login", data={"name": "kyle", "password": "battery staple", "csrf": token(page)})
    assert answer.status_code == 303 and client.get("/account").status_code == 200
