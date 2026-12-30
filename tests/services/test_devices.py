"""The device service: adding, changing and deleting devices, and what uses what."""

from datetime import UTC

import pytest
from sqlalchemy import select

from mycodo.db import Dashboard, Device, DeviceState, Method, MethodType, Reference, Widget
from mycodo.registry import InvalidOptions, Registry
from mycodo.services import DeviceService, Incomplete, InUse, NotAllowed, NotFound, ServiceError
from mycodo.services.devices import RECORDED_KEY, action_lists, commands_of


@pytest.fixture
def devices(database, registry, tmp_path):
    # Not the buses of the machine the tests run on
    return DeviceService(database, registry, sys=tmp_path / "sys")


@pytest.fixture
def chamber(devices):
    """A sensor, relays, and a regulator that reads the sensor's temperature and raises with the relay."""
    sensor = devices.add("input", "test_sensor", name="Chamber climate")
    relays = devices.add("output", "test_relays", name="Humidifier")
    regulator = devices.add(
        "function",
        "test_regulator",
        name="Regulator",
        options={
            "measurement": {"measurement": sensor.measurements[0].id},
            "raise_output": {"channel": relays.channels[0].id},
            "also_watch": [{"measurement": sensor.measurements[1].id}, {"measurement": sensor.measurements[2].id}],
            "target": {"device": relays.id},
            "conditions": [{"measurement": {"measurement": sensor.measurements[1].id}, "above": 80}],
        },
    )
    return sensor, relays, regulator


def references(database):
    with database.read() as session:
        return sorted((row.from_device.name, row.option) for row in session.scalars(select(Reference)))


def test_a_new_device_has_what_its_module_declares(devices):
    sensor = devices.add("input", "test_sensor")
    assert (sensor.kind, sensor.module, sensor.module_loaded) == ("input", "test_sensor", True)
    assert (sensor.name, sensor.enabled, sensor.parent_id, sensor.position) == ("Test sensor", False, None, 0)
    assert (sensor.period, sensor.log_level) == (15, "info")
    assert sensor.options == {
        # On a system with no I2C bus 1, as the tests' own: there's nothing to say about what the bus is
        "i2c": {"bus": 1, "address": "0x76", "path": None},
        "api_key": None,
        "offset": 0.0,
        "city": None,
        "pre_output": None,
        "pre_output_duration": None,
        "pre_output_during_measure": False,
    }
    assert [(channel.number, channel.name) for channel in sensor.channels] == [(0, ""), (1, ""), (2, "")]
    assert [(m.channel, m.kind, m.source_unit, m.storage_unit, m.name, m.enabled) for m in sensor.measurements] == [
        (0, "temperature", "fahrenheit", "celsius", "", True),
        (1, "humidity", "percent", "percent", "Air humidity", True),
        (2, "dewpoint", "celsius", "celsius", "", False),
    ]
    assert sensor.created_at.tzinfo is UTC
    assert devices.get(sensor.id) == sensor


def test_an_output_gets_its_channels_with_their_options(devices):
    relays = devices.add("output", "test_relays", name="Humidifier")
    assert [(c.number, c.name, c.options) for c in relays.channels] == [
        (0, "Relay", {"startup": "off"}),
        (1, "", {"startup": "off"}),
    ]
    # What each channel is set to is recorded, beside what the module declares: 1 and 0 for a
    # channel that's on or off, the duty cycle for a PWM one
    assert [(m.channel, m.kind, m.storage_unit) for m in relays.measurements] == [
        (0, "duration_time", "second"),
        (0, "boolean", "bool"),
        (1, "duty_cycle", "percent"),
    ]
    assert [(c.type, c.settings["default"], c.settings["max_on"]) for c in relays.channels] == [
        ("on_off", "off", 0.0),
        ("pwm", "off", 0.0),
    ]
    assert relays.period is None
    # An Input's channels have neither
    sensor = devices.add("input", "test_sensor")
    assert {(c.type, c.settings) for c in sensor.channels} == {("", None)}


def test_devices_are_listed_in_the_order_they_were_added(devices):
    first = devices.add("input", "test_sensor", name="First")
    second = devices.add("input", "test_sensor", name="Second")
    relays = devices.add("output", "test_relays")
    assert (first.position, second.position, relays.position) == (0, 1, 0)
    assert [device.name for device in devices.all("input")] == ["First", "Second"]
    assert len(devices.all()) == 3
    devices.update(first.id, position=5)
    assert [device.name for device in devices.all("input")] == ["Second", "First"]


def test_unknown_things_arent_found(devices):
    with pytest.raises(NotFound, match="no input module with the id nothing"):
        devices.add("input", "nothing")
    for call in (devices.get, devices.used_by, devices.delete, lambda device_id: devices.update(device_id, name="x")):
        with pytest.raises(NotFound, match="no such device"):
            call("00000000-0000-4000-8000-000000000000")


def test_options_are_checked_against_the_module(devices):
    with pytest.raises(InvalidOptions) as error:
        devices.add("input", "test_sensor", options={"offset": 50, "colour": "red"})
    assert set(error.value.errors) == {"offset", "colour"}
    assert devices.all() == []
    sensor = devices.add("input", "test_sensor", options={"offset": 2, "city": "Austin"})
    assert sensor.options["offset"] == 2
    with pytest.raises(InvalidOptions, match="offset"):
        devices.update(sensor.id, options={"offset": -11})
    assert devices.get(sensor.id).options["offset"] == 2


def test_the_modules_own_check_runs(devices, chamber):
    sensor, _, regulator = chamber
    with pytest.raises(InvalidOptions, match="A setpoint above 1000 can't be reached"):
        devices.update(regulator.id, options=regulator.options | {"setpoint": 5000})


def test_a_required_option_its_module_has_since_with_a_default_doesnt_hold_up_activating(database):
    """As one that was set up before an update: what's saved doesn't have the option, and the device runs."""
    devices = DeviceService(database, Registry.with_builtin())
    sunset = {"at": "sunset", "latitude": 51.48, "longitude": -0.25}
    lights = devices.add("function", "at_time")
    with database.write() as session:
        session.get(Device, lights.id).options = {"times": [sunset], "days": ["monday"]}
    assert devices.update(lights.id, enabled=True).options["times"][0]["zenith"] == "normal"
    # One without a default is still asked for
    devices.update(lights.id, enabled=False)
    with database.write() as session:
        session.get(Device, lights.id).options = {"times": [{"at": "sunset"}], "days": ["monday"]}
    with pytest.raises(Incomplete) as error:
        devices.update(lights.id, enabled=True)
    assert error.value.missing == ["times.0.latitude", "times.0.longitude"]


def test_a_device_is_activated_once_its_required_options_are_set(devices):
    sensor = devices.add("input", "test_sensor")
    with pytest.raises(Incomplete) as error:
        devices.update(sensor.id, enabled=True)
    assert error.value.missing == ["city"]
    assert devices.get(sensor.id).enabled is False
    sensor = devices.update(sensor.id, enabled=True, options=sensor.options | {"city": "Austin"})
    assert sensor.enabled is True
    # And it can't lose one while it's active
    with pytest.raises(Incomplete):
        devices.update(sensor.id, options=sensor.options | {"city": ""})
    assert devices.get(sensor.id).options["city"] == "Austin"
    assert devices.update(sensor.id, enabled=False, options=sensor.options | {"city": ""}).enabled is False


def test_passwords_arent_given_out_and_are_kept_when_not_sent_back(devices):
    sensor = devices.add("input", "test_sensor", options={"api_key": "s3cret", "city": "Austin"})
    assert sensor.options["api_key"] is None
    assert devices.get(sensor.id).options["api_key"] is None
    assert devices.all("input")[0].options["api_key"] is None
    assert devices.get(sensor.id, secrets=True).options["api_key"] == "s3cret"
    # The page sends back what it got, with a changed city
    devices.update(sensor.id, options=sensor.options | {"city": "Dallas"})
    saved = devices.get(sensor.id, secrets=True).options
    assert (saved["api_key"], saved["city"]) == ("s3cret", "Dallas")
    devices.update(sensor.id, options=sensor.options | {"api_key": "new"})
    assert devices.get(sensor.id, secrets=True).options["api_key"] == "new"
    devices.update(sensor.id, options=sensor.options | {"api_key": ""})
    assert devices.get(sensor.id, secrets=True).options["api_key"] == ""


