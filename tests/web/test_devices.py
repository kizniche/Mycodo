"""The pages for devices: the list, adding one, a device's own page, and the parts that keep themselves up to date."""

import asyncio
import re
import socket
import time

import httpx
import pytest
import uvicorn
from argon2 import PasswordHasher

from mycodo.config import Config
from mycodo.registry import Registry
from mycodo.services import DeviceService, UserService
from mycodo.web.app import create_app
from mycodo.web.cli import _Server
from mycodo.web.daemon import DaemonDown, DaemonRefused
from mycodo.web.devices import clock, number, plain

from ..conftest import REGULATOR
from .conftest import Browser

QUICK = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)

# An Input with an option of each sort a page has to deal with
GAUGE = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "gauge",
    "name": "Gauge",
    "manufacturer": "Acme",
    "description": "How full a tank is.",
    "links": {"datasheet": "https://example.com/gauge.pdf", "notes": "javascript:alert(1)"},
    "interfaces": ["i2c"],
    "period": 20,
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "celsius"},
        {"channel": 1, "kind": "humidity", "unit": "percent"},
    ],
    "options": [
        {"id": "i2c", "type": "i2c", "addresses": ["0x48", "0x49"], "default": {"address": "0x48"}, "required": True},
        {"id": "label", "type": "text", "label": "Tank", "max_length": 20, "required": True},
        {"id": "samples", "type": "integer", "label": "Samples", "min": 1, "max": 64, "default": 4,
         "help": "How many readings are averaged."},
        {"id": "mode", "type": "select", "label": "Mode", "choices": ["fast", "exact"], "default": "fast"},
        {"id": "settle", "type": "duration", "label": "Settling time", "default": 2,
         "show_if": {"option": "mode", "equals": "exact"}},
        {"id": "heater", "type": "boolean", "label": "Heater", "default": False, "advanced": True},
        {"id": "key", "type": "secret", "label": "Key"},
        {"id": "formula", "type": "code", "label": "Formula"},
        {"id": "source", "type": "measurement", "label": "Compensate with"},
        {"id": "plan", "type": "method", "label": "Follows"},
        {"id": "target", "type": "measurement_value", "of": "source", "label": "Target"},
    ],
}


class Gauge(Input):
    def measure(self):
        return {0: 21.0, 1: 40.0}
"""

RUNNING = {"state": "running", "message": "", "errors": 0, "last_measured_at": None, "last_values": {}}


class Daemon:
    """The daemon as the pages see it: what a test says it knows."""

    def __init__(self):
        self.up = True
        self.states, self.values, self.lines = {}, {}, {}
        self.reloaded, self.news = [], []
        # What it keeps of the place of each run
        self.kept_runs = {}
        # How sending messages goes, which tests were sent, and why one can't be
        self.sending, self.tested, self.cant_send = {}, [], ""
        self.measured = {"0": 21.0, "1": 40.0}

    async def status(self):
        measurements = {"store_reachable": True, "waiting": 0}
        return {"devices": {}, "measurements": measurements, "loop_delay": 0.001} if self.up else None

    async def devices(self):
        return dict(self.states) if self.up else {}

    async def device(self, device_id):
        return self.states.get(device_id) if self.up else None

    async def latest(self, measurement_ids):
        return {one: self.values[one] for one in measurement_ids if one in self.values} if self.up else {}

    async def reload(self, device_id):
        self.reloaded.append(device_id)

    async def notifications(self, changed=False):
        if changed:
            self.reloaded.append("notifications")
        return dict(self.sending) if self.up else None

    async def test_notification(self, way):
        self.tested.append(way)
        if not self.up:
            raise DaemonDown()
        if self.cant_send:
            raise DaemonRefused(self.cant_send)

    async def units_changed(self, device_id):
        self.reloaded.append(("units of", device_id))

    async def method_changed(self, method_id):
        self.reloaded.append(("method", method_id))

    async def runs(self):
        return self.kept_runs

    async def reload_actions(self, device_id):
        # Told of a device's Actions only: the device itself isn't started again
        self.reloaded.append(("actions of", device_id))

    async def measure(self, device_id, takes=0.0):
        self.takes = takes
        if isinstance(self.measured, Exception):
            raise self.measured
        return self.measured

    async def log(self, device_id):
        return self.lines.get(device_id, [])

    async def pins(self, levels=False):
        return getattr(self, "pin_list", None) if self.up else None

    async def bus(self, bus, path=None):
        """``answers`` is what's on the bus, or an error; what was asked is in ``asked``."""
        if not self.up:
            raise DaemonDown
        self.asked = (bus, path)
        if isinstance(self.answers, Exception):
            raise self.answers
        return {"bus": bus, "found": [], "drivers": {}, "unasked": [], "in_use": {}, "held_low": False} | self.answers

    # An Output's channels: ``channel_states`` is what the daemon says each is at, by channel ID.
    # ``switched`` and ``held`` are what was asked; ``refuse`` is what the next one is refused with.

    async def channels(self):
        return dict(getattr(self, "channel_states", {})) if self.up else {}

    async def switch(self, channel_id, state=None, amount=None, duration=None, by=""):
        return self._channel_change("switched", channel_id, state=state, amount=amount, duration=duration, by=by)

    async def hold(self, channel_id, hold, by=""):
        return self._channel_change("held", channel_id, hold=hold, by=by)

    async def override(self, channel_id, state=None, amount=None, duration=None, by="", despite=()):
        asked = {"state": state, "amount": amount, "duration": duration, "by": by, "despite": list(despite)}
        return self._channel_change("overridden", channel_id, **asked)

    async def give_back(self, channel_id):
        return self._channel_change("given_back", channel_id)

    async def allow(self, channel_id):
        return self._channel_change("allowed", channel_id)

    def _channel_change(self, kind, channel_id, **asked):
        if not self.up:
            raise DaemonDown
        refused = getattr(self, "refuse", None)
        if refused is not None:
            self.refuse = None
            raise refused
        self.__dict__.setdefault(kind, []).append((channel_id, asked))
        states = self.__dict__.setdefault("channel_states", {})
        found = dict(states.get(channel_id, {"channel": channel_id}))
        if kind == "switched":
            on = asked["state"] == "on" or (asked["amount"] or 0) > 0
            found |= {"state": "on" if on else "off", "amount": asked["amount"], "by": asked["by"]}
        elif kind == "held":
            found |= {"hold": asked["hold"], "hold_by": asked["by"] if asked["hold"] else ""}
        states[channel_id] = found
        return found

    async def events(self):
        if not self.up:
            raise DaemonDown
        for event in self.news:
            yield event

    # Commands, Actions run by hand and the clock: ``asked`` is what the pages asked for, in order, and
    # ``refuse`` is what the next one is refused with.

    def _asked_for(self, *what):
        if not self.up:
            raise DaemonDown
        refused = getattr(self, "refuse", None)
        if refused is not None:
            self.refuse = None
            raise refused
        self.__dict__.setdefault("asked_for", []).append(what)

    async def command(self, device_id, command, fields, by=""):
        self._asked_for("command", device_id, command, dict(fields), by)
        return getattr(self, "says", "Done")

    async def run_actions(self, device_id, which="", by=""):
        self._asked_for("list", device_id, which, by)
        return getattr(self, "starts", True)

    async def run_action(self, action_id, by=""):
        self._asked_for("action", action_id, by)

    async def clock_is_right(self, by=""):
        self._asked_for("clock", by)
        return True


