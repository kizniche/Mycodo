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
        self.closed = False

    async def status(self):
        return self.answer

    async def pins(self, levels=False):
        return None

    async def devices(self):
        return {}

    async def channels(self):
        return {}

    async def close(self):
        self.closed = True


@pytest.fixture
def daemon():
    return Daemon()


@pytest.fixture
def client(database, daemon, tmp_path):
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    app = create_app(config, database=database, daemon=daemon, hasher=QUICK)
    client = Browser(app)
    client.app = app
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
    assert (done.status_code, done.headers["location"]) == (303, "/")
    # Without a dashboard yet, that's the overview
    assert client.get("/").headers["location"] == "/devices"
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
    assert wrong.status_code == 401 and "The username or the password isn&#39;t right" in wrong.text
    assert 'value="kyle"' in wrong.text and "wrong password" not in wrong.text
    right = client.post("/login", data=form | {"password": "correct horse"})
    assert (right.status_code, right.headers["location"]) == (303, "/system")
    # The cookie can't be read by a script, and isn't sent with another site's requests
    cookie = right.headers["set-cookie"].lower()
    assert "mycodo_login=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    system = client.get("/system")
    assert system.status_code == 200
    # Logged in already: the login page isn't shown again
    assert client.get("/login").headers["location"] == "/"
    out = client.post("/logout", data={"csrf": token(system)})
    assert (out.status_code, out.headers["location"]) == (303, "/login")
    assert client.get("/system").status_code == 303
    # That login is ended on the server too. The one from the first page, whose cookie was
    # only thrown away, is still there.
    assert len(client.users.logins(client.users.all()[0].id)) == 1


@pytest.mark.parametrize(
    "target",
    [
        "//evil.example/",
        "https://evil.example/",
        "/\\evil.example",
        "\\\\evil.example",
        "/\t/evil.example",
        "/\n/evil.example",
        "/\r/evil.example",
        "/inputs\x00",
        "//[evil",
        "javascript:alert(1)",
        "evil",
    ],
)
def test_after_a_login_the_browser_only_goes_to_a_page_of_mycodo(client, target):
    set_up(client)
    client.cookies.clear()
    page = client.get("/login", params={"next": target})
    form = {"name": "kyle", "password": "correct horse", "next": target, "csrf": token(page)}
    assert client.post("/login", data=form).headers["location"] == "/"
    # Nor after the look is changed, which also goes back to where it was asked from
    page = client.get("/system")
    changed = client.post("/preferences", data={"theme": "dark", "back": target, "csrf": token(page)})
    assert changed.headers["location"] == "/"


@pytest.mark.parametrize("target", ["/system", "/inputs?x=1&y=%2F", "/inputs/abc#log"])
def test_after_a_login_the_browser_goes_to_the_page_it_asked_for(client, target):
    set_up(client)
    client.cookies.clear()
    page = client.get("/login", params={"next": target})
    form = {"name": "kyle", "password": "correct horse", "next": target, "csrf": token(page)}
    assert client.post("/login", data=form).headers["location"] == target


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
    assert '<script src="/static/vendor/htmx.min.js?v=' in page and '"includeIndicatorCSS": false' in page
    # An answer that's an error (nginx's own page while Mycodo restarts, say) is never put into a page
    assert '"noSwap": [204, 304, "4xx", "5xx"]' in page
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    # Nothing on a page runs or is styled from inside the page itself
    page = client.get("/system").text
    assert "<script>" not in page and "style=" not in page and "onclick" not in page


def test_on_a_phone_the_menu_is_away_until_its_button_opens_it(client):
    set_up(client)
    page = client.get("/system").text
    assert '<nav class="menu" id="menu"' in page and 'data-menu-toggle aria-controls="menu"' in page
    style = client.get("/static/app.css").text
    phone = style.split("@media (max-width: 700px) {")[1].split("\n}")[0]
    # The page has the whole width, and the button stays in sight and isn't covered by the menu
    assert '.menu, :root[data-menu="rail"] .menu { display: none; }' in phone
    assert ".top { position: sticky; top: 0; z-index: 21; }" in phone and "z-index: 20;" in phone
    # Without the script nothing would open it
    assert "@media (max-width: 700px) and (scripting: none)" in style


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
    # Every five seconds while the page is looked at (app.js asks, htmx fetches)
    assert 'hx-get="/live/daemon" hx-trigger="load, refresh" data-every="5"' in down.text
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
    # The menu is at the side for whoever chose nothing
    assert 'data-menu-place="side"' in page.text and '<option value="side" selected>' in page.text
    client.post("/preferences", data=form | {"menu_place": "top"})
    page = client.get("/system").text
    assert 'data-menu-place="top"' in page and '<option value="top" selected>' in page
    # Sent without it (from a page made before an update), it stays as chosen
    client.post("/preferences", data=form)
    assert 'data-menu-place="top"' in client.get("/system").text
    assert client.post("/preferences", data=form | {"menu_place": "bottom"}).status_code == 400
    # "As this device has it"
    client.post("/preferences", data=form | {"theme": "auto"})
    assert "data-theme" not in client.get("/system").text


