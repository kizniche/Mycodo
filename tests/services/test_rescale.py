"""Rescaling a measurement: what it becomes, what's refused, and what stays."""

import pytest

from mycodo.registry import InvalidOptions, Registry
from mycodo.services import DeviceService, ServiceError
from mycodo.services import rescale as rescaling

SENSOR = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "probe",
    "name": "Probe",
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "electrical_potential", "unit": "volt", "range": [0, 5]},
        {"channel": 1, "kind": "boolean", "unit": "bool", "on_change": True},
    ],
}


class Probe(Input):
    def measure(self):
        return {0: 1.65, 1: 0}
"""
PH = {"kind": "ion_concentration", "unit": "ph"}
LINEAR = {"method": "linear", "from_min": 0, "from_max": 3.3, "to_min": 0, "to_max": 14, "invert": False} | PH
VOLT = {"kind": "electrical_potential", "unit": "volt"}


@pytest.fixture
def devices(database, tmp_path, write_module):
    registry = Registry.with_builtin()
    registry.add_file(write_module(SENSOR, "probe.py"), "builtin")
    assert registry.problems == {}
    return DeviceService(database, registry, sys=tmp_path / "sys")


def rescale(devices, device, number=0, **values):
    return devices.update_measurements(device.id, {device.measurements[number].id: {"rescale": values}})


def test_volts_become_a_ph_and_volts_again(devices):
    before = devices.add("input", "probe")
    one = before.measurements[0]
    assert (one.can_be_rescaled, one.reported_kind, one.reported_unit, one.range) == (True, *VOLT.values(), (0, 5))
    devices.update_measurements(before.id, {one.id: {"display_unit": "millivolt", "name": "Tank"}})
    device = rescale(devices, before, **LINEAR)
    one = device.measurements[0]
    assert (one.kind, one.source_unit, one.storage_unit, one.display_unit) == (*PH.values(), "ph", None)
    assert (one.id, one.name, one.reported_unit, one.range) == (before.measurements[0].id, "Tank", "volt", (0, 5))
    assert one.transform == {"type": "linear", "from": [0, 3.3], "to": [0, 14], "invert": False, "of": VOLT}
    assert rescaling.in_words(one.transform) == "0 to 3.3 becomes 0 to 14"
    # What's shown is what was saved, and saving it again changes nothing
    shown = rescaling.as_options(one.kind, one.source_unit, one.transform)
    assert shown == LINEAR | {"equation": None}
    assert rescale(devices, device, **shown).updated_at == device.updated_at > before.updated_at
    # An equation, within the kind it reports
    one = rescale(devices, device, method="equation", equation=" x * 2 ", **VOLT).measurements[0]
    assert one.transform == {"type": "equation", "expression": "x * 2", "of": VOLT} and one.source_unit == "volt"
    one = rescale(devices, device, method="none").measurements[0]
    assert (one.kind, one.source_unit, one.transform) == (*VOLT.values(), None)


@pytest.mark.parametrize(
    ("values", "wrong"),
    [
        ({}, "method"),
        ({"method": "log"}, "method"),
        (LINEAR | {"color": 1}, "color"),
        (LINEAR | {"from_max": 0}, "from_max"),
        (LINEAR | {"to_min": None}, "to_min"),
        (LINEAR | {"to_min": float("nan")}, "to_min"),
        (LINEAR | {"to_max": "14"}, "to_max"),
        (LINEAR | {"to_max": True}, "to_max"),
        (LINEAR | {"invert": 1}, "invert"),
        (LINEAR | {"kind": "sourness"}, "kind"),
        (LINEAR | {"unit": "volt"}, "unit"),
        ({"method": "equation", "equation": ""} | PH, "equation"),
        ({"method": "equation", "equation": "x +"} | PH, "equation"),
        ({"method": "equation", "equation": "y * 2"} | PH, "equation"),
    ],
)
def test_what_isnt_a_rescaling_is_refused(devices, values, wrong):
    device = devices.add("input", "probe")
    with pytest.raises(InvalidOptions) as refused:
        rescale(devices, device, **values)
    assert list(refused.value.errors) == [wrong]
    assert devices.get(device.id).measurements[0].transform is None


def test_what_cant_be_rescaled(devices):
    probe, relay, pid = (
        devices.add("input", "probe"),
        devices.add("output", "gpio_on_off"),
        devices.add("function", "pid"),
    )
    assert [one.can_be_rescaled for one in probe.measurements] == [True, False]
    assert not any(one.can_be_rescaled for one in relay.measurements)
    assert not next(one for one in pid.measurements if one.channel == 0).can_be_rescaled
    with pytest.raises(ServiceError, match="can't be rescaled"):
        rescale(devices, probe, 1, **LINEAR)


def test_one_thats_gone_by_isnt_changed_into_another_kind(devices):
    probe = devices.add("input", "probe")
    control = {"measurement": {"measurement": probe.measurements[0].id}, "setpoint": 2.5}
    pid = devices.add("function", "pid", name="Acid", options=control)
    with pytest.raises(ServiceError, match="It's used by Acid, and what's set there is for values in volt"):
        rescale(devices, probe, **LINEAR)
    # Corrected, it's still volts
    rescale(devices, probe, method="equation", equation="x + 0.1", **VOLT)
    devices.delete(pid.id)
    assert rescale(devices, probe, **LINEAR).measurements[0].kind == "ion_concentration"


def test_what_a_user_lists_stays_rescaled_when_the_list_is_saved(devices):
    device = devices.add("input", "mqtt_subscribe")
    listed = {"topic": "t", "name": "Tank"} | VOLT
    device = devices.update(device.id, options={"host": "h", "values": [listed]})
    rescale(devices, device, **LINEAR)
    item = devices.get(device.id).options["values"][0]
    millivolts = item | {"unit": "millivolt", "name": "Pool"}
    one = devices.update(device.id, options={"host": "h", "values": [millivolts]}).measurements[0]
    assert (one.name, one.kind, one.source_unit, one.reported_unit) == ("Pool", *PH.values(), "millivolt")
    # And one that a module declares, when Mycodo starts
    probe = rescale(devices, devices.add("input", "probe"), **LINEAR)
    assert devices.add_what_is_new([probe.id]) == {}
    assert devices.get(probe.id).measurements == probe.measurements