@pytest.fixture
def daemon():
    return Daemon()


@pytest.fixture
def client(database, daemon, tmp_path, write_module):
    registry = Registry.with_builtin()
    registry.add_file(write_module(GAUGE, "gauge.py"))
    registry.add_file(write_module(REGULATOR, "regulator.py"))
    assert registry.problems == {}
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    app = create_app(config, database=database, daemon=daemon, hasher=QUICK, registry=registry)
    client = Browser(app)
    client.users = UserService(database, hasher=QUICK)
    client.devices = DeviceService(database, registry)
    client.registry = registry
    client.users.create_first_admin("kyle", "correct horse")
    log_in(client, "kyle", "correct horse")
    yield client
    client.close()


def token(page):
    return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)


def log_in(client, name, password):
    client.cookies.clear()
    page = client.get("/login")
    form = {"name": name, "password": password, "csrf": token(page)}
    assert client.post("/login", data=form).status_code == 303
    # Any page in the frame carries the login's token: one that isn't a page does too
    client.csrf = token(client.get("/no-such-page"))


def as_role(client, key):
    """Log the browser in as a new user with one of the built-in roles."""
    role = next(role for role in client.users.roles() if role.key == key)
    client.users.add(key, "another password", role.id)
    log_in(client, key, "another password")


def add(client, module="gauge"):
    added = client.post("/inputs/add", data={"csrf": client.csrf, "module": module})
    assert added.status_code == 303
    return client.devices.get(added.headers["location"].split("/")[2].split("?")[0])


def settings(client, **changes):
    """A device page's form as a browser sends it for a Gauge, with what a test changes."""
    form = {
        "csrf": client.csrf,
        "name": "Tank 1",
        "period": "20",
        "log_level": "info",
        "shown.i2c": "1",
        "option.i2c.bus": "1",
        "option.i2c.address": "0x49",
        "shown.label": "1",
        "option.label": "North",
        "shown.samples": "1",
        "option.samples": "8",
        "shown.mode": "1",
        "option.mode": "fast",
        "shown.heater": "1",
        "shown.key": "1",
        "option.key": "",
        "shown.formula": "1",
        "option.formula": "",
        "shown.source": "1",
    }
    return form | changes


def test_the_list_and_adding_a_device_from_a_module(client):
    empty = client.get("/inputs")
    assert empty.status_code == 200 and "Nothing here yet" in empty.text and 'href="/inputs/add"' in empty.text
    # The modules Mycodo has for this kind of device, with what each is for. Not the Function.
    listed = client.get("/inputs/add")
    for name in ("CPU load", "HTU21D", "TMP006", "Gauge"):
        assert f"<h2>{name}</h2>" in listed.text
    assert "How full a tank is." in listed.text and "Regulator" not in listed.text
    # One a user added is marked, and what it talks over
    assert '<span class="tag">I2C</span>' in listed.text and "added by you" in listed.text
    # Searching: every word has to be in the name, the maker or what it's for
    found = client.get("/inputs/add", params={"q": "acme tank"})
    assert "<h2>Gauge</h2>" in found.text and "CPU load" not in found.text
    assert "No module matches that." in client.get("/inputs/add", params={"q": "barometer"}).text
    # As htmx asks while the user types: the list alone
    part = client.get("/inputs/add", params={"q": "humidity"}, headers={"HX-Request": "true"})
    assert "<html" not in part.text and "<h2>HTU21D</h2>" in part.text and "TMP006" not in part.text

    device = add(client)
    assert (device.kind, device.module, device.name, device.enabled) == ("input", "gauge", "Gauge", False)
    page = client.get(f"/inputs/{device.id}?added=1")
    assert page.status_code == 200 and "The Input is added. Set it up below, then activate it." in page.text
    row = client.get("/inputs").text
    assert f'href="/inputs/{device.id}"' in row and ">Inactive<" in row
    # A module there isn't, and a form from somewhere else
    assert client.post("/inputs/add", data={"csrf": client.csrf, "module": "no_such"}).status_code == 400
    assert client.post("/inputs/add", data={"module": "gauge"}).status_code == 403
    assert len(client.devices.all("input")) == 1