def test_code_is_changed_only_with_the_permission(devices, chamber):
    _, _, regulator = chamber
    assert regulator.options["code"] == "x"
    with pytest.raises(NotAllowed, match="permission to edit code"):
        devices.update(regulator.id, options=regulator.options | {"code": "import os"})
    with pytest.raises(NotAllowed):
        devices.add("function", "test_regulator", options={"code": "import os"})
    # Other options can be changed without it, and the code with it
    devices.update(regulator.id, options=regulator.options | {"setpoint": 25})
    changed = devices.update(regulator.id, options=regulator.options | {"code": "y = 1"}, edit_code=True)
    assert changed.options["code"] == "y = 1"
    assert devices.update(regulator.id, options=changed.options | {"setpoint": 26}).options["code"] == "y = 1"


def test_other_settings_are_checked_too(devices):
    sensor = devices.add("input", "test_sensor")
    changed = devices.update(sensor.id, name="  Tent  ", period=30, start_offset=5, log_level="debug")
    assert (changed.name, changed.period, changed.start_offset, changed.log_level) == ("Tent", 30, 5, "debug")
    assert changed.updated_at >= sensor.updated_at
    for bad in ({"name": " "}, {"period": 0}, {"start_offset": -1}, {"log_level": "verbose"}):
        with pytest.raises(ServiceError):
            devices.update(sensor.id, **bad)
    assert devices.update(sensor.id, period=None).period is None


def test_what_options_use_is_indexed(database, devices, chamber):
    assert references(database) == [
        ("Regulator", "also_watch.0"),
        ("Regulator", "also_watch.1"),
        ("Regulator", "conditions.0.measurement"),
        ("Regulator", "measurement"),
        ("Regulator", "raise_output"),
        ("Regulator", "target"),
    ]
    sensor, _, regulator = chamber
    devices.update(regulator.id, options={"measurement": {"measurement": sensor.measurements[1].id}})
    assert references(database) == [("Regulator", "measurement")]


def test_an_option_takes_only_what_it_asks_for(devices, chamber):
    sensor, relays, regulator = chamber
    temperature, dewpoint = sensor.measurements[0].id, sensor.measurements[2].id
    setpoint = regulator.measurements[0].id
    other_regulator = devices.add("function", "test_regulator", name="Other")
    cases = {
        "measurement": [
            ({"measurement": dewpoint}, "takes a measurement of temperature or humidity"),
            ({"measurement": setpoint}, "takes a measurement of temperature or humidity"),
            ({"measurement": "00000000-0000-4000-8000-000000000000"}, "doesn't exist any more"),
        ],
        "raise_output": [
            ({"channel": relays.channels[1].id}, "takes a channel of type on_off"),
            ({"channel": sensor.channels[0].id}, "output channel doesn't exist"),
        ],
        "target": [
            ({"device": sensor.id}, "takes a device of kind output"),
            ({"device": "00000000-0000-4000-8000-000000000000"}, "doesn't exist any more"),
        ],
        "method": [({"method": "00000000-0000-4000-8000-000000000000"}, "method doesn't exist")],
    }
    for option, attempts in cases.items():
        for value, message in attempts:
            with pytest.raises(InvalidOptions) as error:
                devices.update(other_regulator.id, options={"measurement": {"measurement": temperature}, option: value})
            assert message in error.value.errors[option], (option, value)
    with pytest.raises(InvalidOptions) as error:
        devices.update(other_regulator.id, options={"also_watch": [{"measurement": temperature}] * 4})
    assert "also_watch" in error.value.errors


def test_an_action_is_added_under_a_function_that_runs_actions(devices, chamber):
    sensor, relays, regulator = chamber
    switch = devices.add(
        "action", "test_switch", parent_id=regulator.id, options={"channel": {"channel": relays.channels[0].id}}
    )
    second = devices.add("action", "test_switch", parent_id=regulator.id)
    assert (switch.parent_id, switch.position, second.position) == (regulator.id, 0, 1)
    assert [action.id for action in devices.all(parent_id=regulator.id)] == [switch.id, second.id]
    with pytest.raises(NotAllowed, match="An Action is added to a Function or an Input"):
        devices.add("action", "test_switch")
    with pytest.raises(NotAllowed):
        devices.add("input", "test_sensor", parent_id=regulator.id)
    # This Action applies to Functions only
    with pytest.raises(NotAllowed, match="can't be added to Chamber climate"):
        devices.add("action", "test_switch", parent_id=sensor.id)
    with pytest.raises(NotAllowed):
        devices.add("action", "test_switch", parent_id=relays.id)


def test_used_by_lists_every_use_with_its_owner(database, devices, chamber):
    sensor, relays, regulator = chamber
    switch = devices.add(
        "action", "test_switch", parent_id=regulator.id, options={"channel": {"channel": relays.channels[1].id}}
    )
    assert [(use.owner_name, use.option, use.target) for use in devices.used_by(sensor.id)] == [
        ("Regulator", "measurement", "measurement"),
        ("Regulator", "also_watch.0", "measurement"),
        ("Regulator", "also_watch.1", "measurement"),
        ("Regulator", "conditions.0.measurement", "measurement"),
    ]
    assert [(use.owner_name, use.option, use.target) for use in devices.used_by(relays.id)] == [
        ("Regulator", "raise_output", "channel"),
        ("Regulator", "target", "device"),
        ("Test switch", "channel", "channel"),
    ]
    # What a device and its own Actions use of each other doesn't count
    devices.update(switch.id, options={"channel": None})
    assert devices.used_by(regulator.id) == []


def test_a_device_in_use_isnt_deleted_and_says_what_uses_it(devices, chamber):
    sensor, relays, regulator = chamber
    with pytest.raises(InUse, match="Chamber climate is used by Regulator") as error:
        devices.delete(sensor.id)
    assert len(error.value.uses) == 4
    assert devices.get(sensor.id).name == "Chamber climate"
    # The one that uses it can go, with its Actions, and then so can the sensor
    channel = {"channel": relays.channels[0].id}
    devices.add("action", "test_switch", parent_id=regulator.id, options={"channel": channel})
    devices.delete(regulator.id)
    devices.delete(sensor.id)
    devices.delete(relays.id)
    assert devices.all() == []


def test_deleting_with_its_uses_cleared_empties_those_options(database, devices, chamber):
    sensor, relays, regulator = chamber
    devices.update(regulator.id, enabled=True)
    devices.delete(relays.id, clear_uses=True)
    regulator = devices.get(regulator.id)
    assert (regulator.options["raise_output"], regulator.options["target"]) == (None, None)
    # It lost nothing it requires, so it stays active
    assert regulator.enabled is True
    devices.delete(sensor.id, clear_uses=True)
    regulator = devices.get(regulator.id)
    assert regulator.options["measurement"] is None
    assert regulator.options["also_watch"] == []
    (condition,) = regulator.options["conditions"]
    # The item keeps its own ID, given when it was saved
    assert condition.pop("id") and condition == {"measurement": None, "above": 80.0}
    # Its required measurement is gone: it's deactivated, not left running on nothing
    assert regulator.enabled is False
    assert references(database) == []
    assert [device.name for device in devices.all()] == ["Regulator"]


def test_one_of_several_measurements_is_taken_out_and_the_rest_keep_their_order(database, devices, chamber):
    sensor, _, regulator = chamber
    other = devices.add("input", "test_sensor", name="Other sensor")
    watched = [sensor.measurements[1].id, other.measurements[0].id, sensor.measurements[2].id]
    devices.update(
        regulator.id,
        options={
            "measurement": {"measurement": other.measurements[0].id},
            "also_watch": [{"measurement": measurement_id} for measurement_id in watched],
        },
    )
    devices.delete(sensor.id, clear_uses=True)
    regulator = devices.get(regulator.id)
    assert regulator.options["also_watch"] == [{"measurement": other.measurements[0].id}]
    assert references(database) == [("Regulator", "also_watch.0"), ("Regulator", "measurement")]
    with database.read() as session:
        row = session.scalars(select(Reference).where(Reference.option == "also_watch.0")).one()
        assert row.to_measurement_id == other.measurements[0].id


