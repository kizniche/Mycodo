"""The web interface: getting in, the frame every page sits in, and the System page."""

import re

import pytest
from argon2 import PasswordHasher

from mycodo.config import Config
from mycodo.services import UserService
from mycodo.web.app import create_app

from .conftest import Browser

QUICK = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
RUNNING = {
    "version": "9.0.0.dev0",
    "started_at": "2026-12-20T08:00:00+00:00",
    "devices": {"running": 2},
    "loop_delay": 0.0004,
    "measurements": {"waiting": 3, "store_reachable": True, "dropped": 0, "refused": 0},
}


class Daemon:
    """The daemon as the web server sees it. ``answer`` is what it says about itself; None is a daemon that's down."""

    def __init__(self):
        self.answer = RUNNING

    async def status(self):
        return self.answer


@pytest.fixture
def daemon():
    return Daemon()


@pytest.fixture
def client(database, daemon, tmp_path):
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    app = create_app(config, database=database, daemon=daemon, hasher=QUICK)
    client = Browser(app)
    client.users = UserService(database, hasher=QUICK)
    yield client
    client.close()


def token(page):
    """The token a page's forms carry."""
    return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)


def set_up(client, name="kyle", password="correct horse"):
    """Create the first Admin through the first page, which also logs the browser in."""
    page = client.get("/setup")
    form = {"name": name, "password": password, "password_again": password, "csrf": token(page)}
    assert client.post("/setup", data=form).status_code == 303


def test_a_new_installation_starts_with_creating_the_admin(client):
    assert client.get("/").headers["location"] == "/setup"
    assert client.get("/login").headers["location"] == "/setup"
    page = client.get("/setup")
    assert page.status_code == 200 and "Create the first user" in page.text
    form = {"name": "Kyle", "email": "kyle@example.com", "password": "correct horse", "csrf": token(page)}
    # What's wrong is said on the form, with what was typed kept (and the password not)
    mismatch = client.post("/setup", data=form | {"password_again": "correct house"})
    assert mismatch.status_code == 400 and "The two passwords aren&#39;t the same" in mismatch.text
    assert 'value="Kyle"' in mismatch.text and "correct horse" not in mismatch.text
    short = client.post("/setup", data=form | {"password": "short", "password_again": "short"})
    assert short.status_code == 400 and "A password has at least 8 characters" in short.text
    done = client.post("/setup", data=form | {"password_again": "correct horse"})
    assert (done.status_code, done.headers["location"]) == (303, "/system")
    # The browser is logged in at once, as the Admin
    system = client.get("/system")
    assert system.status_code == 200 and ">kyle<" in system.text and "Admin" in system.text
    # And the first page is closed from then on
    assert client.get("/setup").headers["location"] == "/login"
    again = client.post("/setup", data=form | {"name": "mallory", "password_again": "correct horse"})
    assert again.status_code in (303, 403) and [user.name for user in client.users.all()] == ["kyle"]


def test_mycodo_admin_can_ask_whether_it_is_mycodo_that_answers(client):
    # Before there's a user, and without a login: the installer asks right after the web server starts
    answer = client.get("/ready")
    assert answer.status_code == 200 and answer.json() == {"mycodo": True}


def test_logging_in_and_out(client):
    set_up(client)
    client.cookies.clear()
    # A page that needs a login sends the browser to it, and back afterwards
    asked = client.get("/system")
    assert (asked.status_code, asked.headers["location"]) == (303, "/login?next=%2Fsystem")
    page = client.get(asked.headers["location"])
    form = {"name": "kyle", "password": "wrong password", "next": "/system", "csrf": token(page)}
    wrong = client.post("/login", data=form)
    assert wrong.status_code == 401 and "The name or the password isn&#39;t right" in wrong.text
    assert 'value="kyle"' in wrong.text and "wrong password" not in wrong.text
    right = client.post("/login", data=form | {"password": "correct horse"})
    assert (right.status_code, right.headers["location"]) == (303, "/system")
    # The cookie can't be read by a script, and isn't sent with another site's requests
    cookie = right.headers["set-cookie"].lower()
    assert "mycodo_login=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    system = client.get("/system")
    assert system.status_code == 200
    # Logged in already: the login page isn't shown again
    assert client.get("/login").headers["location"] == "/system"
    out = client.post("/logout", data={"csrf": token(system)})
    assert (out.status_code, out.headers["location"]) == (303, "/login")
    assert client.get("/system").status_code == 303
    # That login is ended on the server too. The one from the first page, whose cookie was
    # only thrown away, is still there.
    assert len(client.users.logins(client.users.all()[0].id)) == 1


@pytest.mark.parametrize("target", ["//evil.example/", "https://evil.example/", "/\\evil.example", "evil"])
def test_after_a_login_the_browser_only_goes_to_a_page_of_mycodo(client, target):
    set_up(client)
    client.cookies.clear()
    page = client.get("/login", params={"next": target})
    form = {"name": "kyle", "password": "correct horse", "next": target, "csrf": token(page)}
    assert client.post("/login", data=form).headers["location"] == "/system"