def test_a_devices_page_is_drawn_from_what_its_module_declares(client):
    device = add(client)
    page = client.get(f"/inputs/{device.id}").text
    # A field for each option, with the module's label, help and default
    assert 'name="option.label"' in page and ">Tank" in page
    assert 'name="option.samples" value="4"' in page and "How many readings are averaged." in page
    assert '<option value="fast" selected>fast</option>' in page and '<option value="exact">exact</option>' in page
    assert 'name="option.i2c.address"' in page and '<option value="0x48" selected>0x48</option>' in page
    # A key's field is kept as it is when the form is drawn again: what's typed in it is never sent back
    assert '<input type="password" id="secret-key" hx-preserve name="option.key"' in page
    # Shown only when another option says so
    assert "option.settle" not in page
    # Folded away
    assert re.search(r'<details class="advanced"[^>]*>\s*<summary>Advanced</summary>.*option\.heater', page, re.S)
    # A value of a measurement can't be typed before that's chosen: its unit is that one's
    assert "Target" in page and "Choose the measurement first." in page
    # A method is chosen from those there are: none yet
    assert "Follows" in page and '<option value="">Choose a method</option>' in page
    # A measurement of another device is chosen from those there are: none yet
    assert "Compensate with" in page and '<option value="">Choose a measurement</option>' in page
    # A field that can't be changed doesn't say it's on the form, so it's never read from it
    assert 'name="shown.target"' not in page and 'name="shown.source"' in page
    # What the device is, from the module: links are only made of addresses of the web
    assert "How full a tank is." in page and 'href="https://example.com/gauge.pdf"' in page
    assert "javascript:alert(1)" in page and 'href="javascript:' not in page
    # The period, and the measurements with the units each can be shown in
    assert 'name="period" value="20"' in page
    temperature = device.measurements[0].id
    assert f'name="unit.{temperature}"' in page and "Fahrenheit" in page and "Kelvin" in page

    # An option that shows others: the fields are drawn again for what's typed so far, and nothing is saved
    assert 'hx-post="/inputs/' + device.id + '/form"' in page
    part = client.post(f"/inputs/{device.id}/form", data=settings(client, **{"option.mode": "exact"}))
    assert part.status_code == 200 and "<html" not in part.text
    assert 'name="option.settle" value="2"' in part.text and 'value="North"' in part.text
    assert client.devices.get(device.id).options["mode"] == "fast"


def test_saving_a_device_checks_what_was_typed_and_tells_the_daemon(client, daemon):
    device = add(client)
    saved = client.post(f"/inputs/{device.id}", data=settings(client, **{"option.key": "s3cret-key"}))
    assert (saved.status_code, saved.headers["location"]) == (303, f"/inputs/{device.id}?saved=1")
    now = client.devices.get(device.id, secrets=True)
    assert (now.name, now.period) == ("Tank 1", 20.0)
    assert now.options["i2c"]["bus"] == 1 and now.options["i2c"]["address"] == "0x49"
    assert (now.options["label"], now.options["samples"], now.options["mode"]) == ("North", 8, "fast")
    assert now.options["heater"] is False and now.options["key"] == "s3cret-key"
    # The daemon takes the device up with its new settings
    assert daemon.reloaded == [device.id]
    page = client.get(f"/inputs/{device.id}?saved=1").text
    assert "Saved." in page
    # A password or key is never sent to a page: it says one is saved, and an empty field keeps it
    assert "s3cret-key" not in page and "Saved. Leave empty to keep it." in page
    client.post(f"/inputs/{device.id}", data=settings(client, **{"shown.heater": "1", "option.heater": "1"}))
    again = client.devices.get(device.id, secrets=True)
    assert again.options["key"] == "s3cret-key" and again.options["heater"] is True

    # What's wrong is said at its field, with everything that was typed kept, and nothing is saved
    daemon.reloaded.clear()
    wrong = client.post(
        f"/inputs/{device.id}",
        data=settings(client, name="Tank 2", **{"option.samples": "100", "option.label": "x" * 30}),
    )
    assert wrong.status_code == 400 and "Not saved: see what&#39;s marked below." in wrong.text
    assert 'name="option.samples" value="100"' in wrong.text and "less than or equal to 64" in wrong.text
    assert "at most 20 characters" in wrong.text and 'value="Tank 2"' in wrong.text
    assert wrong.text.count('class="field invalid"') == 2
    assert client.devices.get(device.id).name == "Tank 1" and daemon.reloaded == []
    for typed, said in (("many", "valid integer"), ("", None)):
        answer = client.post(f"/inputs/{device.id}", data=settings(client, **{"option.samples": typed}))
        assert (answer.status_code == 400 and said in answer.text) if said else answer.status_code == 303
    # No value: the option has none, and isn't a required one
    assert client.devices.get(device.id).options["samples"] is None
    # The period, and a name
    wrong_ones = (
        ({"period": "often"}, "A number of seconds is needed"),
        ({"period": ""}, "A number of seconds"),
        ({"period": "-5"}, "The period is a number of seconds above 0"),
        ({"name": " "}, "needs a name"),
    )
    for change, said in wrong_ones:
        answer = client.post(f"/inputs/{device.id}", data=settings(client, **change))
        assert answer.status_code == 400 and said in answer.text
    # More: what the device logs, and a wait before its first measurement
    more = settings(client, log_level="debug", start_offset="2.5")
    assert client.post(f"/inputs/{device.id}", data=more).status_code == 303
    now = client.devices.get(device.id)
    assert (now.log_level, now.start_offset) == ("debug", 2.5)
    assert client.post(f"/inputs/{device.id}", data=settings(client, start_offset="")).status_code == 303
    assert client.devices.get(device.id).start_offset is None


