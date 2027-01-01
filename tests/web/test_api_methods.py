"""The API's addresses for methods: schedules and programs."""

from pathlib import Path
from zoneinfo import ZoneInfo

from mycodo.zone import find_zone, zone_named

from .test_api import api, daemon, key_of, store  # noqa: F401

DAY = "2027-03-01T00:00:00+00:00"
NEXT_DAY = "2027-03-02T00:00:00+00:00"


def day_and_night(api):  # noqa: F811
    made = api.post("/methods", json={"type": "schedule", "name": "Day and night", "settings": {"kind": "temperature"}})
    assert made.status_code == 201
    method_id = made.json()["id"]
    api.post(f"/methods/{method_id}/rows", json={"options": {"time": "08:00:00", "value": 20}})
    return api.post(f"/methods/{method_id}/rows", json={"options": {"time": "20:00:00", "value": 15}}).json()


def test_a_method_is_added_read_changed_and_deleted(api, daemon):  # noqa: F811
    day = day_and_night(api)
    assert (day["type"], day["name"], day["fault"], day["laid"]) == ("schedule", "Day and night", "", [])
    assert day["settings"]["kind"] == "temperature" and day["settings"]["cycle"] == "day"
    assert [(row["time"], row["value"]) for row in day["rows"]] == [("08:00:00", 20.0), ("20:00:00", 15.0)]
    assert all(row["id"] for row in day["rows"])
    assert api.get(f"/methods/{day['id']}").json() == day
    assert api.get("/methods").json() == [day]
    # The daemon is told of each change
    assert daemon.reloaded == [("method", day["id"])] * 3
    changed = api.patch(f"/methods/{day['id']}", json={"name": "Days", "settings": {"lowest": 10}})
    assert changed.status_code == 200
    assert (changed.json()["name"], changed.json()["settings"]["lowest"]) == ("Days", 10.0)
    copied = api.post(f"/methods/{day['id']}/copy")
    assert copied.status_code == 201 and copied.json()["name"] == "Days (copy)"
    named = api.post(f"/methods/{day['id']}/copy", json={"name": "Nights"})
    assert named.json()["name"] == "Nights"
    assert api.delete(f"/methods/{named.json()['id']}").status_code == 204
    assert [one["name"] for one in api.get("/methods").json()] == ["Days", "Days (copy)"]
    assert daemon.reloaded[-1] == ("method", named.json()["id"])
    assert api.get("/methods/nothing").status_code == 404
    assert api.delete("/methods/nothing").status_code == 404


def test_points_are_changed_moved_deleted_and_set_all_at_once(api):  # noqa: F811
    day = day_and_night(api)
    address = f"/methods/{day['id']}/rows"
    morning, evening = (row["id"] for row in day["rows"])
    changed = api.patch(f"{address}/{morning}", json={"options": {"value": 22, "then": "line"}})
    assert changed.json()["rows"][0] | {"value": 22.0, "then": "line"} == changed.json()["rows"][0]
    # After null is first, left out is no move
    noon = api.post(address, json={"options": {"time": "06:00:00", "value": 18}, "after": None}).json()
    assert [row["time"] for row in noon["rows"]] == ["06:00:00", "08:00:00", "20:00:00"]
    same = api.patch(f"{address}/{evening}", json={"options": {"value": 14}}).json()
    assert [row["time"] for row in same["rows"]] == ["06:00:00", "08:00:00", "20:00:00"]
    refused = api.patch(f"{address}/{evening}", json={"after": None})
    assert refused.status_code == 400 and refused.json()["row"] == 2
    assert api.delete(f"{address}/{noon['rows'][0]['id']}").json()["rows"] == same["rows"][1:]
    assert api.delete(f"{address}/nothing").status_code == 404
    # What a method's rows are read as is what they can be set as
    rows = same["rows"][1:]
    rows[1]["value"] = 12
    put = api.ask("PUT", address, json=[*rows, {"time": "23:00:00", "value": 10}])
    assert put.status_code == 200
    assert [row["value"] for row in put.json()["rows"]] == [22.0, 12.0, 10.0]
    assert [row["id"] for row in put.json()["rows"]][:2] == [morning, evening]
    assert api.ask("PUT", address, json=[]).json()["rows"] == []


