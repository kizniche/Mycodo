"""Measurements the user lists: an Input whose measurements are the items of one of its options."""

import pytest

from mycodo.registry import InvalidOptions, Registry
from mycodo.services import DeviceService


@pytest.fixture
def devices(database, tmp_path):
    return DeviceService(database, Registry.with_builtin(packages=False), sys=tmp_path / "sys")


def listed(*values):
    return {"host": "localhost", "values": list(values)}


def test_each_item_is_a_measurement_that_keeps_its_id(devices):
    added = devices.add("input", "mqtt_subscribe")
    # Nothing listed yet, nothing measured
    assert added.measurements == ()
    tank = {"topic": "tank/temp", "kind": "temperature", "unit": "fahrenheit", "name": "Tank"}
    air = {"topic": "air", "path": "sensors.0.rh", "kind": "humidity", "unit": "percent"}
    device = devices.update(added.id, options=listed(tank, air))
    items = device.options["values"]
    # Each item got an ID of its own, and is a measurement with that ID
    assert all(item["id"] for item in items)
    assert [(one.id, one.kind, one.source_unit, one.storage_unit, one.name) for one in device.measurements] == [
        (items[0]["id"], "temperature", "fahrenheit", "celsius", "Tank"),
        (items[1]["id"], "humidity", "percent", "percent", ""),
    ]
    numbers = [one.channel for one in device.measurements]
    assert sorted(numbers) == [0, 1]
    # Put the other way round, one renamed: the same measurements, in the new order, with their channels
    device = devices.update(added.id, options=listed(items[1], items[0] | {"name": "Water"}))
    assert [one.id for one in device.measurements] == [items[1]["id"], items[0]["id"]]
    assert [one.channel for one in device.measurements] == [numbers[1], numbers[0]]
    assert device.measurements[1].name == "Water"
    # One removed, one added: the added one has a channel of its own
    light = {"topic": "light", "kind": "light", "unit": "lux"}
    device = devices.update(added.id, options=listed(items[0], light))
    assert [one.id for one in device.measurements][0] == items[0]["id"]
    assert items[1]["id"] not in {one.id for one in device.measurements}
    assert len({one.channel for one in device.measurements}) == 2
    assert len(device.channels) == 2


def test_an_item_with_a_unit_its_kind_isnt_measured_in_is_refused(devices):
    added = devices.add("input", "mqtt_subscribe")
    with pytest.raises(InvalidOptions) as refused:
        devices.update(added.id, options=listed({"topic": "t", "kind": "temperature", "unit": "percent"}))
    assert (
        "values.0.unit" in refused.value.errors
        and "Temperature is measured in" in refused.value.errors["values.0.unit"]
    )
    with pytest.raises(InvalidOptions) as refused:
        devices.update(added.id, options=listed({"topic": "t", "kind": "warmth", "unit": "celsius"}))
    assert refused.value.errors == {"values.0.kind": "Choose a kind of measurement"}
    # Nothing was changed
    assert devices.get(added.id).measurements == ()


def test_a_list_item_keeps_the_id_it_was_given(devices):
    added = devices.add("input", "mqtt_subscribe")
    device = devices.update(added.id, options=listed({"topic": "t", "kind": "temperature", "unit": "celsius"}))
    first = device.options["values"][0]["id"]
    device = devices.update(added.id, options=device.options)
    assert device.options["values"][0]["id"] == first and device.measurements[0].id == first
    # An ID that isn't one is refused
    with pytest.raises(InvalidOptions):
        devices.update(added.id, options=listed({"id": "mine", "topic": "t", "kind": "temperature", "unit": "celsius"}))
