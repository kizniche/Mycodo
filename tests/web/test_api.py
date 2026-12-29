"""The API: what the pages do, for scripts, with a key in place of a login."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from argon2 import PasswordHasher

from mycodo.config import Config
from mycodo.db import Role, RolePermission
from mycodo.measurements import MemoryStore, Point
from mycodo.registry import Registry
from mycodo.services import DeviceService, UserService
from mycodo.web.app import create_app
from mycodo.web.daemon import DaemonDown, DaemonRefused

from ..conftest import REGULATOR
from .conftest import Browser
from .test_devices import GAUGE, RUNNING, Daemon

QUICK = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


class Api:
    """Requests to the API with a key, as a script sends them."""

    def __init__(self, browser, key):
        self._browser, self.key = browser, key

    def ask(self, method, path, key="", **more):
        key = self.key if key == "" else key
        headers = more.pop("headers", {}) | ({"Authorization": f"Bearer {key}"} if key else {})
        return self._browser.request(method, "/api/v1" + path, headers=headers, **more)

    def get(self, path, **more):
        return self.ask("GET", path, **more)

    def post(self, path, json=None, **more):
        return self.ask("POST", path, json=json, **more)

    def put(self, path, json=None, **more):
        return self.ask("PUT", path, json=json, **more)

    def patch(self, path, json=None, **more):
        return self.ask("PATCH", path, json=json, **more)

    def delete(self, path, **more):
        return self.ask("DELETE", path, **more)


@pytest.fixture
def daemon():
    return Daemon()


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def api(database, daemon, store, tmp_path, write_module):
    registry = Registry.with_builtin()
    registry.add_file(write_module(GAUGE, "gauge.py"))
    registry.add_file(write_module(REGULATOR, "regulator.py"))
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    app = create_app(config, database=database, daemon=daemon, hasher=QUICK, registry=registry, store=store)
    browser = Browser(app)
    users = UserService(database, hasher=QUICK)
    admin = users.create_first_admin("kyle", "correct horse")
    key, _ = users.add_api_key(admin.id, "tests")
    api = Api(browser, key)
    api.users, api.admin, api.app, api.browser = users, admin, app, browser
    api.devices = DeviceService(database, registry)
    yield api
    browser.close()


def key_of(api, role_key):
    """A key of a new user with one of the built-in roles."""
    role = next(role for role in api.users.roles() if role.key == role_key)
    user = api.users.add(role_key, "another password", role.id)
    return api.users.add_api_key(user.id, "its key")[0]


def test_every_request_needs_a_key_that_is_a_users(api):
    for key in (None, "mycodo_" + "x" * 43, "not-a-key"):
        refused = api.get("/status", key=key)
        assert refused.status_code == 401 and refused.headers["www-authenticate"] == "Bearer"
        assert refused.json() == {"error": "Send an API key with the request: Authorization: Bearer <key>"}
    # A login in a browser is nothing here: no page of another site can use it through the API
    page = api.browser.get("/login")
    token = page.text.split('name="csrf" value="')[1].split('"')[0]
    api.browser.post("/login", data={"name": "kyle", "password": "correct horse", "csrf": token})
    assert api.browser.get("/inputs").status_code == 200
    assert api.browser.get("/api/v1/status").status_code == 401
    # The key the user made acts as the user, and when it was last used is kept
    answer = api.get("/status")
    assert answer.status_code == 200 and answer.json()["version"].startswith("9.")
    assert answer.json()["daemon"]["measurements"]["store_reachable"] is True
    assert api.users.api_keys(api.admin.id)[0].last_used_at is not None
    # Deleted, it's nobody's
    api.users.delete_api_key(api.admin.id, api.users.api_keys(api.admin.id)[0].id)
    assert api.get("/status").status_code == 401


def test_what_isnt_an_address_or_a_request_is_said_as_json(api):
    missing = api.get("/no-such-address")
    assert missing.status_code == 404 and missing.json() == {"error": "There's no such address in the API"}
    assert api.ask("PUT", "/status").status_code == 405
    wrong = api.post("/devices", json={"module": 5, "name": ["a"]})
    assert wrong.status_code == 400 and wrong.json()["error"] == "The request isn't what this address takes"
    assert set(wrong.json()["errors"]) == {"module", "name"}
    cut_off = api.post("/devices", content=b'{"module":', headers={"Content-Type": "application/json"})
    assert (cut_off.status_code, cut_off.json()) == (400, {"error": "What was sent isn't JSON"})
    assert api.get("/devices/no-such-device").json() == {"error": "There is no such device (it may have been deleted)"}
    # The pages' own answers for a missing page stay pages
    assert "<html" in api.browser.get("/no-such-page").text


def test_modules_and_devices(api, daemon):
    modules = api.get("/modules", params={"kind": "input"}).json()
    # Those that come with Mycodo and the user's own, by their names
    names = [module["name"].casefold() for module in modules]
    assert names == sorted(names) and {"system_cpu_load", "gauge", "tmp006"} < {module["id"] for module in modules}
    gauge = next(module for module in modules if module["id"] == "gauge")
    assert gauge["source"] == "custom" and gauge["options"][0]["id"] == "i2c" and gauge["period"] == 20
    assert api.get("/devices").json() == []

    made = api.post(
        "/devices", json={"module": "gauge", "name": "Tank 1", "options": {"label": "North", "key": "s3cret"}}
    )
    assert made.status_code == 201
    device = made.json()
    assert (device["name"], device["module"], device["enabled"], device["state"]) == (
        "Tank 1",
        "gauge",
        False,
        "inactive",
    )
    # A password or key is never given out: only that there is one
    assert device["options"]["key"] is None and device["saved_secrets"] == ["key"] and "s3cret" not in made.text
    assert [one["kind"] for one in device["measurements"]] == ["temperature", "humidity"]
    path = f"/devices/{device['id']}"
    assert api.post("/devices", json={"module": "no_such"}).json() == {
        "error": "There's no input module with the ID no_such"
    }

    # Changing settings tells the daemon. What's wrong with an option is said by the option.
    changed = api.patch(
        path, json={"name": "Tank 2", "period": 30, "options": {"label": "South", "samples": 8, "key": None}}
    )
    assert changed.status_code == 200 and changed.json()["name"] == "Tank 2" and changed.json()["period"] == 30
    assert api.devices.get(device["id"], secrets=True).options["key"] == "s3cret"
    assert daemon.reloaded == [device["id"]]
    wrong = api.patch(path, json={"options": {"label": "South", "samples": 100}})
    assert wrong.status_code == 400 and wrong.json()["error"] == "Some options aren't right"
    assert "less than or equal to 64" in wrong.json()["errors"]["samples"]
    assert api.patch(path, json={"period": 0.01}).json() == {"error": "The period is at least 0.1 seconds"}
    assert api.patch(path, json={"name": None}).status_code == 400

    # Activating needs what the device can't run without
    api.patch(path, json={"options": {"samples": 8}})
    incomplete = api.patch(path, json={"enabled": True})
    assert incomplete.status_code == 400 and list(incomplete.json()["errors"]) == ["label"]
    api.patch(path, json={"options": {"label": "South"}})
    daemon.states[device["id"]] = RUNNING
    active = api.patch(path, json={"enabled": True}).json()
    assert (active["enabled"], active["state"]) == (True, "running")
    daemon.states[device["id"]] = RUNNING | {"state": "error", "message": "Nothing answers at 0x48"}
    listed = api.get("/devices", params={"kind": "input"}).json()
    assert [(one["state"], one["message"]) for one in listed] == [("error", "Nothing answers at 0x48")]
    assert api.get(path).json()["state"] == "error"

    # Measuring now, and the device's own log lines
    assert api.post(path + "/measure").json() == {"values": {"0": 21.0, "1": 40.0}}
    daemon.measured = DaemonRefused("OSError: I2C bus error")
    failed = api.post(path + "/measure")
    assert (failed.status_code, failed.json()) == (502, {"error": "OSError: I2C bus error"})
    daemon.measured = DaemonDown()
    assert api.post(path + "/measure").status_code == 503
    daemon.lines[device["id"]] = [
        {"time": "2026-12-20T08:00:00+00:00", "level": "error", "message": "Gauge: no answer"}
    ]
    assert api.get(path + "/log").json()[0]["message"] == "Gauge: no answer"

    # Deleting says what uses it, and takes it away with those options emptied when asked to
    chosen = {"measurement": {"measurement": device["measurements"][0]["id"]}}
    regulator = api.devices.add("function", "test_regulator", options=chosen)
    in_use = api.delete(path)
    assert in_use.status_code == 409 and in_use.json()["uses"][0]["by"] == regulator.name
    daemon.reloaded.clear()
    assert api.delete(path, params={"clear_uses": "true"}).status_code == 204
    assert api.get(path).status_code == 404 and daemon.reloaded == [device["id"]]


def test_measurements_and_their_values(api, daemon, store):
    device = api.post("/devices", json={"module": "gauge"}).json()
    temperature, humidity = (one["id"] for one in device["measurements"])
    # Its name, the unit it's shown in, and whether it's recorded: it's only taken up again for the last
    changed = api.patch(f"/measurements/{temperature}", json={"name": "Water", "display_unit": "fahrenheit"})
    assert changed.status_code == 200
    first = changed.json()["measurements"][0]
    assert (first["name"], first["display_unit"], first["storage_unit"]) == ("Water", "fahrenheit", "celsius")
    assert daemon.reloaded == [("units of", device["id"])]
    daemon.reloaded.clear()
    assert api.patch(f"/measurements/{humidity}", json={"enabled": False}).json()["measurements"][1]["enabled"] is False
    assert daemon.reloaded == [device["id"]]
    wrong = api.patch(f"/measurements/{temperature}", json={"display_unit": "percent"})
    assert (wrong.status_code, wrong.json()) == (400, {"error": "Values stored in celsius can't be shown in percent"})
    assert (
        api.patch(f"/measurements/{temperature}", json={"display_unit": None}).json()["measurements"][0]["display_unit"]
        is None
    )
    assert api.patch("/measurements/no-such-id", json={"name": "x"}).status_code == 404

    # The newest value, from the daemon, in the unit it's stored in
    assert api.get(f"/measurements/{temperature}/latest").json() == {
        "error": "It has no value since the daemon started"
    }
    daemon.values[temperature] = {"time": "2026-12-20T08:00:05+00:00", "value": 21.5}
    latest = api.get(f"/measurements/{temperature}/latest").json()
    # Days ago, by the time this runs: how long, and that it's old
    assert latest.pop("age") > 3600 and latest.pop("old") is True
    assert latest == {"time": "2026-12-20T08:00:05Z", "value": 21.5, "unit": "celsius"}

    # Past values, from where they're stored: the last hour unless the request says when
    now = datetime.now(UTC).replace(microsecond=0)
    points = [Point(temperature, now - timedelta(minutes=minutes), 20.0 + minutes) for minutes in (90, 30, 20, 10)]
    asyncio.run(store.write(points))
    recent = api.get(f"/measurements/{temperature}/values").json()
    assert recent["unit"] == "celsius" and [one["value"] for one in recent["values"]] == [50.0, 40.0, 30.0]
    earlier = (now - timedelta(hours=2)).isoformat()
    everything = api.get(f"/measurements/{temperature}/values", params={"start": earlier}).json()["values"]
    assert [one["value"] for one in everything] == [110.0, 50.0, 40.0, 30.0]
    until = (now - timedelta(minutes=15)).isoformat()
    window = api.get(f"/measurements/{temperature}/values", params={"start": earlier, "end": until, "limit": 2})
    assert [one["value"] for one in window.json()["values"]] == [110.0, 50.0]
    # One value per window, made as asked
    hourly = api.get(f"/measurements/{temperature}/values", params={"start": earlier, "every": 7200, "function": "max"})
    assert max(one["value"] for one in hourly.json()["values"]) == 110.0
    assert api.get(f"/measurements/{temperature}/values", params={"start": now.isoformat(), "end": earlier}).json() == {
        "error": "start has to be before end"
    }
    assert api.get(f"/measurements/{temperature}/values", params={"limit": 0}).status_code == 400
    assert api.get("/measurements/no-such-id/values").status_code == 404
    assert first["on_change"] is False


def test_values_stored_when_they_change_start_from_the_last_one_before(api, store):
    relay = api.post("/devices", json={"kind": "output", "module": "gpio_on_off", "options": {"pin": "GPIO17"}}).json()
    (state,) = relay["measurements"]
    # An Output's state is stored when it changes
    assert (state["kind"], state["on_change"]) == ("boolean", True)
    now = datetime.now(UTC).replace(microsecond=0)
    asyncio.run(store.write([Point(state["id"], now - timedelta(hours=3), 1.0), Point(state["id"], now, 0.0)]))
    # The last hour: on all of it, from the point three hours ago, which comes first with its own time
    end = (now - timedelta(minutes=1)).isoformat()
    values = api.get(f"/measurements/{state['id']}/values", params={"end": end}).json()["values"]
    assert values == [{"time": (now - timedelta(hours=3)).isoformat().replace("+00:00", "Z"), "value": 1.0}]
    start = (now - timedelta(hours=1)).isoformat()
    windows = api.get(f"/measurements/{state['id']}/values", params={"start": start, "end": end, "every": 600})
    assert {one["value"] for one in windows.json()["values"]} == {1.0}


def test_past_values_need_influxdb(database, daemon, tmp_path):
    # An installation where InfluxDB isn't set up: said, not an error page
    config = Config(data_dir=tmp_path, run_dir=tmp_path / "run")
    app = create_app(config, database=database, daemon=daemon, hasher=QUICK, registry=Registry.with_builtin())
    browser = Browser(app)
    users = UserService(database, hasher=QUICK)
    admin = users.create_first_admin("kyle", "correct horse")
    api = Api(browser, users.add_api_key(admin.id, "tests")[0])
    device = api.post("/devices", json={"module": "htu21d"}).json()
    answer = api.get(f"/measurements/{device['measurements'][0]['id']}/values")
    assert (answer.status_code, answer.json()) == (503, {"error": "InfluxDB isn't set up, so there are no past values"})
    browser.close()


def test_the_arrangement_its_groups_and_where_a_device_is(api, daemon):
    first, second, third = (api.post("/devices", json={"module": "gauge", "name": name}).json() for name in "ABC")
    relay = api.post("/devices", json={"kind": "output", "module": "gpio_on_off", "name": "X"}).json()
    tent = api.post("/groups", json={"name": "Tent"})
    assert (tent.status_code, tent.json()) == (201, {"id": tent.json()["id"], "name": "Tent", "position": 0})
    tent = tent.json()["id"]
    room = api.post("/groups", json={"name": "Drying room"}).json()["id"]
    # After another one, first (null), or last when it isn't said
    shed = api.post("/groups", json={"name": "Shed", "after": None}).json()["id"]
    cellar = api.post("/groups", json={"name": "Cellar", "after": tent}).json()["id"]
    assert [group["name"] for group in api.get("/groups").json()] == ["Shed", "Tent", "Cellar", "Drying room"]
    # A device is put after another of its kind, in a group or in none. The answer has where it was.
    moved = api.post(f"/devices/{third['id']}/move", json={"group_id": tent})
    assert (moved.status_code, moved.json()) == (
        200,
        {
            "id": third["id"],
            "now": {"group_id": tent, "after": None},
            "before": {"group_id": None, "after": second["id"]},
        },
    )
    api.post(f"/devices/{first['id']}/move", json={"group_id": tent, "after": None})
    api.post(f"/devices/{second['id']}/move", json={"group_id": tent, "after": first["id"]})
    api.post(f"/devices/{relay['id']}/move", json={"group_id": tent})
    assert api.get(f"/devices/{second['id']}").json()["group_id"] == tent
    # A move that names no group is within the group the device is in: it isn't taken out of it
    within = api.post(f"/devices/{second['id']}/move", json={"after": None}).json()
    assert (within["now"], within["before"]) == (
        {"group_id": tent, "after": None},
        {"group_id": tent, "after": first["id"]},
    )
    assert api.post(f"/devices/{second['id']}/move", json={}).json()["now"] == {"group_id": tent, "after": third["id"]}
    api.post(f"/devices/{second['id']}/move", json={"after": first["id"]})
    # A new device goes straight to a group, last of its kind there
    fourth = api.post("/devices", json={"module": "gauge", "name": "D", "group_id": room}).json()
    assert fourth["group_id"] == room
    # Everything as every page lists it
    assert api.get("/arrangement").json() == [
        {"group": None, "inputs": [], "outputs": [], "functions": []},
        {"group": {"id": shed, "name": "Shed", "position": 0}, "inputs": [], "outputs": [], "functions": []},
        {
            "group": {"id": tent, "name": "Tent", "position": 1},
            "inputs": [first["id"], second["id"], third["id"]],
            "outputs": [relay["id"]],
            "functions": [],
        },
        {"group": {"id": cellar, "name": "Cellar", "position": 2}, "inputs": [], "outputs": [], "functions": []},
        {
            "group": {"id": room, "name": "Drying room", "position": 3},
            "inputs": [fourth["id"]],
            "outputs": [],
            "functions": [],
        },
    ]
    # Moving it back to where it was undoes it
    back = moved.json()["before"]
    assert api.post(f"/devices/{third['id']}/move", json=back).json()["now"] == {"group_id": None, "after": None}
    # Where a device is listed isn't one of its settings, and nothing the daemon is told
    assert api.patch(f"/devices/{first['id']}", json={"group_id": None}).status_code == 400
    assert daemon.reloaded == []
    # A group is renamed and moved. The answer has what it was.
    assert api.patch(f"/groups/{room}", json={"name": "Dry", "after": None}).json() == {
        "id": room,
        "name": "Dry",
        "position": 0,
        "before": {"name": "Drying room", "after": cellar},
    }
    assert api.patch(f"/groups/{room}", json={"name": "Drying"}).json()["before"] == {"name": "Dry"}
    # Deleted, with what was in it left in no group: the answer makes it again
    gone = api.delete(f"/groups/{tent}")
    assert (gone.status_code, gone.json()) == (
        200,
        {"name": "Tent", "after": shed, "devices": [first["id"], second["id"], relay["id"]]},
    )
    assert api.get(f"/devices/{first['id']}").json()["group_id"] is None
    again = api.post("/groups", json=gone.json()).json()
    assert again["position"] == 2 and api.get("/arrangement").json()[3] == {
        "group": again,
        "inputs": [first["id"], second["id"]],
        "outputs": [relay["id"]],
        "functions": [],
    }
    assert api.post("/groups", json={"name": " "}).json() == {"error": "A group needs a name"}
    assert api.delete("/groups/no-such-group").status_code == 404
    assert api.post(f"/devices/{first['id']}/move", json={"group_id": "no-such-group"}).status_code == 404
    assert api.post("/devices/no-such-device/move", json={}).status_code == 404
    assert api.post("/devices", json={"module": "gauge", "group_id": "no-such-group"}).status_code == 404
    # Arranging is changing settings, and seeing the arrangement is seeing them
    monitor = key_of(api, "monitor")
    assert api.get("/arrangement", key=monitor).status_code == 200
    for method, path, body in (
        ("POST", f"/devices/{first['id']}/move", {}),
        ("POST", "/groups", {"name": "x"}),
        ("PATCH", f"/groups/{room}", {"name": "x"}),
        ("DELETE", f"/groups/{room}", None),
    ):
        assert api.ask(method, path, json=body, key=monitor).status_code == 403, (method, path)


def test_what_uses_a_device(api):
    gauge = api.post("/devices", json={"module": "gauge"}).json()
    relay = api.post("/devices", json={"kind": "output", "module": "gpio_on_off"}).json()
    uses = {
        "measurement": {"measurement": gauge["measurements"][0]["id"]},
        "raise_output": {"channel": relay["channels"][0]["id"]},
    }
    regulator = api.devices.add("function", "test_regulator", name="Day", options=uses)
    assert api.get(f"/devices/{relay['id']}/used_by").json() == [
        {
            "kind": "function",
            "name": "Day",
            "device_id": regulator.id,
            "enabled": False,
            "what_for": "Output to raise",
            "target": "",
        }
    ]
    assert api.get(f"/devices/{gauge['id']}/used_by").json()[0]["target"] == "Temperature"
    assert api.get(f"/devices/{regulator.id}/used_by").json() == []
    assert api.get("/devices/no-such-device/used_by").status_code == 404
    # The order of the Functions on a channel is one of the channel's settings
    channel = relay["channels"][0]["id"]
    saved = api.patch(f"/channels/{channel}", json={"settings": {"order": [regulator.id]}})
    assert saved.status_code == 200 and api.devices.get(relay["id"]).channels[0].settings["order"] == [regulator.id]
    assert api.patch(f"/channels/{channel}", json={"settings": {"order": [relay["id"]]}}).status_code == 400


def test_a_key_may_do_what_its_users_role_may(api, daemon):
    device = api.post(
        "/devices", json={"module": "gauge", "options": {"label": "North", "formula": "value * 2"}}
    ).json()
    path = f"/devices/{device['id']}"
    measurement = device["measurements"][0]["id"]
    # An Editor changes settings and runs devices, and doesn't change code
    editor = key_of(api, "editor")
    assert api.patch(path, json={"name": "Tank"}, key=editor).status_code == 200
    api.patch(path, json={"options": {"label": "North", "formula": "import os"}}, key=editor)
    assert api.devices.get(device["id"]).options["formula"] == "value * 2"
    assert api.patch(path, json={"enabled": True}, key=editor).status_code == 200
    # A Monitor reads everything and changes nothing
    monitor = key_of(api, "monitor")
    for address in (
        "/status",
        "/modules",
        "/devices",
        path,
        path + "/log",
        "/groups",
        f"/measurements/{measurement}/values",
    ):
        assert api.get(address, key=monitor).status_code == 200, address
    refused = api.patch(path, json={"name": "Mine"}, key=monitor)
    assert refused.status_code == 403
    assert refused.json() == {"error": "The role Monitor may not do this (it needs edit_settings)"}
    for method, address, body in (
        ("POST", "/devices", {"module": "gauge"}),
        ("PATCH", path, {"enabled": False}),
        ("DELETE", path, None),
        ("POST", path + "/measure", None),
        ("PATCH", f"/measurements/{measurement}", {"name": "x"}),
        ("POST", "/groups", {"name": "Tent"}),
    ):
        assert api.ask(method, address, key=monitor, json=body).status_code == 403, (method, address)
    assert api.devices.get(device["id"]).name == "Tank" and api.devices.get(device["id"]).enabled
    # A Guest reads nothing
    guest = key_of(api, "guest")
    for address in ("/status", "/modules", "/devices", path, "/groups", f"/measurements/{measurement}/latest"):
        assert api.get(address, key=guest).status_code == 403, address


def test_the_api_describes_itself(api):
    described = api.browser.get("/api/v1/openapi.json")
    assert described.status_code == 200
    schema = described.json()
    assert schema["info"]["title"] == "Mycodo API"
    # Its own addresses, and none of the pages'
    assert {"/status", "/devices", "/devices/{device_id}", "/measurements/{measurement_id}/values", "/groups"} <= set(
        schema["paths"]
    )
    assert not any(path.startswith(("/login", "/inputs", "/account", "/static")) for path in schema["paths"])
    assert schema["paths"]["/devices"]["post"]["summary"] == "Add a device of a module, not active yet"
    # FastAPI's own documentation pages load their script from another server: they aren't served
    assert api.browser.get("/api/v1/docs").status_code == 404 and api.browser.get("/api/v1/redoc").status_code == 404


def custom_key(api, database, name, *permissions):
    """A key of a new user whose role has just these permissions."""
    with database.write() as session:
        role = Role(name=name, permissions=[RolePermission(permission=one) for one in permissions])
        session.add(role)
        session.flush()
        role_id = role.id
    user = api.users.add(name.lower(), "another password", role_id)
    return api.users.add_api_key(user.id, "its key")[0]


def test_a_role_that_doesnt_see_settings_is_answered_with_what_it_changed(api, database, daemon):
    device = api.post("/devices", json={"module": "gauge", "options": {"label": "North", "key": "s3cret"}}).json()
    path = f"/devices/{device['id']}"
    measurement = device["measurements"][0]["id"]
    # May run devices and not see their settings
    runner = custom_key(api, database, "Runner", "edit_controllers")
    assert api.get(path, key=runner).status_code == 403
    daemon.states[device["id"]] = RUNNING
    active = api.patch(path, json={"enabled": True}, key=runner)
    assert active.status_code == 200
    assert active.json() == {"id": device["id"], "enabled": True, "state": "running", "message": ""}
    stopped = api.patch(path, json={"enabled": False}, key=runner)
    assert stopped.json() == {"id": device["id"], "enabled": False, "state": "inactive", "message": ""}
    assert api.post(path + "/measure", key=runner).json() == {"values": {"0": 21.0, "1": 40.0}}
    assert api.patch(path, json={"name": "Mine"}, key=runner).status_code == 403
    # May change settings and not see them: the same, and nothing that is answered with a whole device
    writer = custom_key(api, database, "Writer", "edit_settings")
    renamed = api.patch(path, json={"name": "Tank"}, key=writer)
    assert renamed.json() == {"id": device["id"], "enabled": False, "state": "inactive", "message": ""}
    assert api.devices.get(device["id"]).name == "Tank"
    added = api.post("/devices", json={"module": "gauge"}, key=writer)
    assert (added.status_code, added.json()) == (
        403,
        {"error": "The role Writer may not do this (it needs view_settings)"},
    )
    assert api.patch(f"/measurements/{measurement}", json={"name": "x"}, key=writer).status_code == 403
    assert len(api.devices.all()) == 1 and api.devices.get(device["id"]).measurements[0].name == ""


def test_past_values_say_when_there_are_more_and_windows_have_a_most(api, store, monkeypatch):
    device = api.post("/devices", json={"module": "gauge"}).json()
    path = f"/measurements/{device['measurements'][0]['id']}/values"
    now = datetime.now(UTC).replace(microsecond=0)
    points = [
        Point(device["measurements"][0]["id"], now - timedelta(minutes=minutes), float(minutes))
        for minutes in (50, 40, 30, 20, 10)
    ]
    asyncio.run(store.write(points))
    # Cut to the oldest, and said, so a script knows to ask again from the last time it was given
    assert api.get(path).json()["more"] is False and api.get(path, params={"limit": 5}).json()["more"] is False
    cut = api.get(path, params={"limit": 2}).json()
    assert [one["value"] for one in cut["values"]] == [50.0, 40.0] and cut["more"] is True
    after = api.get(path, params={"limit": 3, "start": cut["values"][-1]["time"].replace("Z", ".001Z")}).json()
    assert [one["value"] for one in after["values"]] == [30.0, 20.0, 10.0] and after["more"] is False
    windows = api.get(path, params={"every": 600, "limit": 2}).json()
    assert len(windows["values"]) == 2 and windows["more"] is True
    assert api.get(path, params={"every": 600}).json()["more"] is False
    # A request for more windows than one may give isn't asked of the store at all
    asked = []
    real = store.aggregate

    async def aggregate(*args):
        asked.append(args)
        return await real(*args)

    monkeypatch.setattr(store, "aggregate", aggregate)
    year = {"start": (now - timedelta(days=365)).isoformat(), "end": now.isoformat()}
    refused = api.get(path, params=year | {"every": 60})
    assert (refused.status_code, refused.json()) == (
        400,
        {"error": "That's 525600 windows, and a request gives at most 10000: ask for a shorter time or longer windows"},
    )
    assert api.get(path, params={"start": "2000-01-01T00:00:00Z", "every": 1, "limit": 1}).status_code == 400
    assert asked == []
    most = {"start": (now - timedelta(seconds=10000)).isoformat(), "end": now.isoformat(), "every": 1}
    assert api.get(path, params=most).status_code == 200 and len(asked) == 1
    assert api.get(path, params=year | {"every": 3600}).status_code == 200


def test_a_field_the_api_doesnt_have_and_a_daemon_that_refuses(api, daemon):
    device = api.post("/devices", json={"module": "gauge"}).json()
    # A mistyped name doesn't look like it worked
    typo = api.patch(f"/devices/{device['id']}", json={"enable": True, "name": "Tank"})
    assert (typo.status_code, typo.json()) == (
        400,
        {"error": "The request isn't what this address takes", "errors": {"enable": "There's no such field here"}},
    )
    assert api.devices.get(device["id"]).name != "Tank"
    for method, path, body in (
        ("POST", "/devices", {"module": "gauge", "colour": "red"}),
        ("PATCH", f"/measurements/{device['measurements'][0]['id']}", {"unit": "fahrenheit"}),
        ("POST", "/groups", {"name": "Tent", "colour": "red"}),
        ("PATCH", "/groups/any", {"title": "Tent"}),
    ):
        assert api.ask(method, path, json=body).status_code == 400, (method, path)
    assert len(api.devices.all()) == 1 and api.devices.groups() == []

    # The daemon answers and can't: what it said, as JSON
    async def refuses():
        raise DaemonRefused("The daemon is stopping")

    daemon.devices = refuses
    answer = api.get("/devices")
    assert (answer.status_code, answer.json()) == (502, {"error": "The daemon is stopping"})


def test_text_with_half_a_character_is_refused_where_it_comes_in(api):
    """A lone surrogate can be written in JSON, and can't be written out again later."""
    json_text = {"Content-Type": "application/json"}
    for sent in (
        b'{"module": "gauge", "name": "Tank \\ud800"}',
        b'{"module": "gauge", "options": {"label": "North \\udfff"}}',
        b'{"module": "gauge", "options": {"la\\ud800bel": "North"}}',
    ):
        refused = api.post("/devices", content=sent, headers=json_text)
        assert refused.status_code == 400 and "half a character" in refused.json()["error"], sent
    assert api.get("/devices").json() == []
    # A whole one, written the same way, is text like any other
    made = api.post("/devices", content=b'{"module": "gauge", "name": "Tank \\ud83d\\udca7"}', headers=json_text)
    assert made.status_code == 201 and made.json()["name"] == "Tank \U0001f4a7"


