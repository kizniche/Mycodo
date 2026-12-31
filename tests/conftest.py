import pytest

from mycodo.db import Database, upgrade
from mycodo.services import statistics


@pytest.fixture(autouse=True)
def no_statistics_from_tests(monkeypatch):
    """Nothing a test does can reach the server that counts the installations."""
    monkeypatch.setattr(statistics, "ADDRESS", "http://127.0.0.1:9/")


@pytest.fixture
def new_database(tmp_path):
    """An empty settings database file, before any migration."""
    database = Database(tmp_path / "mycodo.db")
    yield database
    database.close()


@pytest.fixture
def database(new_database):
    """A settings database with its tables and built-in roles."""
    upgrade(new_database)
    return new_database


SENSOR = '''
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "test_sensor",
    "name": "Test sensor",
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "fahrenheit"},
        {"channel": 1, "kind": "humidity", "unit": "percent", "name": "Air humidity"},
        {"channel": 2, "kind": "dewpoint", "unit": "celsius", "enabled": False},
    ],
    "options": [
        {"id": "i2c", "type": "i2c", "addresses": ["0x76", "0x77"], "default": {"address": "0x76"}, "required": True},
        {"id": "api_key", "type": "secret", "label": "API key"},
        {"id": "offset", "type": "number", "label": "Offset", "default": 0, "min": -10, "max": 10},
        {"id": "city", "type": "text", "label": "City", "required": True},
    ],
}


class Sensor(Input):
    def measure(self):
        return {0: 70.0 + self.options.offset, 1: 50.0}
'''

RELAYS = '''
from mycodo.module import Output

MODULE = {
    "kind": "output",
    "id": "test_relays",
    "name": "Test relays",
    "channels": [
        {"channel": 0, "type": "on_off", "name": "Relay"},
        {"channel": 1, "type": "pwm"},
    ],
    "channel_options": [
        {"id": "startup", "type": "select", "label": "State at startup", "choices": ["off", "on"], "default": "off"},
    ],
    "measurements": [{"channel": 0, "kind": "duration_time", "unit": "second"}],
}


class Relays(Output):
    def set(self, channel, state=None, amount=None, duration=None):
        self.state[str(channel)] = state if state is not None else amount
'''

REGULATOR = '''
from mycodo.module import Function, ModuleError

MODULE = {
    "kind": "function",
    "id": "test_regulator",
    "name": "Test regulator",
    "actions": True,
    "period": 20,
    "measurements": [{"channel": 0, "kind": "setpoint", "unit": "none"}],
    "options": [
        {"id": "measurement", "type": "measurement", "label": "Measurement", "required": True,
         "kinds": ["temperature", "humidity"], "device_kinds": ["input"]},
        {"id": "setpoint", "type": "measurement_value", "label": "Setpoint", "of": "measurement", "default": 20},
        {"id": "raise_output", "type": "channel", "label": "Output to raise", "types": ["on_off"]},
        {"id": "method", "type": "method", "label": "Method"},
        {"id": "also_watch", "type": "measurements", "label": "Also watch", "max_items": 3},
        {"id": "target", "type": "device", "label": "Target", "kinds": ["output"], "modules": ["test_relays"]},
        {"id": "code", "type": "code", "label": "Code", "default": "x"},
        {"id": "conditions", "type": "group_list", "label": "Conditions", "options": [
            {"id": "measurement", "type": "measurement", "label": "Measurement", "required": True},
            {"id": "above", "type": "number", "label": "Above", "default": 0},
        ]},
    ],
    "options_version": 2,
}


class Regulator(Function):
    def run(self):
        value = self.latest(self.options.measurement)
        if value is not None and value < self.options.setpoint:
            self.outputs.set(self.options.raise_output, "on", duration=10)
            self.run_actions(value=value)

    @classmethod
    def validate(cls, options):
        if options.setpoint is not None and options.setpoint > 1000:
            raise ModuleError("A setpoint above 1000 can't be reached")

    @classmethod
    def upgrade_options(cls, version, options):
        if version < 2:
            options["setpoint"] = options.pop("target_value", 20)
        return options
'''

NOTIFY = '''
from mycodo.module import Action

MODULE = {
    "kind": "action",
    "id": "test_switch",
    "name": "Test switch",
    "applies_to": ["function"],
    "options": [{"id": "channel", "type": "channel", "label": "Channel"}],
}


class Switch(Action):
    def run(self, values):
        self.outputs.set(self.options.channel, "on")
        return "Switched on"
'''


@pytest.fixture
def write_module(tmp_path):
    """Writes a module file and returns its path."""

    def write(text, name="module.py", folder="custom"):
        path = tmp_path / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    return write


@pytest.fixture
def registry(write_module):
    """A registry with an Input, an Output, a Function and an Action made for the tests."""
    from mycodo.registry import Registry

    registry = Registry()
    for name, text in (("sensor", SENSOR), ("relays", RELAYS), ("regulator", REGULATOR), ("switch", NOTIFY)):
        registry.add_file(write_module(text, f"{name}.py"))
    assert registry.problems == {}
    return registry
