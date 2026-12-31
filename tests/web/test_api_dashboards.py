"""The API's addresses for dashboards and their widgets."""

import asyncio
from datetime import UTC, datetime, timedelta

from mycodo.measurements import Point
from mycodo.widgets import WIDGETS

from .test_api import api, daemon, key_of, store  # noqa: F401


def gauge(api):  # noqa: F811
    return api.post("/devices", json={"module": "gauge", "name": "Tank"}).json()


def test_dashboards_are_added_changed_and_deleted(api):  # noqa: F811
    made = api.post("/dashboards", json={"name": "Tent"})
    assert made.status_code == 201
    tent = made.json()
    assert (tent["name"], tent["row_height"], tent["widgets"]) == ("Tent", 28, [])
    house = api.post("/dashboards", json={"name": "House"}).json()
    changed = api.patch(f"/dashboards/{house['id']}", json={"name": "Home", "row_height": 40, "after": None})
    assert (changed.status_code, changed.json()["name"], changed.json()["row_height"]) == (200, "Home", 40)
    assert [one["name"] for one in api.get("/dashboards").json()] == ["Home", "Tent"]
    # Left out is no move
    api.patch(f"/dashboards/{house['id']}", json={"name": "House"})
    assert [one["name"] for one in api.get("/dashboards").json()] == ["House", "Tent"]
    assert api.post(f"/dashboards/{tent['id']}/copy", json={"name": "Tent 2"}).json()["name"] == "Tent 2"
    assert api.post(f"/dashboards/{tent['id']}/copy").json()["name"] == "Tent (copy)"
    assert api.delete(f"/dashboards/{tent['id']}").status_code == 204
    assert api.get(f"/dashboards/{tent['id']}").status_code == 404
    for wrong in ({"name": ""}, {"row_height": 500}, {"row_height": "40"}, {"locked": True}):
        assert api.patch(f"/dashboards/{house['id']}", json=wrong).status_code == 400, wrong


def test_widgets_are_added_changed_and_removed(api):  # noqa: F811
    kinds = {one["id"]: one for one in api.get("/widget_kinds").json()}
    assert set(kinds) == set(WIDGETS)
    assert "lines" in [option["id"] for option in kinds["graph"]["options"]]
    tank, tent = gauge(api), api.post("/dashboards", json={"name": "Tent"}).json()
    line = {"measurement": {"measurement": tank["measurements"][0]["id"]}, "color": "teal"}
    made = api.post(
        f"/dashboards/{tent['id']}/widgets",
        json={"kind": "graph", "name": "Climate", "options": {"lines": [line], "length": 6}},
    )
    assert made.status_code == 201
    graph = made.json()
    assert graph["place"] == {"x": 0, "y": 0, "width": 24, "height": 13} and graph["dashboard"] == tent["id"]
    assert api.get(f"/widgets/{graph['id']}").json() == graph
    assert api.get(f"/dashboards/{tent['id']}").json()["widgets"] == [graph]
    # Options that aren't given stay
    place = {"x": 12, "y": 3, "width": 12, "height": 6}
    changed = api.patch(f"/widgets/{graph['id']}", json={"options": {"slider": True}, "place": place}).json()
    assert changed["options"] == graph["options"] | {"slider": True} and changed["place"] == place
    copied = api.post(f"/widgets/{graph['id']}/copy")
    assert copied.status_code == 201 and copied.json()["place"]["y"] == 9
    wrong = api.patch(f"/widgets/{graph['id']}", json={"options": {"length": -1}})
    assert wrong.status_code == 400 and "length" in wrong.json()["errors"]
    for refused in ({"place": {"x": 0, "y": 0, "width": 25, "height": 1}}, {"place": {"x": 0}}, {"kind": "text"}):
        assert api.patch(f"/widgets/{graph['id']}", json=refused).status_code == 400, refused
    assert api.post(f"/dashboards/{tent['id']}/widgets", json={"kind": "weather"}).status_code == 404
    assert api.delete(f"/widgets/{graph['id']}").status_code == 204
    assert api.get(f"/widgets/{graph['id']}").status_code == 404