def test_a_form_from_somewhere_else_is_refused(client):
    set_up(client)
    system = client.get("/system")
    # No token, and a wrong one: another site can't log the user out or change their settings
    for sent in ({}, {"csrf": "guessed"}):
        refused = client.post("/logout", data=sent)
        assert refused.status_code == 403 and "out of date" in refused.text
        assert client.post("/preferences", data=sent | {"theme": "dark"}).status_code == 403
    assert client.get("/system").status_code == 200
    # The two forms before a login need the token of the page they came from, too
    client.post("/logout", data={"csrf": token(system)})
    client.cookies.clear()
    assert client.post("/login", data={"name": "kyle", "password": "correct horse"}).status_code == 403
    page = client.get("/login")
    client.cookies.clear()
    form = {"name": "kyle", "password": "correct horse", "csrf": token(page)}
    assert client.post("/login", data=form).status_code == 403


def test_every_page_tells_the_browser_what_it_may_do(client):
    set_up(client)
    for path in ("/system", "/login", "/static/app.css"):
        headers = client.get(path).headers
        assert "default-src 'self'" in headers["content-security-policy"]
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff" and headers["x-frame-options"] == "DENY"
    # Pages aren't kept by the browser; the stylesheet and the script may be
    assert client.get("/system").headers["cache-control"] == "no-store"
    assert client.get("/static/app.js").headers.get("cache-control") != "no-store"
    # htmx is Mycodo's own copy, served like the rest, and told not to add styles of its own to the page
    page = client.get("/system").text
    assert '<script src="/static/vendor/htmx.min.js?v=' in page and "includeIndicatorCSS:false" in page
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    # Nothing on a page runs or is styled from inside the page itself
    page = client.get("/system").text
    assert "<script>" not in page and "style=" not in page and "onclick" not in page


def test_the_system_page_and_the_daemons_state_at_the_top(client, daemon):
    set_up(client)
    page = client.get("/system").text
    assert "Daemon is running" in page and "2 running" in page and "3 waiting to be written" in page
    assert "9.0.0" in page and "Free space for data" in page
    part = client.get("/live/daemon")
    assert part.status_code == 200 and "<html" not in part.text and "Daemon is running" in part.text
    daemon.answer = RUNNING | {"devices": {"running": 1, "error": 2}}
    assert "2 devices in error" in client.get("/live/daemon").text
    daemon.answer = RUNNING | {"devices": {"error": 1}}
    assert "1 device in error" in client.get("/live/daemon").text
    daemon.answer = RUNNING | {"measurements": RUNNING["measurements"] | {"store_reachable": False}}
    assert "Measurements aren't being stored" in client.get("/live/daemon").text
    assert "InfluxDB can't be written to" in client.get("/system").text
    # A daemon that's down is said, with what to do, on a page that still works
    daemon.answer = None
    assert "Daemon isn't running" in client.get("/live/daemon").text
    down = client.get("/system")
    assert down.status_code == 200 and "sudo mycodo-admin service start" in down.text
    # The top of every page asks for it again every few seconds, with the token its forms carry
    assert 'hx-get="/live/daemon" hx-trigger="load, every 5s"' in down.text
    assert f"""hx-headers:inherited='{{"X-CSRF-Token": "{token(down)}"}}'""" in down.text
    # A part of a page asked for without a login sends the whole page to the login
    client.cookies.clear()
    part = client.get("/live/daemon", headers={"HX-Request": "true"})
    assert (part.status_code, part.headers["hx-redirect"]) == (401, "/login")
    # Before a login there's no token to send
    assert "hx-headers" not in client.get("/login").text


def test_a_users_own_look_is_kept_with_the_user(client):
    set_up(client)
    page = client.get("/system")
    assert 'data-density="compact"' in page.text and "data-theme" not in page.text
    form = {"theme": "dark", "density": "comfortable", "back": "/system", "csrf": token(page)}
    assert client.post("/preferences", data=form).headers["location"] == "/system"
    page = client.get("/system")
    assert 'data-theme="dark"' in page.text and 'data-density="comfortable"' in page.text
    assert client.post("/preferences", data=form | {"theme": "neon"}).status_code == 400
    # "As this device has it"
    client.post("/preferences", data=form | {"theme": "auto"})
    assert "data-theme" not in client.get("/system").text


def test_a_role_only_sees_what_it_may(client):
    set_up(client)
    guest = next(role for role in client.users.roles() if role.key == "guest")
    client.users.add("visitor", "another password", guest.id)
    client.cookies.clear()
    page = client.get("/login")
    client.post("/login", data={"name": "visitor", "password": "another password", "csrf": token(page)})
    refused = client.get("/system")
    assert refused.status_code == 403 and "Your role doesn&#39;t allow this page" in refused.text
    # The page it does get has no link to what it may not open
    assert 'href="/system" title=' not in refused.text


def test_every_file_of_the_pages_is_in_the_repository():
    """A template in a folder .gitignore happens to match works here and is missing everywhere else."""
    import subprocess
    from pathlib import Path

    root = Path(__file__).parents[2]
    if not (root / ".git").exists():
        pytest.skip("Not a checkout")
    found = subprocess.run(
        ["git", "ls-files", "--others", "--ignored", "--exclude-standard", "mycodo/web"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")
    assert [path for path in found if path and "__pycache__" not in path] == []