def test_widgets_and_methods_count_as_uses_and_are_cleared_too(database, devices, chamber):
    sensor, _, regulator = chamber
    devices.delete(regulator.id)
    measurement_id = sensor.measurements[0].id
    with database.write() as session:
        series = {"series": [{"measurement": measurement_id}]}
        graph = Widget(module="graph", name="Climate", width=12, height=8, options=series)
        session.add(Dashboard(name="Chamber", widgets=[graph]))
        session.flush()
        graph.references.append(Reference(option="series.0", to_measurement_id=measurement_id))
    with pytest.raises(InUse, match="used by Climate") as error:
        devices.delete(sensor.id)
    uses = [(use.owner_kind, use.owner_name, use.option) for use in error.value.uses]
    assert uses == [("widget", "Climate (dashboard Chamber)", "series.0")]
    devices.delete(sensor.id, clear_uses=True)
    with database.read() as session:
        assert session.scalars(select(Widget)).one().options == {"series": []}
        assert session.scalars(select(Reference)).all() == []


def test_a_method_can_be_chosen(database, devices, chamber):
    _, _, regulator = chamber
    with database.write() as session:
        method = Method(type=MethodType.SCHEDULE, name="Day and night")
        session.add(method)
        session.flush()
        method_id = method.id
    devices.update(regulator.id, options=regulator.options | {"method": {"method": method_id}})
    assert ("Regulator", "method") in references(database)


def test_a_device_whose_module_is_gone_is_still_listed_and_can_be_deleted(database, registry, chamber):
    from mycodo.registry import Registry

    sensor, relays, regulator = chamber
    devices = DeviceService(database, Registry())
    listed = {device.name: device for device in devices.all()}
    assert listed["Chamber climate"].module_loaded is False
    # Without the module nobody knows which options are passwords, so none are given out
    assert listed["Chamber climate"].options == {}
    assert listed["Chamber climate"].measurements[0].storage_unit == "celsius"
    with pytest.raises(ServiceError, match="isn't installed"):
        devices.update(sensor.id, options={})
    with pytest.raises(ServiceError, match="isn't installed"):
        devices.update(sensor.id, enabled=True)
    assert devices.update(sensor.id, name="Renamed").name == "Renamed"
    devices.delete(regulator.id)
    devices.delete(sensor.id)


def test_options_saved_by_an_older_module_are_converted_at_start(database, devices, chamber):
    sensor, _, regulator = chamber
    with database.write() as session:
        old = session.get(Device, regulator.id)
        options = dict(old.options)
        del options["setpoint"]
        old.options = options | {"target_value": 31}
        old.module_options_version = 1
        broken = Device(
            kind="function", module="test_regulator", name="Broken", module_options_version=1, enabled=True,
            options={"target_value": "warm", "measurement": {"measurement": sensor.measurements[0].id}},
        )  # fmt: skip
        session.add(broken)
        session.flush()
        broken_id = broken.id
    results = devices.upgrade_options()
    assert results[regulator.id] is None
    converted = devices.get(regulator.id)
    assert (converted.options["setpoint"], converted.options_version) == (31, 2)
    assert "target_value" not in converted.options
    # One that can't be converted is left as it was, deactivated, with the reason
    assert "setpoint" in results[broken_id]
    assert devices.get(broken_id).enabled is False
    with database.read() as session:
        assert session.get(Device, broken_id).options["target_value"] == "warm"
    # Nothing to do the second time, apart from the one that still can't be converted
    assert set(devices.upgrade_options()) == {broken_id}


def test_a_modules_conversion_doesnt_lose_its_pre_output(database, tmp_path, write_module):
    text = """
from mycodo.module import Input

MODULE = {"kind": "input", "id": "converted", "name": "Converted", "period": 5, "options_version": 2,
    "options": [{"id": "gain", "type": "number", "label": "Gain"}],
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}]}

class Converted(Input):
    @classmethod
    def upgrade_options(cls, version, options):
        assert set(options) == {"factor"}
        return {"gain": options["factor"] * 2}
    def measure(self): return {}
"""
    registry = Registry.with_builtin()
    registry.add_file(write_module(text, "converted.py"), "builtin")
    assert registry.problems == {}
    devices = DeviceService(database, registry, sys=tmp_path / "sys")
    pump = devices.add("output", "gpio_on_off").channels[0].id
    chosen = {"pre_output": {"channel": pump}, "pre_output_duration": 5.0, "pre_output_during_measure": True}
    device = devices.add("input", "converted", options=chosen)
    with database.write() as session:
        old = session.get(Device, device.id)
        old.options = {one: value for one, value in old.options.items() if one != "gain"} | {"factor": 3}
        old.module_options_version = 1
    assert devices.upgrade_options() == {device.id: None}
    converted = devices.get(device.id)
    assert converted.options == chosen | {"gain": 6} and converted.options_version == 2


LISTENER = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "test_listener",
    "name": "Test listener",
    "listens": True,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    "options": [
        {"id": "interface", "type": "select", "label": "Interface", "choices": ["mqtt", "serial"], "default": "mqtt"},
        {"id": "host", "type": "text", "label": "Host", "required": True,
         "show_if": {"option": "interface", "equals": "mqtt"}},
        {"id": "port", "type": "text", "label": "Port", "required": True,
         "show_if": {"option": "interface", "equals": "serial"}},
        {"id": "password", "type": "secret", "label": "Password"},
        {"id": "low", "type": "number", "label": "Low"},
        {"id": "high", "type": "number", "label": "High"},
        {"id": "topics", "type": "group_list", "label": "Topics", "min_items": 1, "options": [
            {"id": "topic", "type": "text", "label": "Topic", "required": True},
        ]},
    ],
}


class Listener(Input):
    def listen(self):
        pass
"""

# The same, with a check that forgets options can be unset
CARELESS = (
    LISTENER.replace("test_listener", "test_careless")
    + """
    @classmethod
    def validate(cls, options):
        if options.low >= options.high:
            raise ValueError("low has to be below high")