def test_activating_needs_what_the_device_cant_run_without(client, daemon):
    device = add(client)
    refused = client.post(f"/inputs/{device.id}/active", data={"csrf": client.csrf, "active": "on"})
    assert refused.status_code == 400 and "Not activated: set what&#39;s marked below first." in refused.text
    assert "Needed before the device can be activated" in refused.text
    assert not client.devices.get(device.id).enabled and daemon.reloaded == []
    client.post(f"/inputs/{device.id}", data=settings(client))
    daemon.reloaded.clear()
    done = client.post(f"/inputs/{device.id}/active", data={"csrf": client.csrf, "active": "on", "back": "/inputs"})
    assert (done.status_code, done.headers["location"]) == (303, "/inputs")
    assert client.devices.get(device.id).enabled and daemon.reloaded == [device.id]
    # An active device can't be saved without them either
    wrong = client.post(f"/inputs/{device.id}", data=settings(client, **{"option.label": ""}))
    assert wrong.status_code == 400 and "The device is active and can&#39;t run without this" in wrong.text
    # Back to its own page, and never to another site
    back = {"csrf": client.csrf, "active": "off", "back": "https://evil.example/"}
    assert client.post(f"/inputs/{device.id}/active", data=back).headers["location"] == f"/inputs/{device.id}"
    assert not client.devices.get(device.id).enabled


def test_how_a_device_is_doing_and_its_newest_values(client, daemon):
    device = add(client)
    client.post(f"/inputs/{device.id}", data=settings(client))
    temperature, humidity = (one.id for one in device.measurements)
    # Not active: the daemon isn't asked, and there are no values
    row = client.get(f"/inputs/{device.id}/row")
    assert row.status_code == 200 and row.text.lstrip().startswith("<tr") and "<html" not in row.text
    assert ">Inactive<" in row.text
    client.post(f"/inputs/{device.id}/active", data={"csrf": client.csrf, "active": "on"})
    # Active, and the daemon doesn't know it (it isn't running, or hasn't taken it up yet)
    assert ">Not running<" in client.get(f"/inputs/{device.id}/row").text
    daemon.states[device.id] = RUNNING
    daemon.values = {
        temperature: {"time": "2026-12-20T08:00:05+00:00", "value": 21.456},
        humidity: {"time": "2026-12-20T08:00:05+00:00", "value": 40.0},
    }
    row = client.get(f"/inputs/{device.id}/row").text
    assert ">Running<" in row and "<b>21.46</b> °C" in row and "<b>40.00</b> %" in row
    # The part of the device's own page, with when each value is from: in UTC until the page's script
    # puts it in the time of whoever is looking
    state = client.get(f"/inputs/{device.id}/state").text
    assert '<time class="muted small" datetime="2026-12-20T08:00:05+00:00">08:00:05 UTC</time>' in state
    # Both ask for themselves again when the daemon says something happened to the device
    page = client.get(f"/inputs/{device.id}").text
    assert f'data-device="{device.id}" data-on="status measurements" hx-get="/inputs/{device.id}/state"' in page
    assert f'data-device="{device.id}" data-on="log" hx-get="/inputs/{device.id}/log"' in page

    # A device in error says why, on the list and on its page
    daemon.states[device.id] = RUNNING | {"state": "error", "message": "Nothing answers at 0x49 on bus 1", "errors": 3}
    daemon.states[device.id]["next_try_at"] = "2026-12-20T08:00:30+00:00"
    assert "Nothing answers at 0x49 on bus 1" in client.get("/inputs").text
    state = client.get(f"/inputs/{device.id}/state").text
    assert ">Error<" in state and "3 failures since it started" in state and 'role="alert"' in state
    assert 'Tried again at <time datetime="2026-12-20T08:00:30+00:00">08:00:30 UTC</time>' in state

    # A measurement shown in another unit, named, or not recorded
    changed = {
        "csrf": client.csrf,
        f"name.{temperature}": "Tank water",
        f"enabled.{temperature}": "1",
        f"unit.{temperature}": "fahrenheit",
        f"name.{humidity}": "",
    }
    daemon.reloaded.clear()
    saved = client.post(f"/inputs/{device.id}/measurements", data=changed)
    assert (saved.status_code, saved.headers["location"]) == (303, f"/inputs/{device.id}?saved=1#measurements")
    now = client.devices.get(device.id).measurements
    assert (now[0].name, now[0].display_unit, now[0].enabled, now[1].enabled) == (
        "Tank water",
        "fahrenheit",
        True,
        False,
    )
    assert daemon.reloaded == [device.id]
    row = client.get(f"/inputs/{device.id}/row").text
    assert "Tank water" in row and "<b>70.62</b> °F" in row and "40.00" not in row
    wrong = client.post(f"/inputs/{device.id}/measurements", data=changed | {f"unit.{temperature}": "percent"})
    assert wrong.status_code == 400 and "can&#39;t be shown in percent" in wrong.text

    # The device's newest log lines, the newest first, and never as markup
    daemon.lines[device.id] = [
        {"time": "2026-12-20T08:00:00+00:00", "level": "info", "message": "Gauge: started"},
        {"time": "2026-12-20T08:00:05+00:00", "level": "error", "message": "Gauge: <b>no answer</b>"},
    ]
    log = client.get(f"/inputs/{device.id}/log").text
    assert log.index("no answer") < log.index("started") and "&lt;b&gt;no answer&lt;/b&gt;" in log
    assert '<div class="line error">' in log and "<html" not in log
    daemon.lines.clear()
    assert "No lines since the daemon started." in client.get(f"/inputs/{device.id}/log").text