def test_a_role_only_sees_what_it_may(client):
    set_up(client)
    guest = next(role for role in client.users.roles() if role.key == "guest")
    client.users.add("visitor", "another password", guest.id)
    client.cookies.clear()
    page = client.get("/login")
    form = {"name": "visitor", "password": "another password", "csrf": token(page)}
    # The login goes to a page the role may open: with none, one that says so
    assert client.post("/login", data=form).headers["location"] == "/"
    start = client.get("/")
    assert start.status_code == 200 and "Mycodo has no page that your role may open" in start.text
    assert "logged in as visitor, with the role Guest" in start.text
    # The daemon's state at the top is shown, and isn't a link to a page that would refuse
    assert '<span class="daemon" hx-get="/live/daemon"' in start.text and 'href="/system"' not in start.text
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


def test_the_browsers_cookie_lasts_as_long_as_the_login(client, monkeypatch):
    from datetime import timedelta

    from mycodo.services import users as users_module

    set_up(client)
    assert "set-cookie" not in client.get("/system").headers
    real = users_module.utcnow
    monkeypatch.setattr(users_module, "utcnow", lambda: real() + timedelta(days=20))
    # Used after 20 days: the login runs 30 days from now, and the cookie is sent again to last as long
    cookie = client.get("/system").headers["set-cookie"].lower()
    assert "mycodo_login=" in cookie and "max-age=2592000" in cookie and "httponly" in cookie
    assert "set-cookie" not in client.get("/system").headers


def test_the_first_page_after_refused_logins(client, caplog):
    page = client.get("/setup")
    form = {"name": "kyle", "password": "a guess", "csrf": token(page)}
    with caplog.at_level("WARNING", logger="mycodo.web"):
        for _ in range(5):
            assert client.post("/login", data=form).status_code == 401
    # Guessing shows in the web server's log, with where from. A name that isn't a user's isn't written
    # there: it may be a password that was typed into the wrong field.
    said = "A login as someone from 127.0.0.1 was refused: The username or the password isn't right"
    assert caplog.messages[0] == said
    assert "kyle" not in caplog.text
    # The Admin is made all the same. Logging in right away is refused, so the browser goes to the login page.
    made = client.post("/setup", data=form | {"password": "correct horse", "password_again": "correct horse"})
    assert (made.status_code, made.headers["location"]) == (303, "/login")
    assert [user.name for user in client.users.all()] == ["kyle"]
    waiting = client.post("/login", data=form | {"password": "correct horse"})
    assert waiting.status_code == 401 and "Too many wrong passwords" in waiting.text


def test_a_name_that_is_too_long_isnt_sent_back_whole(client):
    set_up(client)
    client.cookies.clear()
    page = client.get("/login")
    form = {"name": "x" * 5000, "password": "a guess", "csrf": token(page)}
    wrong = client.post("/login", data=form)
    assert wrong.status_code == 401 and "x" * 65 not in wrong.text and "x" * 64 in wrong.text


def test_an_address_that_isnt_a_page_says_so_as_a_page(client):
    # Without a login, and with one
    missing = client.get("/no-such-page")
    assert (
        missing.status_code == 404 and "<html" in missing.text and "There&#39;s no page at this address" in missing.text
    )
    set_up(client)
    missing = client.get("/no-such-page")
    assert missing.status_code == 404 and ">kyle<" in missing.text
    assert client.get("/static/no-such-file.css").status_code == 404
    # An address that only takes a form
    opened = client.get("/logout")
    assert opened.status_code == 405 and "This address isn&#39;t a page to open" in opened.text
    assert opened.headers["allow"] == "POST"


def test_a_form_sent_without_a_login_goes_to_the_login_page_and_not_back(client):
    set_up(client)
    client.cookies.clear()
    # A page is come back to after the login. What a form was sent to isn't one.
    assert client.get("/system?x=1").headers["location"] == "/login?next=%2Fsystem%3Fx%3D1"
    for path in ("/logout", "/preferences"):
        sent = client.post(path, data={})
        assert (sent.status_code, sent.headers["location"]) == (303, "/login")


def test_the_line_to_the_daemon_is_closed_when_the_web_server_stops(client, daemon):
    import asyncio

    async def run_and_stop():
        async with client.app.router.lifespan_context(client.app):
            assert not daemon.closed

    asyncio.run(run_and_stop())
    assert daemon.closed