"""
)


@pytest.fixture
def listener(devices, registry, write_module):
    registry.add_file(write_module(LISTENER, "listener.py"))
    registry.add_file(write_module(CARELESS, "careless.py"))
    assert registry.problems == {}
    return devices.add("input", "test_listener")


def test_a_listening_input_has_no_period(listener):
    assert listener.period is None


def test_a_required_option_that_isnt_shown_doesnt_hold_up_activating(devices, listener):
    with pytest.raises(Incomplete) as error:
        devices.update(listener.id, enabled=True)
    # Not port: it's for the serial interface, and this device uses MQTT
    assert error.value.missing == ["host", "topics"]
    options = listener.options | {"host": "broker.local", "topics": [{"topic": "tent/temperature"}]}
    assert devices.update(listener.id, enabled=True, options=options).enabled is True
    with pytest.raises(Incomplete) as error:
        devices.update(listener.id, options=options | {"interface": "serial"})
    assert error.value.missing == ["port"]


def test_a_list_can_be_empty_until_activating_and_its_items_are_checked_then(devices, listener):
    assert listener.options["topics"] == []
    options = listener.options | {"host": "broker.local", "topics": [{}]}
    devices.update(listener.id, options=options)
    with pytest.raises(Incomplete) as error:
        devices.update(listener.id, enabled=True)
    assert error.value.missing == ["topics.0.topic"]


def test_a_page_can_tell_a_saved_password_from_none(devices, listener):
    assert listener.saved_secrets == ()
    saved = devices.update(listener.id, options=listener.options | {"password": "hunter2"})
    assert (saved.options["password"], saved.saved_secrets) == (None, ("password",))
    assert devices.get(listener.id, secrets=True).saved_secrets == ("password",)
    cleared = devices.update(listener.id, options=listener.options | {"password": ""})
    assert cleared.saved_secrets == ()


@pytest.mark.parametrize("options", ["none", ["a"], {"topics": "tent/temperature"}, {"topics": ["tent/temperature"]}])
def test_options_of_the_wrong_shape_are_invalid_options_not_a_crash(devices, listener, options):
    with pytest.raises(InvalidOptions):
        devices.update(listener.id, options=options)


def test_a_mistake_in_a_modules_own_check_is_reported_as_the_modules(devices, listener):
    with pytest.raises(InvalidOptions, match="The module's check of the options failed: TypeError"):
        devices.add("input", "test_careless")
    assert [device.module for device in devices.all()] == ["test_listener"]
    with pytest.raises(InvalidOptions, match="ValueError: low has to be below high"):
        devices.add("input", "test_careless", options={"low": 5, "high": 1})
    assert devices.add("input", "test_careless", options={"low": 1, "high": 5}).options["high"] == 5


def test_an_option_the_module_no_longer_has_isnt_given_out(database, devices, listener):
    # The module's file was changed: its password used to be called old_password
    with database.write() as session:
        device = session.get(Device, listener.id)
        device.options = device.options | {"old_password": "hunter2", "password": "new"}
    for found in (devices.get(listener.id), devices.all()[0], devices.get(listener.id, secrets=True)):
        assert "old_password" not in found.options
        assert found.options_valid is True
    assert devices.get(listener.id).options["password"] is None
    # Saving the options again drops what the module doesn't have
    devices.update(listener.id, options=devices.get(listener.id).options)
    with database.read() as session:
        assert "old_password" not in session.get(Device, listener.id).options
        assert session.get(Device, listener.id).options["password"] == "new"


def test_saved_options_that_dont_fit_the_module_dont_break_the_list(database, devices, listener):
    other = devices.add("input", "test_sensor", name="Fine")
    # The module's file was changed: topics used to be one text
    with database.write() as session:
        device = session.get(Device, listener.id)
        device.options = device.options | {"topics": "tent/temperature", "password": "hunter2"}
    listed = {device.name: device for device in devices.all()}
    assert listed["Fine"].options_valid is True
    broken = listed["Test listener"]
    assert (broken.options, broken.options_valid, broken.saved_secrets) == ({}, False, ())
    assert devices.get(listener.id) == broken
    with pytest.raises(InvalidOptions, match="Save the device's options first"):
        devices.update(listener.id, enabled=True)
    assert devices.used_by(other.id) == []
    # Saving options that fit puts it right, and keeps the password
    fixed = devices.update(listener.id, options={"host": "broker.local", "topics": [{"topic": "tent/temperature"}]})
    assert (fixed.options_valid, fixed.saved_secrets) == (True, ("password",))
    assert devices.update(listener.id, enabled=True).enabled is True


def test_an_active_device_whose_module_is_gone_can_still_be_renamed(database, registry, chamber):
    from mycodo.registry import Registry

    sensor = chamber[0]
    DeviceService(database, registry).update(sensor.id, enabled=True, options=sensor.options | {"city": "Austin"})
    without_modules = DeviceService(database, Registry())
    renamed = without_modules.update(sensor.id, name="Old sensor", period=60)
    assert (renamed.name, renamed.period, renamed.enabled, renamed.options_valid) == ("Old sensor", 60, True, False)
    assert without_modules.update(sensor.id, enabled=False).enabled is False
    with pytest.raises(ServiceError, match="isn't installed"):
        without_modules.update(sensor.id, enabled=True)


def test_names_and_periods_that_arent_ones(devices):
    assert devices.add("input", "test_sensor", name="   ").name == "Test sensor"
    sensor = devices.add("input", "test_sensor", name="  Tent ")
    assert sensor.name == "Tent"
    for bad in ({"period": float("nan")}, {"period": float("inf")}, {"start_offset": float("nan")}):
        with pytest.raises(ServiceError):
            devices.update(sensor.id, **bad)


def test_options_saved_by_a_newer_module_are_reported(database, devices, chamber):
    regulator = chamber[2]
    with database.write() as session:
        session.get(Device, regulator.id).module_options_version = 7
    results = devices.upgrade_options()
    assert "saved by version 7 of the module, which is newer than the installed version 2" in results[regulator.id]
    assert devices.get(regulator.id).options_version == 7


def test_one_device_that_cant_be_converted_doesnt_undo_the_others(database, devices, chamber):
    sensor, _, regulator = chamber
    with database.write() as session:
        for name, target in (("First", 30), ("Broken", "warm"), ("Last", 40)):
            session.add(Device(
                kind="function", module="test_regulator", name=name, module_options_version=1,
                options={"target_value": target, "measurement": {"measurement": sensor.measurements[0].id}},
            ))  # fmt: skip
    results = devices.upgrade_options()
    by_name = {device.name: device for device in devices.all("function")}
    assert results[by_name["First"].id] is None and results[by_name["Last"].id] is None
    assert (by_name["First"].options["setpoint"], by_name["Last"].options["setpoint"]) == (30, 40)
    assert (by_name["First"].options_version, by_name["Broken"].options_version) == (2, 1)
    assert results[by_name["Broken"].id] is not None
    # The converted ones kept the measurement they use
    assert ("First", "measurement") in references(database) and ("Last", "measurement") in references(database)


def test_a_widget_without_a_name_is_still_named_in_what_uses_a_device(database, devices, chamber):
    sensor, _, regulator = chamber
    devices.delete(regulator.id)
    measurement_id = sensor.measurements[0].id
    with database.write() as session:
        gauge = Widget(module="gauge", width=4, height=4, options={"measurement": {"measurement": measurement_id}})
        session.add(Dashboard(name="Chamber", widgets=[gauge]))
        session.flush()
        gauge.references.append(Reference(option="measurement", to_measurement_id=measurement_id))
    with pytest.raises(InUse, match=r"Chamber climate is used by gauge \(dashboard Chamber\)"):
        devices.delete(sensor.id)


@pytest.mark.parametrize("enabled", [1, "yes", "true", None, 0])
def test_active_is_true_or_false_and_nothing_else(devices, listener, enabled):
    with pytest.raises(ServiceError, match="true or false"):
        devices.update(listener.id, enabled=enabled)
    assert devices.get(listener.id).enabled is False


def test_an_option_the_module_no_longer_has_doesnt_hold_up_activating(database, devices, listener):
    options = listener.options | {"host": "broker.local", "topics": [{"topic": "tent/temperature"}]}
    devices.update(listener.id, options=options)
    with database.write() as session:
        device = session.get(Device, listener.id)
        device.options = device.options | {"old_password": "hunter2"}
    # What's reported and what activating checks agree
    assert devices.get(listener.id).options_valid is True
    assert devices.update(listener.id, enabled=True).enabled is True


def test_a_measurement_is_named_turned_off_and_shown_in_another_unit(devices, chamber):
    sensor, _, _ = chamber
    temperature = sensor.measurements[0]
    assert devices.display_units("temperature", "celsius")[:3] == ["celsius", "fahrenheit", "kelvin"]
    changed = devices.update_measurement(temperature.id, name=" Air ", enabled=False, display_unit="fahrenheit")
    now = changed.measurements[0]
    assert (now.name, now.enabled, now.display_unit, now.storage_unit) == ("Air", False, "fahrenheit", "celsius")
    # The daemon notices a device by when it was changed
    assert changed.updated_at >= sensor.updated_at and changed.id == sensor.id
    # What isn't given stays, and no unit is the user's own preference again
    again = devices.update_measurement(temperature.id, display_unit=None).measurements[0]
    assert (again.name, again.enabled, again.display_unit) == ("Air", False, None)
    with pytest.raises(ServiceError, match="Values stored in celsius can't be shown in percent"):
        devices.update_measurement(temperature.id, display_unit="percent")
    with pytest.raises(ServiceError, match="can't be shown in no_such_unit"):
        devices.update_measurement(temperature.id, display_unit="no_such_unit")
    with pytest.raises(ServiceError, match="A measurement's name has at most 100 characters"):
        devices.update_measurement(temperature.id, name="x" * 101)
    with pytest.raises(ServiceError, match="enabled is true or false"):
        devices.update_measurement(temperature.id, enabled="yes")
    with pytest.raises(NotFound, match="There's no such measurement"):
        devices.update_measurement("no-such-id", name="Air")
    assert devices.get(sensor.id).measurements[0].name == "Air"


def test_several_measurements_are_changed_together_or_not_at_all(devices, chamber):
    sensor, relays, _ = chamber
    first, second = sensor.measurements[0], sensor.measurements[1]
    changes = {first.id: {"name": "Air", "display_unit": "fahrenheit"}, second.id: {"display_unit": "kelvin"}}
    with pytest.raises(ServiceError, match="can't be shown in kelvin"):
        devices.update_measurements(sensor.id, changes)
    assert devices.get(sensor.id).measurements[0].name == ""
    # A name and the unit it's shown in are nothing the daemon uses: the device doesn't count as changed
    changed = devices.update_measurements(sensor.id, {first.id: {"name": "Air", "display_unit": "fahrenheit"}})
    assert changed.measurements[0].name == "Air" and changed.updated_at == sensor.updated_at
    # Whether it's recorded is
    off = devices.update_measurements(sensor.id, {first.id: {"enabled": False}})
    assert not off.measurements[0].enabled and off.updated_at > sensor.updated_at
    # Another device's measurement isn't this one's to change, and only what a measurement has can be set
    with pytest.raises(NotFound):
        devices.update_measurements(relays.id, {first.id: {"name": "Mine"}})
    with pytest.raises(ServiceError, match="A measurement has no kind to set"):
        devices.update_measurements(sensor.id, {first.id: {"kind": "humidity"}})


def test_a_devices_name_and_period_have_limits(devices, chamber):
    sensor, _, _ = chamber
    with pytest.raises(ServiceError, match="A device's name has at most 100 characters"):
        devices.update(sensor.id, name="x" * 101)
    assert devices.update(sensor.id, name="x" * 100).name == "x" * 100
    for period in (0.01, 1e-9):
        with pytest.raises(ServiceError, match="The period is at least 0.1 seconds"):
            devices.update(sensor.id, period=period)
    assert devices.update(sensor.id, period=0.1).period == 0.1


def test_a_modules_own_period_is_held_to_the_shortest_there_is(devices, registry, write_module):
    from ..conftest import SENSOR

    quick = SENSOR.replace('"id": "test_sensor"', '"id": "quick_sensor", "period": 0.01')
    assert registry.add_file(write_module(quick, "quick.py")) is not None, registry.problems
    assert devices.add("input", "quick_sensor").period == 0.1


def test_the_device_of_a_measurement(devices, chamber):
    sensor, _, _ = chamber
    for measurement in sensor.measurements:
        assert devices.device_of_measurement(measurement.id).id == sensor.id
    with pytest.raises(NotFound, match="There's no such measurement"):
        devices.device_of_measurement("no-such-measurement")


def test_a_channels_name_its_modules_options_and_mycodos_own_settings(devices):
    relays = devices.add("output", "test_relays")
    relay, dimmer = relays.channels
    other = devices.add("output", "test_relays").channels[0]
    before = relays.updated_at
    changed = devices.update_channel(
        relay.id,
        name="  Heater ",
        settings={
            "default": "on",
            "shutdown": "keep",
            "min_on": 30,
            "min_off": 60,
            "max_on": 3600,
            "after_max_on": 600,
        },
    )
    heater = changed.channels[0]
    assert heater.name == "Heater" and heater.options == {"startup": "off"}
    assert heater.settings == {
        "default": "on",
        "shutdown": "keep",
        "min_on": 30.0,
        "min_off": 60.0,
        "max_on": 3600.0,
        "after_max_on": 600.0,
        "order": [],
        "force": False,
        "record_inverted": False,
        "interlocks": [],
    }
    # The daemon takes these up without starting the device again, which would switch it
    assert changed.updated_at == before
    # Only what's given changes
    kept = devices.update_channel(relay.id, settings={"interlocks": [{"channel": other.id, "wait": 5}]})
    assert kept.channels[0].settings["min_on"] == 30.0
    assert kept.channels[0].settings["interlocks"] == [{"channel": other.id, "wait": 5.0}]
    # The module's own options for the channel are checked like a device's, and change the device
    changed = devices.update_channel(relay.id, options={"startup": "on"})
    assert changed.channels[0].options == {"startup": "on"} and changed.updated_at > before
    assert changed.channels[0].settings["default"] == "on"
    with pytest.raises(InvalidOptions):
        devices.update_channel(relay.id, options={"startup": "sideways"})
    # A PWM channel can start and stop at a duty cycle
    assert (
        devices.update_channel(dimmer.id, settings={"default": 40, "shutdown": 0}).channels[1].settings["default"]
        == 40.0
    )
    assert devices.device_of_channel(dimmer.id).id == relays.id


@pytest.mark.parametrize(
    "settings, problem",
    [
        # Not as it was before: how long the system was off isn't known
        ({"default": "last"}, "default is one of off, on"),
        ({"shutdown": "last"}, "shutdown is one of off, on, keep"),
        ({"default": 40}, "default is one of off, on"),
        ({"min_on": -1}, "The shortest time on is from 0 to 604800 seconds"),
        ({"min_off": "soon"}, "The shortest time off is a number of seconds"),
        ({"max_on": float("inf")}, "The longest time on is a number of seconds"),
        ({"max_on": 60}, "Say what happens after the longest time on"),
        ({"after_max_on": 0}, "The rest after the longest time on is more than 0 seconds"),
        ({"after_max_on": "whatever"}, "The rest after the longest time on is a number of seconds"),
        ({"min_on": 60, "max_on": 30}, "The longest time on can't be shorter than the shortest time on"),
        ({"interlocks": "all"}, "interlocks is a list of channels, each with its wait"),
        ({"interlocks": ["a-channel"]}, 'Each of interlocks is {"channel": a channel'),
        ({"interlocks": [{"channel": "none"}]}, "can only be kept from being on together with channels of Outputs"),
        ({"colour": "red"}, "A channel has no setting called colour"),
    ],
)
def test_what_a_channels_settings_cant_be(devices, settings, problem):
    relay = devices.add("output", "test_relays").channels[0]
    with pytest.raises(ServiceError, match=problem):
        devices.update_channel(relay.id, settings=settings)
    assert devices.device_of_channel(relay.id).channels[0].settings["min_on"] == 0.0


def test_what_else_a_channel_cant_be(devices):
    relays = devices.add("output", "test_relays")
    relay, dimmer = relays.channels
    sensor = devices.add("input", "test_sensor")
    with pytest.raises(ServiceError, match="can't be kept from being on together with itself"):
        devices.update_channel(relay.id, settings={"interlocks": [{"channel": relay.id}]})
    with pytest.raises(ServiceError, match="with channels of Outputs"):
        devices.update_channel(relay.id, settings={"interlocks": [{"channel": sensor.channels[0].id}]})
    with pytest.raises(ServiceError, match="The wait after the other went off is from 0 to 604800 seconds"):
        devices.update_channel(relay.id, settings={"interlocks": [{"channel": dimmer.id, "wait": -1}]})
    with pytest.raises(ServiceError, match="default is one of off, on, keep, or a duty cycle from 0 to 100"):
        devices.update_channel(dimmer.id, settings={"default": 140})
    with pytest.raises(NotAllowed, match="Only an Output's channel has these settings"):
        devices.update_channel(sensor.channels[0].id, settings={"min_on": 5})
    with pytest.raises(ServiceError, match="A channel's name has at most 100 characters"):
        devices.update_channel(relay.id, name="x" * 101)
    for call in (devices.update_channel, devices.device_of_channel):
        with pytest.raises(NotFound, match="There's no such channel"):
            call("no-such-channel")


def test_two_channels_never_on_together_are_one_setting_of_both(devices):
    heater = devices.add("output", "test_relays", name="Heater")
    cooler = devices.add("output", "test_relays", name="Cooler")
    fan = devices.add("output", "test_relays", name="Fan")
    heat, cool, blow = heater.channels[0].id, cooler.channels[0].id, fan.channels[1].id

    def shown(channel_id):
        channels = devices.device_of_channel(channel_id).channels
        found = next(one for one in channels if one.id == channel_id).settings["interlocks"]
        return {one["channel"]: one["wait"] for one in found}

    devices.update_channel(heat, settings={"interlocks": [{"channel": cool, "wait": 5}, {"channel": blow}]})
    assert shown(heat) == {cool: 5.0, blow: 0.0} and shown(cool) == {heat: 5.0} and shown(blow) == {heat: 0.0}
    # Changed on the other side, it's the same one
    devices.update_channel(cool, settings={"interlocks": [{"channel": heat, "wait": 8}]})
    assert shown(heat) == {cool: 8.0, blow: 0.0}
    # Another setting leaves it as it is
    devices.update_channel(cool, settings={"min_on": 3})
    assert shown(cool) == {heat: 8.0}
    pairs = devices.interlocks()
    assert {frozenset(pair.labels) for pair in pairs} == {
        frozenset({"Heater: Relay", "Cooler: Relay"}),
        frozenset({"Heater: Relay", "Fan: channel 1"}),
    }
    assert {pair.wait for pair in pairs} == {8.0, 0.0}
    # Taken away on one side, it's gone on both
    devices.update_channel(blow, settings={"interlocks": []})
    assert shown(heat) == {cool: 8.0} and shown(blow) == {}


def test_an_output_kept_from_being_on_with_another_isnt_deleted_unseen(devices):
    heater = devices.add("output", "test_relays", name="Heater")
    cooler = devices.add("output", "test_relays", name="Cooler")
    heat, cool = heater.channels[0].id, cooler.channels[0].id
    # Two of its own don't count: they go together
    own = [{"channel": heater.channels[1].id}]
    devices.update_channel(heat, settings={"interlocks": own})
    assert devices.used_by(heater.id) == []
    devices.update_channel(heat, settings={"interlocks": [*own, {"channel": cool}]})
    (use,) = devices.used_by(cooler.id)
    assert (use.owner_name, use.option) == ("Heater: Relay", "never on together with")
    with pytest.raises(InUse, match="Cooler is used by Heater: Relay"):
        devices.delete(cooler.id)
    devices.delete(cooler.id, clear_uses=True)
    # Nothing of it stays behind, and the Heater's settings can be saved
    assert devices.get(heater.id).channels[0].settings["interlocks"] == [{"channel": own[0]["channel"], "wait": 0.0}]
    assert devices.update_channel(heat, settings={"min_on": 5}).channels[0].settings["min_on"] == 5.0


def test_a_period_is_ten_years_at_most(devices):
    sensor = devices.add("input", "test_sensor")
    with pytest.raises(ServiceError, match="10 years at most"):
        devices.update(sensor.id, period=1e300)
    assert devices.update(sensor.id, period=86400 * 365).period == 86400 * 365
    # The same for when in its period it runs, and its place in the list has a largest too
    with pytest.raises(ServiceError, match="start offset is 10 years at most"):
        devices.update(sensor.id, start_offset=1e300)
    for position in (10**30, -(10**30), 1.5, True):
        with pytest.raises(ServiceError, match="position is a whole number"):
            devices.update(sensor.id, position=position)
    changed = devices.update(sensor.id, start_offset=30, position=3)
    assert (changed.start_offset, changed.position) == (30, 3)


LISTS = """
from mycodo.module import Function