def test_what_is_wrong_is_said_with_its_row(api):  # noqa: F811
    day = day_and_night(api)
    wrong = api.post(f"/methods/{day['id']}/rows", json={"options": {"time": "12:00:00", "value": 18}})
    assert wrong.status_code == 400
    assert wrong.json()["row"] == 3 and wrong.json()["error"].startswith("Point 3 is at")
    wrong = api.patch(f"/methods/{day['id']}", json={"settings": {"cycle": "daily"}})
    assert wrong.status_code == 400 and wrong.json()["row"] is None and "cycle: one of" in wrong.json()["error"]
    wrong = api.post("/methods", json={"type": "daily", "name": "X"})
    assert wrong.status_code == 400 and "type" in wrong.json()["errors"]
    wrong = api.post("/methods", json={"type": "schedule", "name": "X", "colour": "red"})
    assert wrong.json()["errors"] == {"colour": "There's no such field here"}
    assert api.get(f"/methods/{day['id']}").json() == day


def test_a_method_is_laid_over_and_what_uses_one_is_listed(api):  # noqa: F811
    day = day_and_night(api)
    factor = api.post("/methods", json={"type": "schedule", "name": "Factor", "settings": {"cycle": "once"}}).json()
    laid = api.post(f"/methods/{day['id']}/laid", json={"how": "times", "method": factor["id"]})
    assert laid.status_code == 201
    entry = laid.json()["laid"][0]
    assert entry | {"how": "times", "method": factor["id"], "name": "Factor", "finished": "last"} == entry
    uses = api.get(f"/methods/{factor['id']}/used_by").json()
    assert uses == [{"by": "Day and night", "kind": "method", "id": day["id"], "option": "laid over it"}]
    in_use = api.delete(f"/methods/{factor['id']}")
    assert in_use.status_code == 409 and in_use.json()["error"] == "Factor is used by Day and night"
    assert in_use.json()["uses"] == [{"by": "Day and night", "option": "laid over it", "kind": "method"}]
    changed = api.patch(f"/methods/{day['id']}/laid/{entry['id']}", json={"finished": "finished"})
    assert changed.json()["laid"][0]["finished"] == "finished"
    wrong = api.patch(f"/methods/{day['id']}/laid/{entry['id']}", json={"how": "plus"})
    assert wrong.status_code == 400 and wrong.json()["row"] == 1
    assert api.delete(f"/methods/{day['id']}/laid/{entry['id']}").json()["laid"] == []
    assert api.delete(f"/methods/{factor['id']}").status_code == 204


def test_reading_needs_to_see_settings_and_changing_to_edit_them(api):  # noqa: F811
    day = day_and_night(api)
    guest, user = key_of(api, "guest"), key_of(api, "monitor")
    address = f"/methods/{day['id']}"
    for path in ("/methods", address, f"{address}/used_by", f"{address}/curve?begin={DAY}&end={NEXT_DAY}"):
        assert api.get(path.replace("+", "%2B"), key=user).status_code == 200, path
        assert api.get(path.replace("+", "%2B"), key=guest).status_code == 403, path
        assert api.get(path.replace("+", "%2B"), key=None).status_code == 401, path
    row = day["rows"][0]["id"]
    changes = [
        ("POST", "/methods", {"type": "schedule", "name": "X"}),
        ("PATCH", address, {"name": "X"}),
        ("DELETE", address, None),
        ("POST", f"{address}/copy", None),
        ("PUT", f"{address}/rows", []),
        ("POST", f"{address}/rows", {"options": {}}),
        ("PATCH", f"{address}/rows/{row}", {"options": {"value": 1}}),
        ("DELETE", f"{address}/rows/{row}", None),
        ("POST", f"{address}/laid", {"how": "times", "method": day["id"]}),
        ("PATCH", f"{address}/laid/x", {"how": "plus"}),
        ("DELETE", f"{address}/laid/x", None),
    ]
    for method, path, body in changes:
        assert api.ask(method, path, key=user, json=body).status_code == 403, (method, path)
    assert api.get(address).json() == day


def test_a_schedule_is_drawn_by_its_points(api):  # noqa: F811
    day = day_and_night(api)
    drawn = api.get(f"/methods/{day['id']}/curve", params={"begin": DAY, "end": NEXT_DAY, "zone": "UTC"})
    assert drawn.status_code == 200 and "band" not in {key for key, value in drawn.json().items() if value}
    points = [(when[11:16], value) for when, value in drawn.json()["points"]]
    assert points == [
        ("00:00", 15.0),
        ("08:00", 15.0),
        ("08:00", 20.0),
        ("20:00", 20.0),
        ("20:00", 15.0),
        ("00:00", 15.0),
    ]
    # In another zone its 08:00 is another moment
    berlin = api.get(f"/methods/{day['id']}/curve", params={"begin": DAY, "end": NEXT_DAY, "zone": "Europe/Berlin"})
    assert [when[11:16] for when, _ in berlin.json()["points"]][1] == "07:00"
    wrong = api.get(f"/methods/{day['id']}/curve", params={"begin": DAY, "end": NEXT_DAY, "zone": "Mars/Base"})
    assert wrong.status_code == 400 and wrong.json()["error"].startswith("That's no time zone")
    wrong = api.get(f"/methods/{day['id']}/curve", params={"begin": NEXT_DAY, "end": DAY})
    assert wrong.status_code == 400 and wrong.json()["error"] == "The end is after the beginning"
    assert (
        api.get(f"/methods/{day['id']}/curve", params={"begin": "2027-03-01T00:00:00", "end": NEXT_DAY}).status_code
        == 400
    )
    assert api.get("/methods/nothing/curve", params={"begin": DAY, "end": NEXT_DAY}).status_code == 404


