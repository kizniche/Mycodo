"""The API's addresses for Blueprints, and for what's set up with one."""

import pytest

from .test_api import Api
from .test_blueprints import client, daemon  # noqa: F401

KETTLE = {
    "name": "Kettle probe",
    "options": {"city": "Lier", "api_key": "s3cret-key", "i2c": {"bus": 1, "address": "0x76"}},
}
ANSWERS = {"probe": {"new": "test_sensor", "channel": 0}, "heater": {"new": "test_relays", "channel": 0}}


@pytest.fixture
def api(client):  # noqa: F811
    admin = next(one for one in client.users.all() if one.name == "kyle")
    found = Api(client, client.users.add_api_key(admin.id, "tests")[0])
    found.users, found.devices = client.users, client.devices
    return found


def brewing(api):
    begun = api.post("/setups", json={"blueprint": "brewing", "name": "Saturday", "answers": ANSWERS})
    assert begun.status_code == 201, begun.text
    return begun.json()


def test_the_blueprints_there_are(api):
    found = {one["id"]: one for one in api.get("/blueprints").json()}
    assert set(found) == {"brewing", "system_measurements"}
    assert [part["id"] for part in found["brewing"]["parts"]] == ["boil", "ferment"]
    assert found["system_measurements"]["parts"] == [] and "every" in str(found["system_measurements"]["questions"])
    assert api.get("/blueprints/brewing").json() == found["brewing"]
    assert api.get("/blueprints/nothing").status_code == 404


def test_from_the_answers_to_all_of_it_and_away_again(api, daemon):  # noqa: F811
    begun = brewing(api)
    at = f"/setups/{begun['id']}"
    assert (begun["added_at"], begun["parts"], begun["being_set_up"], begun["devices"]) == (None, [], ["boil"], {})
    plan = api.get(f"{at}/plan").json()
    probe = next(one for one in plan["devices"] if one["name"] == "probe")
    assert probe["can_be_tried"] and probe["take"] == "add" and probe["missing"] == ["City"]
    changed = api.patch(at, json={"devices": {"probe": KETTLE, "relays": {"take": "leave_out"}}})
    assert changed.status_code == 200, changed.text
    answer = api.get(f"{at}/plan")
    # The key is never given out
    assert "s3cret-key" not in answer.text and "s3cret-key" not in changed.text + api.get(at).text
    plan = answer.json()
    planned = {one["name"]: one for one in plan["devices"]}
    assert plan["ready"] and planned["relays"]["take"] == "leave_out" and planned["probe"]["title"] == "Kettle probe"
    assert planned["probe"]["saved_secrets"] == ["api_key"] and planned["probe"]["options"]["api_key"] is None
    assert planned["control"]["options"]["raise_output"] == {"channel": "@heater.0"}
    # What isn't given stays, and the key with it, also when the options are sent back as they were given out
    api.patch(at, json={"devices": {"probe": {"options": planned["probe"]["options"] | {"offset": 2}}}})
    tried = api.post(f"{at}/try", json={"device": "probe"})
    assert tried.json()["works"] is True and tried.json()["values"][0]["value"] == 21.52
    module, options = daemon.tried[-1]
    assert (module, options["api_key"], options["offset"], options["city"]) == ("test_sensor", "s3cret-key", 2, "Lier")
    assert next(one for one in api.get(f"{at}/plan").json()["devices"] if one["name"] == "probe")["tried"]["works"]
    assert api.post(f"{at}/try", json={"device": "control"}).status_code == 400
    assert api.devices.all() == []
    added = api.post(f"{at}/add")
    assert added.status_code == 200 and set(added.json()["devices"]) == {"probe", "heater", "air", "control"}
    assert api.get("/setups").json() == [added.json()] and len(added.json()["dashboards"]) == 1
    assert api.post(f"{at}/add").status_code == 400 and api.get(f"{at}/plan").status_code == 400
    assert api.post(f"{at}/activate").json() == {"problems": {}}
    assert all(one.enabled for one in api.devices.all())
    # Another part, given up and then added
    more = api.post(f"{at}/parts", json={"parts": ["ferment"]})
    assert more.json()["being_set_up"] == ["ferment"] and more.json()["parts"] == ["boil"]
    assert api.post(f"{at}/forget").status_code == 204 and api.get(at).json()["being_set_up"] is None
    api.post(f"{at}/parts", json={"parts": ["ferment"]})
    assert api.post(f"{at}/add").json()["parts"] == ["boil", "ferment"]
    assert api.delete(f"{at}?part=mash").status_code == 400
    assert len(api.delete(f"{at}?part=ferment").json()["dashboards"]) == 1
    assert len(api.delete(at).json()["devices"]) == 4
    assert api.devices.all() == [] and api.get(at).status_code == 404 and api.get("/dashboards").json() == []