def test_what_a_phone_shows(api):  # noqa: F811
    tent = api.post("/dashboards", json={"name": "Tent"}).json()
    here, widgets = f"/dashboards/{tent['id']}", f"/dashboards/{tent['id']}/widgets"
    a = api.post(widgets, json={"kind": "text"}).json()
    b = api.post(widgets, json={"kind": "text", "phone": {"height": 200, "hidden": True}}).json()
    assert a["phone"] == {"height": None, "hidden": False} and b["phone"] == {"height": 200, "hidden": True}
    assert api.get(here).json()["phone_order"] == [a["id"], b["id"]]
    # What's given changes, the rest stays
    assert api.patch(f"/widgets/{b['id']}", json={"phone": {"hidden": False}}).json()["phone"]["height"] == 200
    assert api.patch(f"/widgets/{b['id']}", json={"phone": {"height": None}}).json()["phone"] == a["phone"]
    assert api.patch(here, json={"phone_order": [b["id"], a["id"]]}).json()["phone_order"] == [b["id"], a["id"]]
    assert api.patch(here, json={"name": "Tent 2"}).json()["phone_order"] == [b["id"], a["id"]]
    assert api.patch(here, json={"phone_order": None}).json()["phone_order"] == [a["id"], b["id"]]
    for refused in ({"height": 49}, {"height": "90"}, {"position": 3}):
        assert api.patch(f"/widgets/{a['id']}", json={"phone": refused}).status_code == 400, refused
        assert api.post(widgets, json={"kind": "text", "phone": refused}).status_code == 400, refused


def test_a_graphs_values(api, store):  # noqa: F811
    tank, tent = gauge(api), api.post("/dashboards", json={"name": "Tent"}).json()
    measurement, now = tank["measurements"][0]["id"], datetime.now(UTC)
    asyncio.run(store.write([Point(measurement, now - timedelta(minutes=n), 20.0) for n in (1, 2, 90)]))
    options = {"lines": [{"measurement": {"measurement": measurement}}], "length": 1}
    graph = api.post(f"/dashboards/{tent['id']}/widgets", json={"kind": "graph", "options": options}).json()
    found = api.get(f"/widgets/{graph['id']}/values")
    assert found.status_code == 200
    assert [value for _, value in found.json()["lines"][0]["points"] if value is not None] == [20.0, 20.0]
    assert found.json()["to"] - found.json()["from"] == 3600 * 1000
    longer = api.get(f"/widgets/{graph['id']}/values", params={"span": 7200}).json()
    assert len([one for one in longer["lines"][0]["points"] if one[1] is not None]) == 3
    assert api.get(f"/widgets/{graph['id']}/values", params={"span": -1}).status_code == 400
    text = api.post(f"/dashboards/{tent['id']}/widgets", json={"kind": "text"}).json()
    assert api.get(f"/widgets/{text['id']}/values").json() == {"error": "That widget isn't a graph"}


def test_what_a_role_may_do_with_dashboards(api):  # noqa: F811
    tent = api.post("/dashboards", json={"name": "Tent"}).json()
    widget = api.post(f"/dashboards/{tent['id']}/widgets", json={"kind": "text"}).json()
    kiosk, guest = key_of(api, "kiosk"), key_of(api, "guest")
    looks = ("/dashboards", f"/dashboards/{tent['id']}", "/widget_kinds", f"/widgets/{widget['id']}")
    assert [api.get(path, key=kiosk).status_code for path in looks] == [200] * 4
    assert [api.get(path, key=guest).status_code for path in looks] == [403] * 4
    for method, path in (
        ("POST", "/dashboards"),
        ("PATCH", f"/dashboards/{tent['id']}"),
        ("DELETE", f"/dashboards/{tent['id']}"),
        ("POST", f"/dashboards/{tent['id']}/copy"),
        ("POST", f"/dashboards/{tent['id']}/widgets"),
        ("PATCH", f"/widgets/{widget['id']}"),
        ("DELETE", f"/widgets/{widget['id']}"),
        ("POST", f"/widgets/{widget['id']}/copy"),
    ):
        json = {"name": "x", "kind": "text"} if path.endswith("/widgets") else {"name": "x"}
        assert api.ask(method, path, key=kiosk, json=json).status_code == 403, (method, path)