MODULE = {
    "kind": "function",
    "id": "two_lists",
    "name": "Two lists",
    "period": None,
    "actions": [{"id": "high", "label": "Too high"}, {"id": "low", "label": "Too low"}],
    "options": [{"id": "fan", "type": "channel", "label": "Fan", "controls": True}],
}


class TwoLists(Function):
    def run(self):
        pass
"""
TELL = """
from mycodo.module import Action

MODULE = {
    "kind": "action",
    "id": "tell",
    "name": "Tell",
    "applies_to": ["function", "input"],
    "options": [{"id": "valve", "type": "channel", "label": "Valve"}],
}


class Tell(Action):
    def run(self, values):
        pass
"""


@pytest.fixture
def lists(devices, registry, write_module):
    """A Function with two lists of Actions, and an Action for Functions and Inputs."""
    registry.add_file(write_module(LISTS, "two_lists.py"), "builtin")
    registry.add_file(write_module(TELL, "tell.py"), "builtin")
    assert registry.problems == {}
    return devices.add("function", "two_lists", name="Climate")


def test_an_action_is_in_one_of_its_functions_lists(devices, chamber, lists):
    sensor, relays, regulator = chamber
    assert action_lists("function", devices._registry.find("function", "two_lists")) == ("high", "low")
    assert action_lists("function", devices._registry.find("function", "test_regulator")) == ("",)
    assert action_lists("input", None) == ("",) and action_lists("output", None) == ()
    assert action_lists("function", None) == ()
    cool = devices.add("action", "tell", parent_id=lists.id, action_list="high")
    heat = devices.add("action", "tell", parent_id=lists.id, action_list="low")
    assert (cool.action_list, heat.action_list, cool.no_wait) == ("high", "low", False)
    # Each list has its own order
    assert (
        cool.position,
        heat.position,
        devices.add("action", "tell", parent_id=lists.id, action_list="low").position,
    ) == (
        0,
        1,
        2,
    )
    with pytest.raises(NotAllowed, match="Climate has several lists of Actions: say which one it's in"):
        devices.add("action", "tell", parent_id=lists.id)
    with pytest.raises(NotAllowed, match="Climate has no list of Actions called middle"):
        devices.add("action", "tell", parent_id=lists.id, action_list="middle")
    with pytest.raises(NotAllowed, match="Regulator has no list of Actions called high"):
        devices.add("action", "tell", parent_id=regulator.id, action_list="high")
    with pytest.raises(NotAllowed, match="Only an Action is in a list of Actions"):
        devices.add("input", "test_sensor", action_list="high")
    # An Input has one list
    tells = devices.add("action", "tell", parent_id=sensor.id)
    assert tells.action_list == ""
    with pytest.raises(NotAllowed):
        devices.add("action", "tell", parent_id=sensor.id, action_list="high")

    moved = devices.update(cool.id, action_list="low", no_wait=True)
    assert (moved.action_list, moved.no_wait) == ("low", True) and devices.get(cool.id).no_wait
    assert devices.update(cool.id, name="Cool").no_wait
    with pytest.raises(NotAllowed, match="no list of Actions called other"):
        devices.update(cool.id, action_list="other")
    with pytest.raises(NotAllowed, match="Only an Action is in a list of Actions"):
        devices.update(lists.id, action_list="low")
    with pytest.raises(NotAllowed, match="Only an Action can be gone on from without waiting"):
        devices.update(lists.id, no_wait=True)
    with pytest.raises(ServiceError, match="true or false"):
        devices.update(cool.id, no_wait="yes")


def test_a_list_has_its_most_actions(devices, lists, monkeypatch):
    monkeypatch.setattr("mycodo.services.devices.ACTIONS_MOST", 2)
    first = devices.add("action", "tell", parent_id=lists.id, action_list="high")
    devices.add("action", "tell", parent_id=lists.id, action_list="high")
    low = devices.add("action", "tell", parent_id=lists.id, action_list="low")
    with pytest.raises(NotAllowed, match="A list has 2 Actions at most"):
        devices.add("action", "tell", parent_id=lists.id, action_list="high")
    with pytest.raises(NotAllowed, match="A list has 2 Actions at most"):
        devices.update(low.id, action_list="high")
    # One that's in it already can be saved
    assert devices.update(first.id, action_list="high", name="First").name == "First"


def test_what_happens_when_actions_are_asked_for_again_is_a_setting_of_their_device(devices, chamber, lists):
    sensor, relays, regulator = chamber
    assert (lists.actions_again, sensor.actions_again) == ("skip", "skip")
    assert devices.update(lists.id, actions_again="start_over").actions_again == "start_over"
    assert devices.update(sensor.id, actions_again="start_over").actions_again == "start_over"
    assert devices.update(lists.id, name="Climate").actions_again == "start_over"
    with pytest.raises(ServiceError, match="skip or start_over"):
        devices.update(lists.id, actions_again="twice")
    with pytest.raises(NotAllowed, match="Humidifier has no Actions"):
        devices.update(relays.id, actions_again="start_over")
    tells = devices.add("action", "tell", parent_id=sensor.id)
    with pytest.raises(NotAllowed, match="has no Actions"):
        devices.update(tells.id, actions_again="start_over")


def test_an_action_isnt_saved_to_switch_what_its_function_controls(devices, chamber, lists):
    sensor, relays, regulator = chamber
    fan, valve = relays.channels[0], relays.channels[1]
    devices.update(lists.id, options={"fan": {"channel": fan.id}})
    with pytest.raises(InvalidOptions) as error:
        devices.add("action", "tell", parent_id=lists.id, action_list="high", options={"valve": {"channel": fan.id}})
    assert error.value.errors == {"valve": "Climate controls this channel itself: its own Actions can't switch it"}
    cool = devices.add(
        "action", "tell", parent_id=lists.id, action_list="high", options={"valve": {"channel": valve.id}}
    )
    with pytest.raises(InvalidOptions):
        devices.update(cool.id, options={"valve": {"channel": fan.id}})
    assert devices.get(cool.id).options == {"valve": {"channel": valve.id}}
    # Another device's Action can ask for it
    devices.add("action", "tell", parent_id=sensor.id, options={"valve": {"channel": fan.id}})


def test_a_function_that_says_itself_when_its_run_again_has_no_period(devices, lists):
    assert lists.period is None
    assert devices.update(lists.id, enabled=True).period is None


def test_an_action_is_put_after_another_of_its_list(database, devices, lists):
    first, second, third = (devices.add("action", "tell", parent_id=lists.id, action_list="high") for _ in range(3))
    low = devices.add("action", "tell", parent_id=lists.id, action_list="low")

    def order(which):
        return [one.id for one in devices.all(parent_id=lists.id) if one.action_list == which]

    changed = {one.id: one.updated_at for one in devices.all(parent_id=lists.id)}
    moved = devices.move_action(third.id, None)
    assert order("high") == [third.id, first.id, second.id]
    # Where it was is in the answer: put there again, it's as before
    assert (moved.before.after, moved.before.action_list) == (second.id, "high")
    assert (moved.now.after, moved.now.action_list, moved.now.group_id) == (None, "high", None)
    devices.move_action(third.id, moved.before.after)
    assert order("high") == [first.id, second.id, third.id]
    # After itself it stays where it is. Without saying after which, or after one that isn't there, it's the last.
    devices.move_action(second.id, second.id)
    assert order("high") == [first.id, second.id, third.id]
    devices.move_action(first.id)
    assert order("high") == [second.id, third.id, first.id]
    devices.move_action(second.id, "gone")
    assert order("high") == [third.id, first.id, second.id]
    # One of another list isn't one to come after: the last of its own
    devices.move_action(third.id, low.id)
    assert order("high") == [first.id, second.id, third.id] and order("low") == [low.id]

    # Into the other list, at a place there. The list it leaves keeps its order.
    into = devices.move_action(second.id, None, "low")
    assert order("low") == [second.id, low.id] and order("high") == [first.id, third.id]
    assert (into.before.action_list, into.now.action_list, into.device.action_list) == ("high", "low", "low")
    assert devices.move_action(first.id, low.id, "low").now.after == low.id
    assert order("low") == [second.id, low.id, first.id] and order("high") == [third.id]
    # The order is nothing the daemon starts an Action again for: none counts as changed
    assert {one.id: one.updated_at for one in devices.all(parent_id=lists.id)} == changed

    with pytest.raises(NotAllowed, match="no list of Actions called middle"):
        devices.move_action(first.id, None, "middle")
    with pytest.raises(NotAllowed, match="Only an Action is ordered under the device it belongs to"):
        devices.move_action(lists.id, None)
    with pytest.raises(NotFound):
        devices.move_action("gone", None)
    assert order("low") == [second.id, low.id, first.id]


def test_a_list_thats_full_takes_no_action_from_another(devices, lists, monkeypatch):
    monkeypatch.setattr("mycodo.services.devices.ACTIONS_MOST", 1)
    high = devices.add("action", "tell", parent_id=lists.id, action_list="high")
    low = devices.add("action", "tell", parent_id=lists.id, action_list="low")
    with pytest.raises(NotAllowed, match="A list has 1 Actions at most"):
        devices.move_action(high.id, None, "low")
    # Within its own list it's moved all the same
    assert devices.move_action(low.id, None).now.after is None


def test_what_a_device_uses_is_listed_with_who_shares_it(devices, chamber, lists):
    sensor, relays, regulator = chamber
    first, second = relays.channels[0], relays.channels[1]
    # The regulator has the first channel itself. Climate uses it in an Action, and the second one itself.
    devices.update(lists.id, options={"fan": {"channel": second.id}})
    tell = devices.add(
        "action", "tell", parent_id=lists.id, action_list="high", name="Open", options={"valve": {"channel": first.id}}
    )
    lines = devices.uses_lines(lists.id)
    assert [(line.device_name, line.target, line.what_for, line.action_name) for line in lines] == [
        ("Humidifier", second.name or f"Channel {second.number}", "Fan", ""),
        ("Humidifier", first.name or f"Channel {first.number}", "Valve", "Open"),
    ]
    assert (lines[0].device_id, lines[0].device_kind, lines[0].action_id) == (relays.id, "output", None)
    assert lines[1].action_id == tell.id
    # The channel its Action switches is one the regulator has too. Its own isn't shared with anyone.
    assert lines[1].shared_with == ((regulator.id, "Regulator"),) and lines[0].shared_with == ()

    # The other way round: who else has each channel, a Function once whether it's itself or its Action
    assert devices.others_using([first.id, second.id]) == {
        first.id: [(regulator.id, "Regulator"), (lists.id, "Climate")],
        second.id: [(lists.id, "Climate")],
    }
    assert devices.others_using([first.id, second.id], but=lists.id) == {first.id: [(regulator.id, "Regulator")]}
    assert devices.others_using([]) == {}
    # An Input's Action switches once, and shares nothing: it isn't a Function's request
    devices.add("action", "tell", parent_id=sensor.id, options={"valve": {"channel": second.id}})
    assert devices.others_using([second.id], but=lists.id) == {}

    # The regulator's own: a measurement and its device by name, a device as a whole, and each item of a list
    theirs = devices.uses_lines(regulator.id)
    assert ("Chamber climate", "input") in {(line.device_name, line.device_kind) for line in theirs}
    assert {line.what_for for line in theirs} >= {"Measurement", "Output to raise", "Target", "Also watch"}
    assert next(line for line in theirs if line.what_for == "Target").target == ""
    assert next(line for line in theirs if line.what_for == "Output to raise").shared_with == ((lists.id, "Climate"),)
    assert devices.uses_lines(sensor.id)[0].action_name == "Tell"
    assert devices.uses_lines(relays.id) == []


COMMANDER = """
from mycodo.module import Action

