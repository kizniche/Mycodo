"""A list option on a device's page: its items, one to add, one to remove, and the units a kind is measured in."""

import re

from . import test_devices

# The pages' own fixtures: a browser logged in as the Admin, and the daemon as a test plays it
client, daemon = test_devices.client, test_devices.daemon


def shown(page):
    """The page as a browser with scripts has it."""
    return re.sub(r"<noscript>.*?</noscript>", "", page, flags=re.S)


def form(client, **fields):
    """The MQTT Input's settings as a browser sends them, with what a test fills in."""
    sent = {
        "csrf": client.csrf,
        "name": "Sensors",
        "log_level": "info",
        "shown.host": "1",
        "option.host": "localhost",
        "shown.port": "1",
        "option.port": "1883",
        "shown.values": "1",
        "shown.silence": "1",
        "option.silence": "0",
        "shown.username": "1",
        "option.username": "",
        "shown.password": "1",
        "option.password": "",
    }
    return sent | fields


def row(place, item_id="", **typed):
    """One row of the list: its fields as the page has them."""
    sent = {f"option.values.{place}.id": item_id}
    for name in ("topic", "path", "kind", "unit", "name"):
        sent[f"shown.values.{place}.{name}"] = "1"
        sent[f"option.values.{place}.{name}"] = typed.get(name, "")
    return sent


def test_items_are_added_changed_and_removed_on_the_page(client):
    added = client.post("/inputs/add", data={"csrf": client.csrf, "module": "mqtt_subscribe"})
    path = added.headers["location"].split("?")[0]
    device_id = path.rsplit("/", 1)[1]
    page = shown(client.get(path).text)
    # No items yet: an empty one to add the first
    assert (
        "Value 1" in page
        and "Add value" in page
        and 'name="option.values.0.topic"' in page
        and 'name="option.values.1.topic"' not in page
    )
    assert 'name="option.values.0.kind"' in page and "Choose what it measures first." in page
    # Filled in and saved: an item, and its measurement
    saved = client.post(
        path, data=form(client, **row(0, topic="tank/temp", kind="temperature", unit="celsius", name="Tank"))
    )
    assert saved.status_code == 303
    device = client.devices.get(device_id)
    (item,) = device.options["values"]
    assert item["id"] and [(one.id, one.kind, one.name) for one in device.measurements] == [
        (item["id"], "temperature", "Tank")
    ]
    page = shown(client.get(path).text)
    # The saved one with its ID and a button to remove it, and another when it's asked for
    assert f'name="option.values.0.id" value="{item["id"]}"' in page and '"option.values.0.remove"' in page
    assert 'name="option.values.1.topic"' not in page
    # Its units are those of what it measures
    assert (
        '<option value="fahrenheit">' in page
        and '<option value="percent">' not in page.split("values.0.unit")[1].split("</select>")[0]
    )
    # The empty one left empty adds nothing; a unit that isn't one of its kind's is said at its field
    wrong = client.post(
        path,
        data=form(
            client,
            **row(0, item["id"], topic="tank/temp", kind="temperature", unit="percent"),
            **row(1),
        ),
    )
    assert wrong.status_code == 400 and "Temperature is measured in" in wrong.text
    assert len(client.devices.get(device_id).options["values"]) == 1
    # Another added, the first removed: its measurement goes, the new one comes
    both = form(
        client,
        **row(0, item["id"], topic="tank/temp", kind="temperature", unit="celsius"),
        **{"option.values.0.remove": "1"},
        **row(1, topic="air", path="rh", kind="humidity", unit="percent"),
    )
    assert client.post(path, data=both).status_code == 303
    device = client.devices.get(device_id)
    assert [(one.kind, one.source_unit) for one in device.measurements] == [("humidity", "percent")]
    assert device.options["values"][0]["topic"] == "air" and device.options["values"][0]["id"] != item["id"]


def test_the_units_follow_the_kind_chosen(client):
    added = client.post("/inputs/add", data={"csrf": client.csrf, "module": "mqtt_subscribe"})
    path = added.headers["location"].split("?")[0]
    # The kind changes the units offered: the form is drawn again for it
    page = shown(client.get(path).text)
    assert 'name="option.values.0.kind" hx-post' in page
    drawn = client.post(f"{path}/form", data=form(client, **row(0, kind="pressure"))).text
    units = drawn.split('name="option.values.0.unit"')[1].split("</select>")[0]
    assert 'value="pascal"' in units and 'value="celsius"' not in units