def test_a_long_stretch_is_drawn_as_a_band_and_a_program_from_its_start(api):  # noqa: F811
    day = day_and_night(api)
    years = api.get(
        f"/methods/{day['id']}/curve", params={"begin": DAY, "end": "2037-03-01T00:00:00+00:00", "zone": "UTC"}
    )
    assert years.status_code == 200 and years.json()["points"] is None
    band = years.json()["band"]
    assert len(band) == 240 and {(part["lowest"], part["highest"]) for part in band} == {(15.0, 20.0)}
    program = api.post("/methods", json={"type": "program", "name": "Cure", "settings": {"kind": "temperature"}}).json()
    rows = [{"length": 3600, "value": 30}, {"length": 3600, "value": 20, "does": "line"}, {"length": 3600, "value": 25}]
    assert api.ask("PUT", f"/methods/{program['id']}/rows", json=rows).status_code == 200
    drawn = api.get(
        f"/methods/{program['id']}/curve",
        params={"begin": DAY, "end": "2027-03-01T04:00:00+00:00", "start": "2027-03-01T00:30:00+00:00", "zone": "UTC"},
    )
    assert drawn.status_code == 200
    points = [(when[11:16], value) for when, value in drawn.json()["points"]]
    assert ("01:30", 30.0) in points and ("02:30", 25.0) in points
    assert points[-1] == ("04:00", None)


def test_the_systems_zone_is_found_by_name(tmp_path):
    zones = tmp_path / "usr" / "share" / "zoneinfo" / "Europe"
    zones.mkdir(parents=True)
    (zones / "Berlin").write_bytes(b"")
    nothing = tmp_path / "nothing"
    assert find_zone({"TZ": ":America/New_York"}, nothing, nothing) == ZoneInfo("America/New_York")
    assert find_zone({}, zones / "Berlin", nothing) == ZoneInfo("Europe/Berlin")
    named = tmp_path / "timezone"
    named.write_text("Asia/Tokyo\n")
    assert find_zone({"TZ": "Not/AZone"}, nothing, named) == ZoneInfo("Asia/Tokyo")
    assert find_zone({}, nothing, nothing) is None
    assert zone_named("../etc/passwd") is None and zone_named("") is None and zone_named(str(Path("/etc"))) is None


def test_a_point_is_changed_and_moved_in_one_request(api):  # noqa: F811
    day = day_and_night(api)
    morning, evening = (row["id"] for row in day["rows"])
    address = f"/methods/{day['id']}/rows/{evening}"
    assert api.patch(address, json={"options": {"time": "03:00:00"}}).status_code == 400
    both = api.patch(address, json={"options": {"time": "03:00:00"}, "after": None})
    assert both.status_code == 200
    assert [(row["id"], row["time"]) for row in both.json()["rows"]] == [(evening, "03:00:00"), (morning, "08:00:00")]
    missing = api.post(f"/methods/{day['id']}/rows", json={"options": {"time": "22:00:00"}})
    assert missing.status_code == 400 and missing.json()["row"] == 3
    assert missing.json()["error"].startswith("Point 3: value is missing")


def test_a_role_that_may_change_settings_and_not_see_them_is_not_given_a_method(api, database):  # noqa: F811
    from mycodo.db import Permission

    from .test_api import custom_key

    day = day_and_night(api)
    blind = custom_key(api, database, "Blind", Permission.EDIT_SETTINGS)
    refused = api.patch(f"/methods/{day['id']}", key=blind, json={"name": "Seen"})
    assert refused.status_code == 403 and "view_settings" in refused.json()["error"]
    assert api.post("/methods", key=blind, json={"type": "schedule", "name": "X"}).status_code == 403
    assert api.get(f"/methods/{day['id']}").json() == day