def test_whats_wrong_is_said(api):
    begun = brewing(api)
    at = f"/setups/{begun['id']}"
    api.patch(at, json={"answers": {"probe": None}, "devices": {}})
    plan = api.get(f"{at}/plan").json()
    assert plan["ready"] is False and "needs an answer" in plan["problems"]["probe"]
    refused = api.post(f"{at}/add")
    assert refused.status_code == 400 and "needs an answer" in refused.json()["errors"]["probe"]
    assert api.devices.all() == []
    for wrong in ({"name": ""}, {"brew": 1}, {"devices": {"air": {"take": "both"}}}):
        assert api.patch(at, json=wrong).status_code == 400, wrong
    assert api.patch(at, json={"devices": {"nothing": {"take": "leave_out"}}}).status_code == 404
    assert api.post("/setups", json={"blueprint": "nothing"}).status_code == 404
    # A draft is given up, and nothing goes with it
    assert api.delete(at).json() == {"devices": [], "dashboards": [], "staying": []}
    assert api.get("/setups").json() == []


def test_what_something_else_uses_isnt_deleted_unasked(api):
    begun = api.post("/setups", json={"blueprint": "system_measurements"}).json()
    at, devices = f"/setups/{begun['id']}", api.post(f"/setups/{begun['id']}/add").json()["devices"]
    heat = api.devices.get(devices["heat"]).measurements[0].id
    keeps = {"measurement": {"measurement": heat}}
    mine = {"kind": "function", "module": "test_regulator", "name": "Mine", "options": keeps}
    assert api.post("/devices", json=mine).status_code == 201
    refused = api.delete(at)
    assert refused.status_code == 409 and refused.json()["uses"][0]["by"] == "Mine"
    assert api.delete(f"{at}?clear_uses=true").status_code == 200
    assert [one.name for one in api.devices.all()] == ["Mine"]


def test_code_needs_who_may_edit_it(api):
    at = f"/setups/{brewing(api)['id']}"
    roles = {role.key: role.id for role in api.users.roles()}
    key = api.users.add_api_key(api.users.add("ed", "another password", roles["editor"]).id, "tests")[0]
    code = {"devices": {"control": {"options": {"code": "print('hers')"}}}}
    refused = api.patch(at, json=code, key=key)
    assert refused.status_code == 400 and "permission to edit code" in refused.json()["error"]
    assert "hers" not in api.get(f"{at}/plan").text
    assert api.patch(at, json={"devices": {"control": {"options": {"setpoint": 30}}}}, key=key).status_code == 200
    assert api.patch(at, json=code).status_code == 200 and "hers" in api.get(f"{at}/plan").text


def test_who_may(api):
    at = f"/setups/{brewing(api)['id']}"
    roles = {role.key: role.id for role in api.users.roles()}
    key = api.users.add_api_key(api.users.add("watcher", "another password", roles["monitor"]).id, "tests")[0]
    assert api.get("/blueprints", key=key).status_code == 200 and api.get(at, key=key).status_code == 200
    assert api.get(f"{at}/plan", key=key).status_code == 403
    for path in ("/add", "/activate", "/forget"):
        assert api.post(at + path, key=key).status_code == 403
    assert api.post(f"{at}/try", json={"device": "probe"}, key=key).status_code == 403
    assert api.post("/setups", json={"blueprint": "brewing"}, key=key).status_code == 403
    assert api.patch(at, json={"name": "Mine"}, key=key).status_code == 403
    assert api.delete(at, key=key).status_code == 403
    assert api.get("/blueprints", key=None).status_code == 401