def key_with(api, database, name, *permissions):
    """A key of a new user whose role has just these permissions."""
    with database.write() as session:
        role = Role(name=name, permissions=[RolePermission(permission=one) for one in permissions])
        session.add(role)
        session.flush()
        role_id = role.id
    user = api.users.add(name.lower(), "another password", role_id)
    return api.users.add_api_key(user.id, "its key")[0]


def test_functions_and_their_actions_through_the_api(api, daemon):
    function = api.post("/devices", json={"kind": "function", "module": "run_actions", "name": "Evening"})
    assert function.status_code == 201
    function = function.json()
    assert (function["kind"], function["enabled"], function["parent_id"], function["period"]) == (
        "function",
        False,
        None,
        None,
    )
    assert (function["actions_again"], function["doing"], function["waits_for_clock"]) == ("skip", "", False)
    relay = api.post("/devices", json={"kind": "output", "module": "gpio_on_off"}).json()
    channel = relay["channels"][0]["id"]

    # An Action is a device of its parent's, added as the last of its list and not active
    wait = api.post("/devices", json={"kind": "action", "module": "wait", "parent_id": function["id"]})
    assert wait.status_code == 201 and daemon.reloaded[-1] == ("actions of", function["id"])
    wait = wait.json()
    assert (wait["parent_id"], wait["enabled"], wait["action_list"], wait["no_wait"], wait["group_id"]) == (
        function["id"],
        False,
        "",
        False,
        None,
    )
    switch = api.post(
        "/devices",
        json={
            "kind": "action",
            "module": "output",
            "parent_id": function["id"],
            "name": "Fan on",
            "options": {"channel": {"channel": channel}, "do": "on", "lasts": "time", "duration": 30},
        },
    ).json()
    said = api.post("/devices", json={"kind": "action", "module": "log", "parent_id": function["id"]}).json()
    listed = api.get(f"/devices/{function['id']}/actions")
    assert listed.status_code == 200 and [one["id"] for one in listed.json()] == [wait["id"], switch["id"], said["id"]]
    assert api.get(f"/devices/{relay['id']}/actions").json() == []
    # Without a parent, in a group, under an Output, or in a list there isn't
    for wrong in (
        {"kind": "action", "module": "wait"},
        {"kind": "action", "module": "wait", "parent_id": relay["id"]},
        {"kind": "action", "module": "wait", "parent_id": function["id"], "action_list": "later"},
        {"kind": "function", "module": "run_actions", "parent_id": function["id"]},
        {"kind": "function", "module": "wait"},
    ):
        assert api.post("/devices", json=wrong).status_code == 400, wrong
    assert api.post("/devices", json={"kind": "action", "module": "wait", "parent_id": "nothing"}).status_code == 404

    # Its order among its parent's is where it's put, and what it was before undoes it
    moved = api.post(f"/devices/{said['id']}/move", json={"after": None})
    assert (moved.status_code, moved.json()) == (
        200,
        {
            "id": said["id"],
            "now": {"group_id": None, "after": None, "action_list": ""},
            "before": {"group_id": None, "after": switch["id"], "action_list": ""},
        },
    )
    assert daemon.reloaded[-1] == ("actions of", function["id"])
    order = [one["id"] for one in api.get(f"/devices/{function['id']}/actions").json()]
    assert order == [said["id"], wait["id"], switch["id"]]
    assert api.post(f"/devices/{said['id']}/move", json=moved.json()["before"]).json()["now"]["after"] == switch["id"]
    assert api.post(f"/devices/{said['id']}/move", json={"group_id": relay["id"]}).status_code == 400
    assert api.post(f"/devices/{said['id']}/move", json={"action_list": "later"}).status_code == 400
    assert api.post(f"/devices/{function['id']}/move", json={"action_list": ""}).status_code == 400

    # Set up and activated like any device, and the daemon is told of the Action itself
    changed = api.patch(f"/devices/{wait['id']}", json={"options": {"seconds": 5}, "no_wait": True, "enabled": True})
    assert changed.status_code == 200 and changed.json()["no_wait"] and changed.json()["enabled"]
    assert daemon.reloaded[-1] == wait["id"]
    assert api.patch(f"/devices/{function['id']}", json={"actions_again": "start_over"}).json()["actions_again"] == (
        "start_over"
    )
    for wrong in ({"actions_again": "twice"}, {"actions_again": None}, {"no_wait": True}):
        assert api.patch(f"/devices/{function['id']}", json=wrong).status_code == 400, wrong
    assert api.patch(f"/devices/{relay['id']}", json={"actions_again": "skip"}).status_code == 400
    # How it's doing, as the daemon says
    daemon.states[wait["id"]] = RUNNING | {"doing": "Waited 5 s", "last_run_at": "2026-12-27T10:00:05+00:00"}
    shown = api.get(f"/devices/{wait['id']}").json()
    assert (shown["state"], shown["doing"], shown["last_run_at"]) == ("running", "Waited 5 s", "2026-12-27T10:00:05Z")

    # What it uses, itself or in an Action
    assert api.get(f"/devices/{function['id']}/uses").json() == [
        {
            "device_id": relay["id"],
            "device_kind": "output",
            "device_name": relay["name"],
            "target": "",
            "what_for": "Channel",
            "action_id": switch["id"],
            "shared_with": [],
        }
    ]
    used = api.get(f"/devices/{relay['id']}/used_by").json()
    assert [(one["kind"], one["device_id"]) for one in used] == [("action", function["id"])]

    # Run now: one Action, or a whole list. Neither is waited for.
    assert api.post(f"/devices/{wait['id']}/run").json() == {"started": True}
    assert api.post(f"/devices/{function['id']}/actions/run").json() == {"started": True}
    assert api.post(f"/devices/{function['id']}/actions/run", json={"list": ""}).json() == {"started": True}
    daemon.starts = False
    assert api.post(f"/devices/{function['id']}/actions/run").json() == {"started": False}
    by = "the user kyle, through the API"
    assert daemon.asked_for == [("action", wait["id"], by)] + [("list", function["id"], "", by)] * 3
    assert api.post(f"/devices/{function['id']}/run").status_code == 400
    daemon.refuse = DaemonRefused("Evening isn't running, so its Actions aren't run")
    refused = api.post(f"/devices/{wait['id']}/run")
    assert (refused.status_code, refused.json()) == (502, {"error": "Evening isn't running, so its Actions aren't run"})
    daemon.up = False
    assert api.post(f"/devices/{wait['id']}/run").status_code == 503
    daemon.up = True

    # Deleted: its parent is what the daemon is told of
    assert api.delete(f"/devices/{said['id']}").status_code == 204 and daemon.reloaded[-1] == (
        "actions of",
        function["id"],
    )
    assert [one["id"] for one in api.get(f"/devices/{function['id']}/actions").json()] == [wait["id"], switch["id"]]
    # With its Function, its Actions go
    assert api.delete(f"/devices/{function['id']}").status_code == 204
    assert api.get(f"/devices/{wait['id']}").status_code == 404