MODULE = {
    "kind": "action",
    "id": "order",
    "name": "Order",
    "applies_to": ["function", "input"],
    "options": [
        {"id": "device", "type": "device", "label": "Device"},
        {"id": "command", "type": "text", "label": "Command", "command_of": "device"},
    ],
}


class Order(Action):
    def run(self, values):
        pass
"""
PUMP = """
from mycodo.module import Output

MODULE = {
    "kind": "output",
    "id": "pump",
    "name": "Pump",
    "channels": [{"channel": 0, "type": "on_off"}],
    "commands": [{"id": "prime", "label": "Prime"}, {"id": "flush", "label": "Flush it"}],
}


class Pump(Output):
    def set(self, channel, state=None, amount=None, duration=None):
        pass

    def prime(self):
        pass

    def flush(self):
        pass
"""


def test_a_command_thats_named_is_one_the_chosen_device_has(devices, chamber, registry, write_module, database):
    sensor, relays, regulator = chamber
    registry.add_file(write_module(COMMANDER, "order.py"), "builtin")
    registry.add_file(write_module(PUMP, "pump.py"), "builtin")
    assert registry.problems == {}
    pump = devices.add("output", "pump", name="Dosing pump")
    # What its module declares. An Input has Measure now, and a module's own of that name is its own.
    assert commands_of("output", registry.find("output", "pump")) == [("prime", "Prime"), ("flush", "Flush it")]
    assert commands_of("input", registry.find("input", "test_sensor")) == [("measure", "Measure now")]
    assert commands_of("output", None) == [] and commands_of("input", None) == [("measure", "Measure now")]
    # One that listens can't be asked to
    registry.add_file(write_module(LISTENER, "listener.py"))
    assert commands_of("input", registry.find("input", "test_listener")) == []

    order = devices.add("action", "order", parent_id=regulator.id)
    saved = devices.update(order.id, options={"device": {"device": pump.id}, "command": "flush"})
    assert saved.options["command"] == "flush"
    with pytest.raises(InvalidOptions) as wrong:
        devices.update(order.id, options={"device": {"device": pump.id}, "command": "measure"})
    assert wrong.value.errors == {"command": "Dosing pump has no such command. It has: prime, flush"}
    with pytest.raises(InvalidOptions) as none:
        devices.update(order.id, options={"device": {"device": relays.id}, "command": "prime"})
    assert none.value.errors == {"command": "Humidifier has no commands"}
    with pytest.raises(InvalidOptions):
        devices.add("action", "order", parent_id=regulator.id, options=saved.options | {"command": "drain"})
    devices.update(order.id, options={"device": {"device": sensor.id}, "command": "measure"})
    # A device whose module isn't there (not installed, or users' files not read yet): what it has isn't known
    with database.write() as session:
        session.get(Device, pump.id).module = "pump_not_read_yet"
    devices.update(order.id, options={"device": {"device": pump.id}, "command": "anything"})
    with database.write() as session:
        session.get(Device, pump.id).module = "pump"
    # Nothing to check before both are chosen
    devices.update(order.id, options={"device": None, "command": "anything"})
    devices.update(order.id, options={"device": {"device": pump.id}, "command": None})
    assert devices.get(order.id).options == {"device": {"device": pump.id}, "command": None}


def test_command_of_names_a_device_option(registry, write_module):
    wrong = COMMANDER.replace('"command_of": "device"', '"command_of": "command"').replace('"order"', '"order_two"')
    registry.add_file(write_module(wrong, "order_two.py"), "builtin")
    assert "'command_of' names the device option whose command it is" in str(registry.problems)
    other = COMMANDER.replace('"type": "text", "label": "Command"', '"type": "integer", "label": "Command"')
    registry.add_file(write_module(other.replace('"order"', '"order_three"'), "order_three.py"), "builtin")
    assert "integer option has no command_of" in str(registry.problems)


GROWS = """
from mycodo.module import Input

