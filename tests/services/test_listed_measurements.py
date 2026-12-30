"""Measurements the user lists: an Input whose measurements are the items of one of its options."""

import pytest

from mycodo.db import Device, Measurement
from mycodo.registry import InvalidOptions, Registry
from mycodo.services import DeviceService, InUse

from ..conftest import REGULATOR


@pytest.fixture
def devices(database, tmp_path):
    return DeviceService(database, Registry.with_builtin(), sys=tmp_path / "sys")


def listed(*values):
    return {"host": "localhost", "values": list(values)}


def test_each_item_is_a_measurement_that_keeps_its_id(devices):
    added = devices.add("input", "mqtt_subscribe")
    # Nothing listed yet, nothing measured
    assert added.measurements == ()
    tank = {"topic": "tank/temp", "kind": "temperature", "unit": "fahrenheit", "name": "Tank"}
    air = {"topic": "air", "path": "sensors[0].rh", "kind": "humidity", "unit": "percent"}
    device = devices.update(added.id, options=listed(tank, air))
    items = device.options["values"]
    # Each item got an ID of its own, and is a measurement with that ID
    assert all(item["id"] for item in items)
    assert [(one.id, one.kind, one.source_unit, one.storage_unit, one.name) for one in device.measurements] == [
        (items[0]["id"], "temperature", "fahrenheit", "celsius", "Tank"),
        (items[1]["id"], "humidity", "percent", "percent", ""),
    ]
    numbers = [one.channel for one in device.measurements]
    # The ones below 100 are for what a module declares itself
    assert sorted(numbers) == [100, 101]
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


def test_an_item_id_is_taken_only_when_its_the_devices_own(devices):
    first = devices.add("input", "mqtt_subscribe")
    other = devices.add("input", "mqtt_subscribe")
    temp = {"topic": "a", "kind": "temperature", "unit": "celsius"}
    saved = devices.update(first.id, options=listed(temp)).options["values"][0]["id"]
    # Given twice: the second is a new item, with a measurement of its own
    device = devices.update(first.id, options=listed(temp | {"id": saved}, temp | {"id": saved, "topic": "b"}))
    ids = [item["id"] for item in device.options["values"]]
    assert ids[0] == saved and ids[1] != saved and len(device.measurements) == 2
    # Another device's: not taken, so not its measurement either
    device = devices.update(other.id, options=listed(temp | {"id": saved}))
    assert device.options["values"][0]["id"] != saved and device.measurements[0].id != saved
    assert {one.id for one in devices.get(first.id).measurements} == set(ids)


def test_an_item_that_measures_something_else_now_is_a_new_series(devices):
    added = devices.add("input", "mqtt_subscribe")
    device = devices.update(added.id, options=listed({"topic": "a", "kind": "temperature", "unit": "celsius"}))
    before = device.options["values"][0]["id"]
    # Its old values are temperatures: a humidity isn't read from them
    changed = device.options["values"][0] | {"kind": "humidity", "unit": "percent"}
    device = devices.update(added.id, options=listed(changed))
    (measurement,) = device.measurements
    assert measurement.id != before and measurement.kind == "humidity"
    # A unit of the same kind is the same series, converted where it's stored
    same = device.options["values"][0] | {"kind": "humidity", "unit": "percent", "name": "Air"}
    assert devices.update(added.id, options=listed(same)).measurements[0].id == measurement.id


def test_a_topic_that_cant_be_subscribed_to_is_said_when_its_saved(devices):
    added = devices.add("input", "mqtt_subscribe")
    with pytest.raises(InvalidOptions) as refused:
        devices.update(added.id, options=listed({"topic": "a/#/b", "kind": "temperature", "unit": "celsius"}))
    assert "isn't a topic to subscribe to" in refused.value.errors["options"]


def test_an_item_that_something_uses_isnt_taken_out_unseen(database, write_module, tmp_path):
    registry = Registry.with_builtin()
    registry.add_file(write_module(REGULATOR, "regulator.py"))
    devices = DeviceService(database, registry, sys=tmp_path / "sys")
    tank = {"topic": "tank", "kind": "temperature", "unit": "celsius", "name": "Tank"}
    air = {"topic": "air", "kind": "humidity", "unit": "percent"}
    broker = devices.add("input", "mqtt_subscribe", options=listed(tank, air))
    items = broker.options["values"]
    regulator = devices.add(
        "function", "test_regulator", name="Heating", options={"measurement": {"measurement": items[0]["id"]}}
    )
    # Taken off the list, or made another kind, which is another measurement
    for changed in (listed(items[1]), listed(items[0] | {"kind": "light", "unit": "lux"}, items[1])):
        with pytest.raises(InUse, match="Tank is used by Heating") as refused:
            devices.update(broker.id, options=changed)
        assert [(use.owner_id, use.option) for use in refused.value.uses] == [(regulator.id, "measurement")]
        assert devices.get(broker.id).options["values"] == items
    # Its name, topic and unit can change, and what nothing uses can go
    kept = devices.update(broker.id, options=listed(items[0] | {"name": "Water", "unit": "fahrenheit"}))
    assert [one.id for one in kept.measurements] == [items[0]["id"]]
    devices.delete(regulator.id)
    assert devices.update(broker.id, options=listed()).measurements == ()