def test_a_switch_that_takes_long_isnt_a_daemon_that_doesnt_run(tmp_path):
    import asyncio

    import httpx

    from mycodo.web.daemon import DaemonClient, DaemonDown, DaemonRefused

    def takes_long(request):
        raise httpx.ReadTimeout("", request=request)

    async def ask():
        line = DaemonClient(tmp_path / "daemon.sock")
        await line._client.aclose()
        line._client = httpx.AsyncClient(transport=httpx.MockTransport(takes_long), base_url="http://daemon")
        try:
            with pytest.raises(DaemonRefused, match="still at it") as refused:
                await line.switch("c", "on")
            assert refused.value.slow
            with pytest.raises(DaemonDown):
                await line._get("/devices")
        finally:
            await line.close()

    asyncio.run(ask())


def test_a_daemon_that_answers_with_an_error_counts_as_not_running(tmp_path, caplog):
    import asyncio

    from mycodo.web.daemon import DaemonClient, DaemonRefused

    async def ask():
        line = DaemonClient(tmp_path / "daemon.sock")

        async def refuses(path, **more):
            raise DaemonRefused("The daemon answered 500")

        line._get = refuses
        try:
            return await line.status()
        finally:
            await line.close()

    with caplog.at_level("WARNING", logger="mycodo.web"):
        assert asyncio.run(ask()) is None
    assert caplog.messages == ["The daemon couldn't say how it's doing: The daemon answered 500"]


def test_a_refused_login_is_logged_with_the_name_when_it_is_a_users(client, caplog):
    set_up(client)
    client.cookies.clear()
    page = client.get("/login")
    with caplog.at_level("WARNING", logger="mycodo.web"):
        client.post("/login", data={"name": " Kyle ", "password": "a guess", "csrf": token(page)})
        client.post("/login", data={"name": "My-Password-1", "password": "kyle", "csrf": token(page)})
    assert caplog.messages == [
        "A login as 'kyle' from 127.0.0.1 was refused: The username or the password isn't right",
        "A login as someone from 127.0.0.1 was refused: The username or the password isn't right",
    ]


def test_the_newest_values_are_asked_for_in_parts(tmp_path, caplog):
    import asyncio

    from mycodo.web import daemon as line_module
    from mycodo.web.daemon import DaemonClient, DaemonRefused

    asked = []

    async def ask():
        line = DaemonClient(tmp_path / "daemon.sock")

        async def answer(path, params=None, **more):
            ids = [one for _, one in params]
            asked.append(len(ids))
            if len(asked) == 2:
                raise DaemonRefused("The daemon answered 400")
            return {one: {"time": "now", "value": 1.0} for one in ids}

        line._get = answer
        try:
            return await line.latest([f"m{number}" for number in range(450)])
        finally:
            await line.close()

    with caplog.at_level("WARNING", logger="mycodo.web"):
        found = asyncio.run(ask())
    # An address only takes so many IDs: 450 are three requests. A part that's refused is left out, and said.
    assert asked == [line_module.LATEST_AT_ONCE, line_module.LATEST_AT_ONCE, 50]
    assert len(found) == 250 and "m0" in found and "m200" not in found and "m449" in found
    assert caplog.messages == ["The daemon didn't give the newest values: The daemon answered 400"]


def test_a_browser_keeps_a_token_of_its_own_to_be_known_by(client):
    set_up(client)
    # Set with the first login, the one the first page does: kept for more than a year, never read by a
    # script, and only sent to the login
    cookies = {cookie.name: cookie for cookie in client.cookies.jar}
    kept = cookies["mycodo_browser"]
    assert kept.path == "/login" and len(kept.value) >= 32
    client.post("/logout", data={"csrf": token(client.get("/system"))})
    # Logging out doesn't take it away
    assert "mycodo_browser" in {cookie.name for cookie in client.cookies.jar}
    # Someone else uses up the tries strangers have at the name
    stranger = Browser(client.app)
    page = stranger.get("/login")
    form = {"name": "kyle", "password": "a guess", "csrf": token(page)}
    assert [stranger.post("/login", data=form).status_code for _ in range(6)] == [401] * 6
    assert "Too many wrong passwords" in stranger.post("/login", data=form | {"password": "correct horse"}).text
    stranger.close()
    # The browser the user is known in still gets in
    page = client.get("/login")
    done = client.post("/login", data={"name": "kyle", "password": "correct horse", "csrf": token(page)})
    assert done.status_code == 303
    cookie = [line for line in done.headers.get_list("set-cookie") if line.startswith("mycodo_browser=")][0].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/login" in cookie
    assert "max-age=34560000" in cookie and kept.value.lower() in cookie