MODULE = {"kind": "input", "id": "grows", "name": "Grows", "measurements": MEASUREMENTS}


class Grows(Input):
    def measure(self):
        return {0: 1.0}
"""
RELAYS = """
from mycodo.module import Output

MODULE = {
    "kind": "output", "id": "grows", "name": "Grows",
    "channels": [{"channel": n, "type": "on_off", "name": f"Relay {n}"} for n in range(HOW_MANY)],
    "channel_options": [{"id": "low", "type": "boolean", "label": "On is low", "default": True}],
}


class Grows(Output):
    def set(self, channel, state=None, amount=None, duration=None):
        pass
"""


def test_a_device_gains_the_measurements_a_newer_version_of_its_module_has(
    database, write_module, tmp_path, monkeypatch, caplog
):
    def version(*measurements):
        registry = Registry()
        registry.add_file(write_module(GROWS.replace("MEASUREMENTS", str(list(measurements))), "grows.py"))
        return DeviceService(database, registry, sys=tmp_path / "sys")

    load = {"channel": 0, "kind": "cpu_load_1m", "unit": "cpu_load", "name": "Load"}
    use = {"channel": 1, "kind": "cpu_use", "unit": "percent", "name": "Use"}
    first = version(load)
    device, other = first.add("input", "grows"), first.add("input", "grows")
    (had,) = first.get(device.id).measurements
    first.update_measurement(had.id, name="Mine", enabled=False)
    newer = version(load, use | {"enabled": False})
    # Only those that are asked for, as when one module's file was read
    assert newer.add_what_is_new([other.id]) == {other.id: ["Use"]}
    assert len(newer.get(device.id).measurements) == 1
    # What goes wrong with one holds up nothing: the daemon starts with all the others
    third = first.add("input", "grows")
    declared = newer._declared_channels

    def fails_for_one(session, one, module):
        if one.id == third.id:
            raise OSError("no")
        return declared(session, one, module)

    with monkeypatch.context() as patched:
        patched.setattr(newer, "_declared_channels", fails_for_one)
        assert newer.add_what_is_new() == {device.id: ["Use"]}
    assert "couldn't be given what's new in Grows" in caplog.text
    assert newer.add_what_is_new() == {third.id: ["Use"]}
    kept, gained = newer.get(device.id).measurements
    # What was there is the same series, as the user set it
    assert (kept.id, kept.name, kept.enabled) == (had.id, "Mine", False)
    assert (gained.channel, gained.name, gained.kind, gained.enabled) == (1, "Use", "cpu_use", False)
    assert newer.add_what_is_new() == {}
    # One that the module hasn't any more stays, with its history
    assert version(use).add_what_is_new() == {}
    assert len(version(use).get(device.id).measurements) == 2


def test_an_output_gains_the_channels_a_newer_version_of_its_module_has(database, write_module, tmp_path):
    def version(how_many):
        registry = Registry()
        registry.add_file(write_module(RELAYS.replace("HOW_MANY", str(how_many)), "grows.py"))
        return DeviceService(database, registry, sys=tmp_path / "sys")

    device = version(2).add("output", "grows")
    version(2).update_channel(device.channels[0].id, name="Pump", options={"low": False})
    newer = version(3)
    assert newer.add_what_is_new() == {device.id: ["Relay 2"]}
    now = newer.get(device.id)
    assert [(one.number, one.name, one.options) for one in now.channels] == [
        (0, "Pump", {"low": False}),
        (1, "Relay 1", {"low": True}),
        (2, "Relay 2", {"low": True}),
    ]
    # What it's set to is recorded too
    assert [(one.channel, one.kind) for one in now.measurements] == [
        (one, now.measurements[0].kind) for one in (0, 1, 2)
    ]


def test_an_output_gains_a_measurement_on_a_channel_it_has(database, write_module, tmp_path):
    def version(more=""):
        registry = Registry()
        text = RELAYS.replace("HOW_MANY", "2").replace('"id": "grows",', f'"id": "grows", {more}')
        registry.add_file(write_module(text, "grows.py"))
        return DeviceService(database, registry, sys=tmp_path / "sys")

    device = version().add("output", "grows")
    states = [one.id for one in device.measurements]
    newer = version('"measurements": [{"channel": 1, "kind": "power", "unit": "watt", "name": "Power"}],')
    assert newer.add_what_is_new() == {device.id: ["Power"]}
    now = newer.get(device.id).measurements
    # The module's own first, as for one that's added now
    assert [(one.channel, one.kind) for one in now] == [(1, "power"), (0, "boolean"), (1, "boolean")]
    assert [one.id for one in now][1:] == states
    assert [(one.channel, one.kind) for one in newer.add("output", "grows").measurements] == [
        (one.channel, one.kind) for one in now
    ]
    assert newer.add_what_is_new() == {}


def test_an_outputs_channel_thats_of_another_type_now_has_its_state_recorded(database, write_module, tmp_path):
    def version(type):
        registry = Registry()
        text = RELAYS.replace("HOW_MANY", "1").replace('"on_off"', f'"{type}"')
        registry.add_file(write_module(text, "grows.py"))
        return DeviceService(database, registry, sys=tmp_path / "sys")

    device = version("on_off").add("output", "grows")
    newer = version("pwm")
    assert newer.add_what_is_new() == {device.id: ["duty_cycle"]}
    assert [one.kind for one in newer.get(device.id).measurements] == ["boolean", "duty_cycle"]
    assert newer.add_what_is_new() == {}


def test_what_a_device_gains_is_listed_where_its_module_has_it(database, write_module, tmp_path, caplog):
    def version(*measurements):
        registry = Registry()
        registry.add_file(write_module(GROWS.replace("MEASUREMENTS", str(list(measurements))), "grows.py"))
        return DeviceService(database, registry, sys=tmp_path / "sys")

    air, water, soil = (
        {"channel": number, "kind": "temperature", "unit": "fahrenheit", "name": name}
        for number, name in enumerate(("Air", "Water", "Soil"))
    )
    device = version(air, water).add("input", "grows")
    newer = version(soil, air, water)
    assert newer.add_what_is_new() == {device.id: ["Soil"]}
    assert [one.name for one in newer.get(device.id).measurements] == ["Soil", "Air", "Water"]
    assert "new channel number" not in caplog.text
    # Another unit on a channel that's there would mix with what's recorded: it stays, and that's said
    other = version(soil, air | {"unit": "celsius"}, water)
    assert other.add_what_is_new() == {}
    assert [one.source_unit for one in other.get(device.id).measurements] == ["fahrenheit"] * 3
    assert "Air of Grows was temperature in fahrenheit, and Grows has it as temperature in celsius now" in caplog.text


FOLLOWS = """
from mycodo.module import Function