LISTS = """
from mycodo.module import Input

MODULE = {
    "kind": "input", "id": "lists", "name": "Lists", "listens": True,
    "measurements": MEASUREMENTS, "measurements_from": "values",
    "options": [{"id": "values", "type": "group_list", "label": "Values", "options": [
        {"id": "kind", "type": "kind", "label": "Measures"}, {"id": "unit", "type": "unit", "label": "In"},
        {"id": "name", "type": "text", "label": "Name"}]}],
}

class Lists(Input):
    async def listen(self):
        pass
"""


def test_a_module_that_gains_measurements_of_its_own_leaves_the_listed_ones(database, write_module, tmp_path):
    def with_own(*own):
        registry = Registry.with_builtin()
        registry.add_file(write_module(LISTS.replace("MEASUREMENTS", str(list(own))), "lists.py"))
        return DeviceService(database, registry, sys=tmp_path / "sys")

    signal = {"channel": 0, "kind": "signal_strength", "unit": "decibel_milliwatt"}
    noise = {"channel": 1, "kind": "signal_to_noise", "unit": "decibel"}
    before = with_own(signal)
    values = [{"kind": "temperature", "unit": "celsius", "name": "Tank"}, {"kind": "humidity", "unit": "percent"}]
    device = before.add("input", "lists", options={"values": values})
    tank, air = (item["id"] for item in device.options["values"])
    with database.write() as session:
        # As it was saved before the listed ones had numbers of their own
        session.get(Measurement, tank).channel.number = 1
    after = with_own(signal, noise)
    assert after.add_what_is_new() == {device.id: ["signal_to_noise"]}
    now = after.get(device.id)
    assert [one.kind for one in now.measurements] == ["signal_strength", "signal_to_noise", "temperature", "humidity"]
    assert [one.id for one in now.measurements][2:] == [tank, air]
    assert [one.channel for one in now.measurements][:2] == [0, 1]
    assert sorted(one.channel for one in now.measurements)[2:] == [101, 102]
    # Saved again, all is as it was
    assert after.update(device.id, options=now.options).measurements == now.measurements
    assert after.add_what_is_new() == {}


def test_measurements_the_module_declares_itself_stay_beside_the_listed_ones(devices):
    added = devices.add("input", "ttn_storage")
    signal = [(one.id, one.channel, one.kind) for one in added.measurements]
    assert [one[1:] for one in signal] == [(0, "signal_strength"), (1, "signal_to_noise")]
    listed = [
        {"path": "TempC_SHT", "kind": "temperature", "unit": "celsius", "name": "Air"},
        {"path": "Hum_SHT", "kind": "humidity", "unit": "percent"},
    ]
    saved = devices.update(added.id, options={"values": listed})
    assert [(one.channel, one.kind) for one in saved.measurements] == [
        (0, "signal_strength"),
        (1, "signal_to_noise"),
        (100, "temperature"),
        (101, "humidity"),
    ]
    # One of the listed ones goes, and only that
    without = devices.update(added.id, options={"values": saved.options["values"][1:]})
    assert [(one.channel, one.kind) for one in without.measurements][2:] == [(101, "humidity")]
    assert [(one.id, one.channel, one.kind) for one in without.measurements][:2] == signal


def test_one_from_before_the_module_declared_its_own_goes_with_the_list(database, devices):
    added = devices.add("input", "ttn_storage")
    saved = devices.update(added.id, options={"values": [{"path": "t", "kind": "temperature", "unit": "celsius"}]})
    with database.write() as session:
        # As it would be with a version of the module that listed all: the number is one of the module's own now
        numbered = {channel.number: channel for channel in session.get(Device, added.id).channels}
        numbered[0].number = 7
        session.flush()
        numbered[100].number = 0
    left = devices.update(added.id, options={"values": []})
    listed_id = saved.options["values"][0]["id"]
    assert listed_id not in {one.id for one in left.measurements}