def test_commands_and_the_clock_through_the_api(api, daemon):
    function = api.post("/devices", json={"kind": "function", "module": "run_actions"}).json()
    gauge = api.post("/devices", json={"module": "gauge"}).json()
    assert api.get(f"/devices/{function['id']}/commands").json() == [
        {"id": "run_now", "label": "Run", "help": "Runs its Actions now, in their order.", "confirm": "", "fields": []}
    ]
    # Every Input has the first, and what can follow a method the other
    measure, over = api.get(f"/devices/{gauge['id']}/commands").json()
    assert measure["id"] == "measure"
    assert (over["id"], over["label"], over["fields"]) == ("start_over", "Start over", []) and over["confirm"]
    daemon.says = "Its Actions were started"
    ran = api.post(f"/devices/{function['id']}/commands/run_now")
    assert (ran.status_code, ran.json()) == (200, {"said": "Its Actions were started"})
    api.post(f"/devices/{gauge['id']}/commands/measure", json={"fields": {"samples": 3}})
    by = "the user kyle, through the API"
    assert daemon.asked_for == [
        ("command", function["id"], "run_now", {}, by),
        ("command", gauge["id"], "measure", {"samples": 3}, by),
    ]
    # Fields that don't fit are said by field, and what the device says of it as it says it
    daemon.refuse = DaemonRefused("Some fields aren't right", errors={"volume": "This is needed"})
    wrong = api.post(f"/devices/{function['id']}/commands/run_now")
    assert (wrong.status_code, wrong.json()) == (
        400,
        {"error": "Some fields aren't right", "errors": {"volume": "This is needed"}},
    )
    daemon.refuse = DaemonRefused("The device isn't running")
    assert api.post(f"/devices/{function['id']}/commands/run_now").status_code == 502
    assert api.post("/devices/nothing/commands/run_now").status_code == 404
    assert api.post(f"/devices/{function['id']}/commands/run_now", json={"field": 1}).status_code == 400

    assert api.post("/clock/right").json() == {"right": True}
    assert daemon.asked_for[-1] == ("clock", by)
    daemon.up = False
    assert api.post("/clock/right").status_code == 503