def test_measuring_now(client, daemon):
    device = add(client)
    # As htmx sends it: the login's token in a header
    sent = {"X-CSRF-Token": client.csrf, "HX-Request": "true"}
    done = client.post(f"/inputs/{device.id}/measure", headers=sent)
    assert done.status_code == 200 and "<html" not in done.text and "Measured just now:" in done.text
    # As the module reported them, by channel
    assert "Temperature</span> <b>21.00</b> °C" in done.text and "Humidity</span> <b>40.00</b> %" in done.text
    daemon.measured = DaemonRefused("OSError: I2C bus error")
    failed = client.post(f"/inputs/{device.id}/measure", headers=sent)
    assert failed.status_code == 200 and "It didn't measure:" in failed.text and "OSError: I2C bus error" in failed.text
    daemon.measured = DaemonDown()
    assert (
        "The daemon isn&#39;t running, so nothing can be measured"
        in client.post(f"/inputs/{device.id}/measure", headers=sent).text
    )
    assert client.post(f"/inputs/{device.id}/measure").status_code == 403


def test_deleting_a_device_says_what_uses_it(client, daemon):
    device = add(client)
    asked = client.get(f"/inputs/{device.id}/delete")
    assert asked.status_code == 200 and "Delete Gauge?" in asked.text and 'name="clear"' not in asked.text
    # Something that uses one of its measurements
    chosen = {"measurement": {"measurement": device.measurements[0].id}}
    regulator = client.devices.add("function", "test_regulator", options=chosen)
    asked = client.get(f"/inputs/{device.id}/delete")
    assert "used by these" in asked.text and f"<li>{regulator.name}" in asked.text and 'name="clear"' in asked.text
    # Asked without that (something started using it after the page was shown): asked again, with it
    again = client.post(f"/inputs/{device.id}/delete", data={"csrf": client.csrf})
    assert again.status_code == 409 and f"<li>{regulator.name}" in again.text
    assert client.devices.get(device.id).name == "Gauge"
    done = client.post(f"/inputs/{device.id}/delete", data={"csrf": client.csrf, "clear": "1"})
    assert (done.status_code, done.headers["location"]) == (303, "/inputs")
    assert client.devices.all("input") == [] and daemon.reloaded == [device.id]
    assert client.devices.get(regulator.id).options["measurement"] is None
    # It's gone: its page says so as a page
    gone = client.get(f"/inputs/{device.id}")
    assert gone.status_code == 404 and "There&#39;s no such Input" in gone.text
    # A device of another kind isn't one of these pages'
    assert client.get(f"/inputs/{regulator.id}").status_code == 404
    assert client.post(f"/inputs/{regulator.id}/delete", data={"csrf": client.csrf}).status_code == 404


def test_what_each_role_may_do_with_devices(client, daemon):
    device = add(client)
    client.post(f"/inputs/{device.id}", data=settings(client, **{"option.formula": "value * 2"}))
    assert client.devices.get(device.id).options["formula"] == "value * 2"

    # An Editor changes settings and runs devices, and doesn't change code: the field is shown and isn't one
    as_role(client, "editor")
    page = client.get(f"/inputs/{device.id}").text
    assert "Your role can't change code." in page and 'name="option.formula"' not in page
    saved = client.post(f"/inputs/{device.id}", data=settings(client, **{"option.formula": "import os"}))
    assert saved.status_code == 303 and client.devices.get(device.id).options["formula"] == "value * 2"
    assert client.post(f"/inputs/{device.id}/active", data={"csrf": client.csrf, "active": "on"}).status_code == 303

    # A Monitor sees everything and changes nothing
    as_role(client, "monitor")
    listed = client.get("/inputs").text
    assert "Tank 1" in listed and 'href="/inputs/add"' not in listed
    assert "Deactivate" not in listed
    page = client.get(f"/inputs/{device.id}").text
    assert (
        "<fieldset disabled>" in page
        and 'class="primary">Save<' not in page.split("<main>")[1]
        and "Measure now" not in page
        and "Delete this" not in page
    )
    sent = {"csrf": client.csrf}
    for path in ("", "/form", "/measurements", "/active", "/measure", "/delete"):
        assert client.post(f"/inputs/{device.id}{path}", data=sent).status_code == 403, path
    assert client.get("/inputs/add").status_code == 403 and client.get(f"/inputs/{device.id}/delete").status_code == 403
    assert client.post("/inputs/add", data=sent | {"module": "gauge"}).status_code == 403
    assert client.devices.get(device.id).enabled

    # A Guest sees none of it, and neither does a browser that isn't logged in
    as_role(client, "guest")
    for path in ("/inputs", f"/inputs/{device.id}", f"/inputs/{device.id}/row", "/live/events"):
        assert client.get(path).status_code == 403, path
    client.cookies.clear()
    assert client.get("/inputs").headers["location"] == "/login?next=%2Finputs"
    part = client.get(f"/inputs/{device.id}/row", headers={"HX-Request": "true"})
    assert (part.status_code, part.headers["hx-redirect"]) == (401, "/login")


def test_the_web_server_stops_while_a_page_is_open(client, daemon):
    """As the mycodo-web command runs it, on a TCP socket so it runs everywhere."""

    async def events():
        yield {"type": "status", "device": "a"}
        await asyncio.Event().wait()

    daemon.events = events

    async def stop():
        app = client._client._transport.app
        with socket.create_server(("127.0.0.1", 0)) as listener:
            server = _Server(uvicorn.Config(app, log_config=None))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            address = f"http://127.0.0.1:{listener.getsockname()[1]}/live/events"
            lines = []
            async with (
                httpx.AsyncClient(timeout=10, cookies=dict(client.cookies)) as browser,
                browser.stream("GET", address) as page,
            ):
                assert page.status_code == 200
                async for line in page.aiter_lines():
                    lines.append(line)
                    if line.startswith("data"):
                        began, server.should_exit = time.monotonic(), True
            await asyncio.wait_for(serving, 10)
            return lines, time.monotonic() - began

    lines, took = asyncio.run(stop())
    # It isn't the daemon that stopped, so the page isn't told that it did
    assert [line for line in lines if line] == ["retry: 5000", "event: status", 'data: {"device": "a"}']
    assert took < 3
    # One that asks while it stops is let go of too
    assert client.get("/live/events").text == "retry: 5000\n\n"