def test_a_program_that_waits_for_the_measurement(api):  # noqa: F811
    settings = {"kind": "temperature", "near": 2, "away": "over"}
    mash = api.post("/methods", json={"type": "program", "name": "Mash", "settings": settings}).json()
    assert (mash["settings"]["near"], mash["settings"]["away"]) == (2, "over")
    steps = [{"length": 3600, "value": 66, "counts": "near", "within": 1800}, {"length": 3600, "value": 98}]
    made = api.ask("PUT", f"/methods/{mash['id']}/rows", json=steps).json()
    assert [(row["counts"], row["near"], row["within"]) for row in made["rows"]] == [
        ("near", None, 1800),
        ("always", None, 0),
    ]
    # Drawn as if it were at each value at once
    found = api.get(f"/methods/{mash['id']}/curve", params={"begin": DAY, "end": NEXT_DAY}).json()["points"]
    assert {value for _, value in found} == {66, 98, None}
    refused = api.ask(
        "PUT", f"/methods/{mash['id']}/rows", json=[{"length": 60, "value": 66, "counts": "near", "near": 0}]
    )
    assert refused.status_code == 400 and "close enough" in refused.json()["error"]


def test_whats_to_do_in_a_step(api):  # noqa: F811
    mash = api.post("/methods", json={"type": "program", "name": "Mash", "settings": {"kind": "temperature"}}).json()
    rows = f"/methods/{mash['id']}/rows"
    steps = [{"length": 3600, "value": 66, "tasks": [{"text": "Add the grain", "waits": True}]}]
    [row] = api.ask("PUT", rows, json=steps).json()["rows"]
    [task] = row["tasks"]
    assert task == {
        "id": task["id"],
        "text": "Add the grain",
        "after": 0.0,
        "of": "begin",
        "waits": True,
        "ends": False,
        "by": None,
        "to": None,
        "side": "above",
        "heads_up": 0.0,
        "again": 0.0,
    }
    assert task["id"]
    # Sent back it stays the same one
    [again] = api.ask("PUT", rows, json=[row]).json()["rows"]
    assert again["tasks"] == [task]
    for wrong, why in (({"text": ""}, "say what"), ({"text": "A", "when": 5}, "isn't one of"), ("A", "tasks.0")):
        refused = api.ask("PUT", rows, json=[{"length": 60, "value": 1, "tasks": [wrong]}])
        assert refused.status_code == 400 and why in refused.json()["error"], refused.json()
    # Ticked off by what's measured, here by the program's own value
    warm = {"text": "It's warm", "by": "", "to": 60, "side": "above"}
    [row] = api.ask("PUT", rows, json=[{"length": 60, "value": 66, "tasks": [warm]}]).json()["rows"]
    assert {name: row["tasks"][0][name] for name in warm} == warm
    for wrong, why in (
        ({"by": "pump", "to": True}, "isn't one of the program's values"),
        ({"by": ""}, "once it's done"),
    ):
        refused = api.ask("PUT", rows, json=[{"length": 60, "value": 1, "tasks": [{"text": "A", **wrong}]}])
        assert refused.status_code == 400 and why in refused.json()["error"], refused.json()


def test_a_program_has_other_values_beside_its_own(api):  # noqa: F811
    settings = {
        "kind": "temperature",
        "others": [{"name": "Hot water", "kind": "temperature"}, {"name": "Pump", "on_off": True}],
    }
    mash = api.post("/methods", json={"type": "program", "name": "Mash", "settings": settings}).json()
    others = mash["settings"]["others"]
    assert [(one["id"], one["name"]) for one in others] == [("hot_water", "Hot water"), ("pump", "Pump")]
    rows = f"/methods/{mash['id']}/rows"
    step = {"length": 0, "value": 66, "others": {"hot_water": 75, "pump": True}, "counts": "near", "by": "hot_water"}
    step |= {"side": "above", "longest": 3600, "attended": True}
    [row] = api.ask("PUT", rows, json=[step]).json()["rows"]
    assert {name: row[name] for name in step} == step and row["then"] == "stop"
    refused = api.ask("PUT", rows, json=[step | {"by": "mash"}])
    assert refused.status_code == 400 and "a value that the program doesn't have: mash" in refused.json()["error"]
    # One that's taken away goes out of the steps, unless a step waits for it
    refused = api.ask("PATCH", f"/methods/{mash['id']}", json={"settings": {"others": [others[1]]}})
    assert refused.status_code == 400
    gone = api.ask("PATCH", f"/methods/{mash['id']}", json={"settings": {"others": [others[0]]}}).json()
    assert gone["rows"][0]["others"] == {"hot_water": 75}