def test_the_location_through_the_api(api, daemon, database):
    assert api.get("/location").json() == {"latitude": None, "longitude": None}
    greenwich = {"latitude": 51.4779, "longitude": -0.0015}
    assert api.put("/location", json=greenwich).json() == greenwich
    assert api.get("/location").json() == greenwich and daemon.asked_for == [("location",)]
    for wrong, said in (
        ({"latitude": 91, "longitude": 0}, "between -90 and 90"),
        ({"latitude": 51, "longitude": 181}, "between -180 and 180"),
        ({"latitude": 51, "longitude": None}, "takes both"),
    ):
        refused = api.put("/location", json=wrong)
        assert refused.status_code == 400 and said in refused.json()["error"]
    assert api.put("/location", json={"latitude": 51}).status_code == 400
    assert api.get("/location").json() == greenwich
    # Who sees the devices doesn't see where they are
    sees = key_with(api, database, "Sees", "view_settings", "edit_controllers")
    assert (
        api.get("/location", key=sees).status_code == api.put("/location", json=greenwich, key=sees).status_code == 403
    )
    nowhere = {"latitude": None, "longitude": None}
    assert api.put("/location", json=nowhere).json() == api.get("/location").json() == nowhere


def test_what_runs_devices_through_the_api_needs_the_permission_to(api, daemon, database):
    function = api.post("/devices", json={"kind": "function", "module": "run_actions"}).json()
    gauge = api.post("/devices", json={"module": "gauge"}).json()
    wait = api.post("/devices", json={"kind": "action", "module": "wait", "parent_id": function["id"]}).json()
    stop = api.post("/devices", json={"kind": "action", "module": "activate", "parent_id": function["id"]}).json()
    stops = {"options": {"device": {"device": gauge["id"]}, "do": "deactivate"}}

    # A role that changes settings and doesn't run devices
    sets = key_with(api, database, "Sets", "view_settings", "edit_settings")
    # Options that choose a device to activate or to command would run it in its place
    refused = api.patch(f"/devices/{stop['id']}", json=stops, key=sets)
    assert (
        refused.status_code == 403
        and "its options choose a device to activate or to run a command of" in (refused.json()["error"])
    )
    new = {"kind": "action", "module": "activate", "parent_id": function["id"]}
    assert api.post("/devices", json=new | stops, key=sets).status_code == 403
    assert api.get(f"/devices/{stop['id']}").json()["options"]["device"] is None
    # Without options it's added. Saving it is refused whatever is changed, as its page refuses the whole form.
    assert api.post("/devices", json=new, key=sets).status_code == 201
    for change in ({"name": "Stop it"}, {"no_wait": True}, {"log_level": "debug"}):
        assert api.patch(f"/devices/{stop['id']}", json=change, key=sets).status_code == 403, change
    assert api.get(f"/devices/{stop['id']}").json()["name"] != "Stop it"
    assert api.patch(f"/devices/{wait['id']}", json={"options": {"seconds": 5}}, key=sets).status_code == 200
    assert api.post(f"/devices/{wait['id']}/move", json={"after": None}, key=sets).status_code == 200
    for path, body in (
        (f"/devices/{wait['id']}/run", None),
        (f"/devices/{function['id']}/actions/run", None),
        (f"/devices/{function['id']}/commands/run_now", None),
        ("/clock/right", None),
    ):
        assert api.post(path, json=body, key=sets).status_code == 403, path
    assert api.patch(f"/devices/{wait['id']}", json={"enabled": True}, key=sets).status_code == 403
    assert "asked_for" not in daemon.__dict__

    # One that runs devices and doesn't change settings
    runs = key_with(api, database, "Runs", "view_settings", "edit_controllers")
    assert api.patch(f"/devices/{wait['id']}", json={"enabled": True}, key=runs).status_code == 200
    assert api.post(f"/devices/{wait['id']}/run", key=runs).status_code == 200
    assert api.post(f"/devices/{function['id']}/commands/run_now", key=runs).status_code == 200
    assert api.post("/clock/right", key=runs).status_code == 200
    for path, body in ((f"/devices/{wait['id']}/move", {"after": None}), ("/devices", new)):
        assert api.post(path, json=body, key=runs).status_code == 403, path
    assert api.patch(f"/devices/{stop['id']}", json=stops, key=runs).status_code == 403
    assert api.patch(f"/devices/{wait['id']}", json={"no_wait": True}, key=runs).status_code == 403

    # With both it's saved
    both = key_with(api, database, "Both", "view_settings", "edit_settings", "edit_controllers")
    saved = api.patch(f"/devices/{stop['id']}", json=stops | {"enabled": True}, key=both)
    assert saved.status_code == 200 and saved.json()["options"]["device"] == {"device": gauge["id"]}
    # What it sees needs the permission to see settings
    blind = key_with(api, database, "Blind", "edit_controllers")
    for path in (f"/devices/{function['id']}/actions", f"/devices/{function['id']}/uses"):
        assert api.get(path, key=blind).status_code == 403
    assert api.get(f"/devices/{function['id']}/commands", key=blind).status_code == 403