def test_what_happens_in_the_daemon_reaches_the_pages_as_it_happens(client, daemon):
    daemon.news = [
        {"type": "status", "device": "a", "state": "error", "message": "No answer"},
        {"type": "measurements", "device": "b", "points": [{"measurement": "m", "time": "now", "value": 21.5}]},
        {"type": "log", "device": "a", "level": "error", "message": "The key is s3cret"},
        {"type": "something-new", "device": "a"},
    ]
    stream = client.get("/live/events")
    assert stream.status_code == 200 and stream.headers["content-type"].startswith("text/event-stream")
    # nginx passes each line on as it comes
    assert stream.headers["x-accel-buffering"] == "no" and stream.headers["cache-control"] == "no-cache"
    # Only which device and what kind of news: the page then asks for the part that shows it
    assert stream.text == (
        "retry: 5000\n\n"
        'event: status\ndata: {"device": "a"}\n\n'
        'event: measurements\ndata: {"device": "b"}\n\n'
        'event: log\ndata: {"device": "a"}\n\n'
        # The daemon's stream ended: said, and the browser asks again later
        'event: daemon\ndata: {"running": false}\n\n'
    )
    daemon.up = False
    assert client.get("/live/events").text == 'retry: 5000\n\nevent: daemon\ndata: {"running": false}\n\n'
    # The list says so too
    assert "The daemon isn't running, so nothing is being measured." in client.get("/inputs").text


@pytest.mark.parametrize(
    "value, text",
    [
        (1013.25, "1,013"),
        (123.456, "123.5"),
        (21.456, "21.46"),
        (1.0, "1.00"),
        (0.5123, "0.512"),
        (0.00012345, "0.000123"),
        (0, "0"),
        (-5.25, "-5.25"),
        (-1234.5, "-1,234"),
    ],
)
def test_a_value_reads_well_whatever_its_size(value, text):
    assert number(value) == text


def test_a_time_before_the_pages_script_has_run():
    assert clock("2026-12-20T08:00:05.123456+00:00") == "08:00:05 UTC"
    assert clock("not a time") == "not a time"


def custom_role(client, database, name, *permissions):
    """Log the browser in as a user whose role has just these permissions."""
    from mycodo.db import Role, RolePermission

    with database.write() as session:
        role = Role(name=name, permissions=[RolePermission(permission=one) for one in permissions])
        session.add(role)
        session.flush()
        role_id = role.id
    client.users.add(name.lower(), "another password", role_id)
    log_in(client, name.lower(), "another password")


def test_limits_on_what_a_device_is_set_to(client):
    device = add(client)
    client.post(f"/inputs/{device.id}", data=settings(client))
    # A period so short that the device would keep everything busy with itself
    short = client.post(f"/inputs/{device.id}", data=settings(client, period="0.01"))
    assert short.status_code == 400 and "The period is at least 0.1 seconds" in short.text
    long_name = client.post(f"/inputs/{device.id}", data=settings(client, name="x" * 101))
    assert long_name.status_code == 400 and "A device&#39;s name has at most 100 characters" in long_name.text
    # A number is shown in its field with every digit it has, so saving the page again doesn't change it
    for typed, shown in (("100000.5", "100000.5"), ("1234567", "1234567"), ("0.1", "0.1"), ("15", "15")):
        assert client.post(f"/inputs/{device.id}", data=settings(client, period=typed)).status_code == 303
        assert f'name="period" value="{shown}"' in client.get(f"/inputs/{device.id}").text
    assert (plain(20.0), plain(2.5), plain(1234567.0), plain(100000.5)) == ("20", "2.5", "1234567", "100000.5")


def test_an_input_that_listens_isnt_offered_to_measure_now(client):
    shown = {}
    for module in ("system_cpu_load", "gpio_switch"):
        device = client.devices.add("input", module)
        client.devices.update(device.id, options={"pin": "17"} if module == "gpio_switch" else {}, enabled=True)
        shown[module] = ">Measure now<" in client.get(f"/inputs/{device.id}").text
    assert shown == {"system_cpu_load": True, "gpio_switch": False}


def test_measurements_are_changed_all_or_none_and_the_daemon_hears_what_matters_to_it(client, daemon):
    device = add(client)
    temperature, humidity = (one.id for one in device.measurements)
    sent = {
        "csrf": client.csrf,
        f"name.{temperature}": "Water",
        f"enabled.{temperature}": "1",
        f"unit.{temperature}": "fahrenheit",
        f"name.{humidity}": "Air",
        f"enabled.{humidity}": "1",
    }
    # The second one's unit is wrong: the first isn't changed either
    wrong = client.post(f"/inputs/{device.id}/measurements", data=sent | {f"unit.{humidity}": "celsius"})
    assert wrong.status_code == 400
    assert [(one.name, one.display_unit) for one in client.devices.get(device.id).measurements] == [("", None)] * 2
    # The device isn't taken up again for a name or the unit it's shown in, which the daemon is only told
    assert client.post(f"/inputs/{device.id}/measurements", data=sent).status_code == 303
    assert daemon.reloaded == [("units of", device.id)]
    daemon.reloaded.clear()
    del sent[f"enabled.{humidity}"]
    assert client.post(f"/inputs/{device.id}/measurements", data=sent).status_code == 303
    assert daemon.reloaded == [device.id] and not client.devices.get(device.id).measurements[1].enabled