MODULE = {
    "kind": "function", "id": "follows", "name": "Follows", "measurements": MEASUREMENTS,
    "options": [{"id": "of", "type": "measurement", "label": "Of", "required": True}],
}


class Follows(Function):
    def run(self):
        pass
"""


def test_a_gained_measurement_that_follows_whats_picked_is_of_its_kind(database, write_module, tmp_path):
    def version(*measurements):
        registry = Registry()
        air = {"channel": 0, "kind": "temperature", "unit": "fahrenheit"}
        registry.add_file(write_module(GROWS.replace("MEASUREMENTS", str([air])), "grows.py"))
        registry.add_file(write_module(FOLLOWS.replace("MEASUREMENTS", str(list(measurements))), "follows.py"))
        return DeviceService(database, registry, sys=tmp_path / "sys")

    share = {"channel": 0, "kind": "duty_cycle", "unit": "percent"}
    first = version(share)
    of = {"measurement": first.add("input", "grows").measurements[0].id}
    device = first.add("function", "follows", options={"of": of})
    with database.write() as session:
        # It was active, so it has recorded values
        session.add(DeviceState(device_id=device.id, key=RECORDED_KEY, value=True))
    newer = version(share, {"channel": 1, "kind": "setpoint", "unit": "none", "values_of": "of"})
    assert newer.add_what_is_new() == {device.id: ["setpoint"]}
    now = newer.get(device.id)
    assert [(one.kind, one.storage_unit) for one in now.measurements] == [
        ("duty_cycle", "percent"),
        ("temperature", "celsius"),
    ]
    # Its options can be saved, and nothing is added again
    assert newer.update(device.id, options=now.options).measurements == now.measurements
    assert newer.add_what_is_new() == {}