def test_a_measurement_is_rescaled_on_a_page_of_its_own(client, daemon):
    device = add(client)
    temperature = device.measurements[0].id
    here = f"/inputs/{device.id}/measurements/{temperature}/rescale"
    assert f'href="{here}">Rescale</a>' in client.get(f"/inputs/{device.id}").text
    page = client.get(here).text
    assert "The device reports: Temperature, Celsius (°C)" in page and "Do Not Rescale" in page
    # Its fields come with the method
    assert "Unscaled Unit Min" not in page
    typed = {"csrf": client.csrf, "shown.method": "1", "option.method": "linear"}
    again = client.post(f"{here}/form", data=typed).text
    assert "Unscaled Unit Min" in again and "Equation</label>" not in again and f'hx-post="{here}/form"' in again
    fields = {"from_min": "0", "from_max": "10", "to_min": "1", "to_max": "", "kind": "humidity", "unit": "percent"}
    for name, value in fields.items():
        typed |= {f"shown.{name}": "1", f"option.{name}": value}
    refused = client.post(here, data=typed)
    assert refused.status_code == 400 and "A value is needed" in refused.text and 'value="10"' in refused.text
    assert daemon.reloaded == []
    saved = client.post(here, data=typed | {"option.to_max": "0"})
    assert saved.status_code == 303 and saved.headers["location"] == f"/inputs/{device.id}?saved=1#measurements"
    assert daemon.reloaded == [device.id]
    one = client.devices.get(device.id).measurements[0]
    assert (one.kind, one.transform["from"], one.transform["to"]) == ("humidity", [0, 10], [1, 0])
    assert "0 to 10 becomes 1 to 0" in client.get(f"/inputs/{device.id}").text
    # What it measured just now is what it reports
    assert "21" in client.post(f"/inputs/{device.id}/measure", data={"csrf": client.csrf}).text
    assert client.get(f"/inputs/{device.id}/measurements/nothing/rescale").status_code == 404
    as_role(client, "monitor")
    assert "<fieldset disabled>" in client.get(here).text
    assert client.post(here, data=typed | {"csrf": client.csrf}).status_code == 403


def test_measuring_waits_for_the_pre_output(client, daemon):
    device = add(client)
    valve = client.devices.add("output", "gpio_on_off").channels[0].id
    chosen = {"pre_output": {"channel": valve}, "pre_output_duration": 90}
    client.devices.update(device.id, options=device.options | chosen)
    client.post(f"/inputs/{device.id}/measure", data={"csrf": client.csrf})
    assert daemon.takes == 90
    assert "Pre During Measure" in client.get(f"/inputs/{device.id}").text


def test_a_part_of_a_page_for_a_device_that_was_deleted_meanwhile(client):
    device = add(client)
    client.devices.delete(device.id)
    # An answer that's an error is never put into a page, so these say it as a part that asks no more
    row = client.get(f"/inputs/{device.id}/row", headers={"HX-Request": "true"})
    assert row.status_code == 200 and row.text.strip().endswith("<tr hidden></tr>") and "hx-get" not in row.text
    for part in ("state", "log"):
        gone = client.get(f"/inputs/{device.id}/{part}", headers={"HX-Request": "true"})
        assert gone.status_code == 200 and "This was deleted." in gone.text and "hx-get" not in gone.text
    # The page itself is a missing page
    assert client.get(f"/inputs/{device.id}").status_code == 404


def test_a_part_that_is_refused_gets_a_line_and_not_a_page(client):
    device = add(client)
    page = client.get(f"/inputs/{device.id}")
    # Activated first, so the button is there. A refusal is shown where the values would be.
    client.post(f"/inputs/{device.id}", data=settings(client))
    client.post(f"/inputs/{device.id}/active", data={"csrf": client.csrf, "active": "on"})
    page = client.get(f"/inputs/{device.id}")
    assert 'hx-target="#measured" hx-swap="innerHTML" hx-status:40x="swap:innerHTML"' in page.text
    refused = client.post(f"/inputs/{device.id}/measure", headers={"HX-Request": "true"})
    assert refused.status_code == 403 and "<html" not in refused.text
    said = "The form was sent from a page that is out of date. Go back, reload the page and try again"
    assert refused.text.strip().endswith(f'<p class="error" role="alert">{said}</p>')


def test_roles_made_of_single_permissions(client, database, daemon):
    device = add(client)
    daemon.lines[device.id] = [{"time": "2026-12-20T08:00:00+00:00", "level": "info", "message": "Gauge: started"}]
    # May run devices and not see their settings: what went wrong is said, without the device's page
    custom_role(client, database, "Runner", "edit_controllers")
    refused = client.post(f"/inputs/{device.id}/active", data={"csrf": client.csrf, "active": "on"})
    assert refused.status_code == 400 and "Not activated: set what&#39;s marked below first." in refused.text
    assert (
        "option." not in refused.text
        and 'name="period"' not in refused.text
        and "How full a tank is" not in refused.text
    )
    assert client.get(f"/inputs/{device.id}").status_code == 403
    # May see settings and not logs: the page has no log, and its part is refused
    custom_role(client, database, "Looker", "view_settings")
    page = client.get(f"/inputs/{device.id}")
    assert page.status_code == 200 and "Gauge: started" not in page.text and 'data-on="log"' not in page.text
    assert client.get(f"/inputs/{device.id}/log").status_code == 403
    custom_role(client, database, "Reader", "view_settings", "view_logs")
    assert "Gauge: started" in client.get(f"/inputs/{device.id}").text
    assert "Gauge: started" in client.get(f"/inputs/{device.id}/log").text


def test_the_stream_of_events_ends_for_a_browser_that_logged_out(client, daemon, monkeypatch):
    from mycodo.web import devices as device_pages

    monkeypatch.setattr(device_pages, "RECHECK", 0.0)
    user = client.users.all()[0]

    class LogsOut(list):
        """The daemon's news, with the user logging out everywhere after the first."""

        def __iter__(self):
            yield {"type": "status", "device": "a"}
            client.users.log_out_everywhere(user.id)
            yield {"type": "status", "device": "b"}
            yield {"type": "status", "device": "c"}

    daemon.news = LogsOut()
    stream = client.get("/live/events")
    # The stream ends at the next look at the login. It isn't the daemon that stopped, and isn't said to be.
    assert stream.status_code == 200 and stream.text.startswith("retry: 5000")
    assert '{"device": "c"}' not in stream.text and "event: daemon" not in stream.text


def test_the_browsers_tab_has_mycodos_icon(client):
    page = client.get("/inputs").text
    assert '<link rel="icon" href="/static/icon.svg?v=' in page
    icon = client.get("/static/icon.svg")
    assert icon.status_code == 200 and icon.headers["content-type"].startswith("image/svg+xml")


def test_a_key_that_was_typed_has_to_be_typed_again_after_a_save_that_is_refused(client):
    device = add(client)
    wrong = client.post(f"/inputs/{device.id}", data=settings(client, period="0.01", **{"option.key": "typed-key"}))
    assert wrong.status_code == 400 and "typed-key" not in wrong.text
    assert "Type it again: what's typed here isn't sent back to the page." in wrong.text
    # What's wrong with the period is said at the period, and with the name at the name
    assert re.search(r'name="period" value="0.01".*?role="alert">The period is at least 0.1 seconds', wrong.text, re.S)
    assert "Not saved: see what&#39;s marked below." in wrong.text
    long_name = client.post(f"/inputs/{device.id}", data=settings(client, name="x" * 101))
    assert re.search(r'name="name".*?role="alert">A device&#39;s name has at most 100 characters', long_name.text, re.S)
    # While the form is only drawn again the key's own field stays in the page, so nothing says to type it again
    part = client.post(f"/inputs/{device.id}/form", data=settings(client, **{"option.key": "typed-key"}))
    assert "Type it again" not in part.text and "typed-key" not in part.text
    assert "Type it again" not in client.get(f"/inputs/{device.id}").text


def test_a_part_for_a_deleted_device_takes_the_place_of_the_part_that_asked(client):
    device = add(client)
    client.devices.delete(device.id)
    for part in ("state", "log"):
        gone = client.get(f"/inputs/{device.id}/{part}", headers={"HX-Request": "true"})
        # In place of the part with its address and its timer, so nothing asks again
        assert gone.status_code == 200 and gone.headers["hx-reswap"] == "outerHTML"


VALVE = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "valve",
    "name": "Valve",
    "measurements": [{"channel": 0, "kind": "frequency", "unit": "hertz"}],
    "options": [{"id": "pin", "type": "gpio_pin", "label": "Pin", "required": True}],
}


class Valve(Input):
    def measure(self):
        return {0: 1.0}
"""


def test_a_pin_is_chosen_from_a_list_when_the_daemon_gives_one(client, daemon, write_module):
    client.registry.add_file(write_module(VALVE, "valve.py"))
    assert client.registry.problems == {}
    device = add(client, "valve")
    daemon.pin_list = {
        "board": {"id": "raspberry_pi_cm4", "name": "Raspberry Pi Compute Module 4", "tested": True},
        "pins": [
            {"name": "GPIO0", "header": 27, "also": "ID EEPROM of a HAT", "reserved": True, "holder": ""},
            {"name": "GPIO17", "header": 11, "also": "", "holder": "Heater", "device_id": "another"},
            {"name": "GPIO27", "header": 13, "also": "", "holder": "", "device_id": None},
        ],
    }
    page = client.get(f"/inputs/{device.id}").text
    assert '<select name="option.pin"' in page and '<option value="">Choose a pin</option>' in page
    assert '<option value="GPIO17">GPIO17 · pin 11 · used by Heater</option>' in page
    assert '<option value="GPIO27">GPIO27 · pin 13</option>' in page and "GPIO0" not in page
    saved = client.post(
        f"/inputs/{device.id}", data={"csrf": client.csrf, "name": "Valve", "shown.pin": "1", "option.pin": "GPIO27"}
    )
    assert saved.status_code == 303 and client.devices.get(device.id).options["pin"] == "GPIO27"
    assert '<option value="GPIO27" selected>GPIO27 · pin 13</option>' in client.get(f"/inputs/{device.id}").text
    # The daemon isn't running: who has which pin isn't known, and the pin is typed
    daemon.pin_list = None
    page = client.get(f"/inputs/{device.id}").text
    assert '<select name="option.pin"' not in page and 'name="option.pin" value="GPIO27"' in page


def test_half_a_character_doesnt_fail_a_page(client, daemon):
    """A module's words can have one (a lone surrogate), and so can what's sent to the API."""
    from markupsafe import Markup

    from mycodo.web.app import _shown

    assert _shown("a\ud800b") == "a?b" and _shown(5) == 5 and _shown("°C") == "°C"
    assert isinstance(_shown(Markup("<b>\udfff</b>")), Markup) and _shown(Markup("<b>\udfff</b>")) == "<b>?</b>"
    device = client.devices.add("input", "gauge", name="Gauge", options={"label": "Tank"})
    client.devices.update(device.id, enabled=True)
    daemon.states[device.id] = {"state": "error", "message": "It said \ud800 and no more", "errors": 1}
    for path in ("/inputs", f"/inputs/{device.id}", f"/inputs/{device.id}/state"):
        page = client.get(path)
        assert page.status_code == 200, path
    assert "It said ? and no more" in client.get(f"/inputs/{device.id}/state").text
