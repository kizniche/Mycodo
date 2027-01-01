# ruff: noqa: E501 (the tables of cases read best one case per line)
"""Checking a module's declaration and loading module files."""

import copy

import pytest

from mycodo.module import Input
from mycodo.registry import ModuleLoadError, Registry, UnknownModule, check_declaration, load_file
from mycodo.units import Units

from ..conftest import NOTIFY, REGULATOR, RELAYS, SENSOR

units = Units()

INPUT = {
    "kind": "input",
    "id": "bme280",
    "name": "BME280",
    "manufacturer": "Bosch",
    "description": "Temperature, humidity and pressure sensor.",
    "links": {"datasheet": "https://example.com/bme280.pdf"},
    "interfaces": ["i2c"],
    "dependencies": [{"pip": "adafruit-circuitpython-bme280", "imports": "adafruit_bme280"}],
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "celsius"},
        {"channel": 1, "kind": "humidity", "unit": "percent"},
    ],
    "options": [{"id": "i2c", "type": "i2c", "addresses": ["0x76", "0x77"], "default": {"address": "0x76"}}],
    "commands": [{"id": "calibrate", "label": "Calibrate", "fields": [{"id": "ph", "type": "number", "label": "pH"}]}],
    "options_version": 1,
    "requires_api": [1],
    "period": 15,
}
OUTPUT = {"kind": "output", "id": "relay", "name": "Relay", "channels": [{"channel": 0, "type": "on_off"}]}
FUNCTION = {"kind": "function", "id": "pid", "name": "PID", "actions": True}
ACTION = {"kind": "action", "id": "pause", "name": "Pause", "applies_to": ["function", "input"]}


@pytest.mark.parametrize("declaration", [INPUT, OUTPUT, FUNCTION, ACTION])
def test_a_complete_declaration_has_no_problems(declaration):
    assert check_declaration(declaration, units) == []


@pytest.mark.parametrize(
    ("base", "change", "field", "message"),
    [
        (INPUT, {"kind": "sensor"}, "kind", "one of input, output, function, action"),
        (INPUT, {"id": "BME 280"}, "id", "lowercase"),
        (INPUT, {"name": " "}, "name", "Add a name"),
        (INPUT, {"measurments": []}, "measurments", "misspelled"),
        (INPUT, {"channels": []}, "channels", "kind input has no field"),
        (INPUT, {"description": 5}, "description", "text"),
        (INPUT, {"links": "https://example.com"}, "links", "dict"),
        (INPUT, {"links": {"datasheet": 5}}, "links", "dict of addresses"),
        (INPUT, {"links": {"datasheet": None}}, "links", "dict of addresses"),
        (INPUT, {"links": {"datasheet": [1, 2]}}, "links", "dict of addresses"),
        (INPUT, {"links": {5: "https://example.com"}}, "links", "dict of addresses"),
        # Half a character can't be shown: nowhere, so also not in what says so
        (INPUT, {"name": "BME\ud800280"}, "MODULE", "half a character"),
        (INPUT, {"links": {"data\udfffsheet": "https://example.com"}}, "MODULE", "half a character"),
        (INPUT, {"options": [{"id": "a", "type": "text", "label": "A", "help": ["x", ("\ud800",)]}]}, "MODULE", "half"),
        (INPUT, {"interfaces": ["wifi"]}, "interfaces", "can hold"),
        (INPUT, {"dependencies": [{"name": "x"}]}, "dependencies", "pip"),
        (INPUT, {"dependencies": [{"pip": "x", "version": "1.2"}]}, "dependencies", "says how it compares"),
        (INPUT, {"dependencies": [{"pip": "x", "version": 2}]}, "dependencies", "are text"),
        (INPUT, {"dependencies": [{"pip": "https://example.com/x.whl"}]}, "dependencies", "isn't a library's name"),
        (INPUT, {"dependencies": [{"pip": "x --index-url=http://example.com"}]}, "dependencies", "isn't a library"),
        (INPUT, {"dependencies": [{"pip": "x", "version": ">=1; os_name == 'nt'"}]}, "dependencies", "isn't a library"),
        (INPUT, {"environment": "mine"}, "environment", "'own'"),
        (INPUT, {"options_version": 0}, "options_version", "1 or more"),
        (INPUT, {"requires_api": [2, 3]}, "requires_api", "this Mycodo has API version 1"),
        (INPUT, {"period": 0}, "period", "above 0"),
        (INPUT, {"period": 1e300}, "period", "10 years at most"),
        # More than can be stored, wherever it is
        (INPUT, {"period": 10**4000}, "MODULE", "too large to be stored"),
        (INPUT, {"options_version": 10**30}, "MODULE", "too large to be stored"),
        (INPUT, {"measurements": [{"channel": -(10**30), "kind": "temperature", "unit": "celsius"}]}, "MODULE", "large"),
        (INPUT, {"options": [{"id": "a", "type": "integer", "label": "A", "max": 2**63}]}, "MODULE", "too large"),
        (INPUT, {"listens": "yes"}, "listens", "True or False"),
        (INPUT, {"measurements": []}, "measurements", "lists what the module records"),
        (INPUT, {"measurements": [{"channel": 0, "kind": "temperature", "unit": "C"}]}, "measurements[0]", "Unknown unit 'C'"),
        (INPUT, {"measurements": [{"channel": 0, "kind": "warmth", "unit": "celsius"}]}, "measurements[0]", "Unknown kind"),
        (
            INPUT,
            {"measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}] * 2},
            "measurements[1]",
            "used by one measurement",
        ),
        (INPUT, {"measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius", "calculated": True}]},
         "measurements[0]", "optionally name, help, enabled"),
        (INPUT, {"measurements": [{"channel": 0, "kind": "gpio_state", "unit": "bool", "on_change": "yes"}]},
         "measurements[0]", "on_change is True or False"),
        (INPUT, {"measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius", "on_change": True}]},
         "measurements[0]", "on_change is for a state, in bool or percent"),
        *(
            (INPUT, {"measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius", "range": bad}]},
             "measurements[0]", "range is the lowest and highest value")
            for bad in ([125, -40], [1, 1], [0], "0-100", [None, None], [0, "100"], [0, float("nan")], [True, 5])
        ),
        (INPUT, {"options": [{"id": "x", "type": "slider", "label": "X"}]}, "options.x", "Unknown option type"),
        (INPUT, {"measurements": [{"channel": 0, "kind": "setpoint", "unit": "none", "values_of": "i2c"}]},
         "measurements[0]", "values_of names an option of type method"),
        (INPUT, {"measurements_from": "values"}, "measurements_from", "names a group_list option"),
        (
            INPUT,
            {
                "measurements_from": "values",
                "options": [{"id": "values", "type": "group_list", "label": "V", "options": [
                    {"id": "kind", "type": "kind", "label": "K"}]}],
            },
            "measurements_from",
            "an option kind of type kind and unit of type unit",
        ),
        (INPUT, {"options": [{"id": "rows", "type": "group_list", "label": "R", "options": [
            {"id": "id", "type": "text", "label": "I"}]}]}, "options.rows.options.id", "the item's own"),
        (INPUT, {"options": [{"id": "x", "type": "integer", "label": "X", "min": 1, "default": 0}]}, "options.x",
         "default isn't a value this option accepts"),
        (INPUT, {"options": [{"id": "x", "type": "i2c", "default": "0x76"}]}, "options.x", "default isn't a value"),
        (INPUT, {"commands": [{"id": "do it", "label": "Do it"}]}, "commands.do it", "name of its method"),
        (INPUT, {"commands": [{"id": "tare"}]}, "commands.tare", "Add a label"),
        (OUTPUT, {"channels": []}, "channels", "lists its channels"),
        (OUTPUT, {"channels": [{"channel": 0, "type": "relay"}]}, "channels[0]", "type is one of"),
        (OUTPUT, {"channels": [{"channel": 0, "type": "pwm", "level": True}]}, "channels[0]", "of type amount"),
        (OUTPUT, {"channels": [{"channel": 0, "type": "amount", "level": "no"}]}, "channels[0]", "a boolean option"),
        (OUTPUT, {"channels": [{"channel": 0, "type": "amount", "level": 1}]}, "channels[0]", "a boolean option"),
        (OUTPUT, {"channels": [{"channel": 0, "type": "pwm"}, {"channel": 0, "type": "pwm"}]}, "channels[1]", "used once"),
        (OUTPUT, {"measurements": [{"channel": 4, "kind": "duration_time", "unit": "second"}]}, "measurements[0]",
         "no channel 4"),
        (FUNCTION, {"actions": 1}, "actions", "True or False"),
        (FUNCTION, {"actions": []}, "actions", "one for each list"),
        (FUNCTION, {"actions": [{"id": "high"}]}, "actions", "one for each list"),
        (FUNCTION, {"actions": [{"id": "Too high", "label": "Too high"}]}, "actions", "lowercase letters, digits and _"),
        (FUNCTION, {"actions": [{"id": "high", "label": " "}]}, "actions", "Each list has a label"),
        (FUNCTION, {"actions": [{"id": "high", "label": "A"}, {"id": "high", "label": "B"}]}, "actions", "the same id"),
        (FUNCTION, {"actions": [{"id": f"list_{n}", "label": "A"} for n in range(11)]}, "actions", "one for each list"),
        (FUNCTION, {"actions": [{"id": "off", "label": "Off", "undoes": "on"}]}, "actions", "another of the lists"),
        (FUNCTION, {"actions": [{"id": "off", "label": "Off", "undoes": "off"}]}, "actions", "another of the lists"),
        (FUNCTION, {"actions": [{"id": "off", "label": "Off", "help": 1}]}, "actions", "help is a text"),
        (INPUT, {"guide": "How to set it up"}, "guide", "a list of texts"),
        (INPUT, {"guide": ["One", 2]}, "guide", "a list of texts"),
        (INPUT, {"period_help": 1}, "period_help", "This is text"),
        (INPUT, {"commands": [{"id": "clean", "label": "Clean", "help": 1}]}, "commands.clean", "help is a text"),
        (INPUT, {"commands": [{"id": "clean", "label": "Clean", "advanced": 1}]}, "commands.clean", "True or False"),
        (
            INPUT,
            {"commands": [{"id": "clean", "label": "Clean", "show_if": {"option": "nowhere", "equals": 1}}]},
            "commands.clean",
            "id of an option of the module",
        ),
        (INPUT, {"measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius", "help": 1}]},
         "measurements[0]", "help is a text"),
        (INPUT, {"period": None}, "period", "Only a Function can have None for its period"),
        (ACTION, {"time_limit": 0}, "time_limit", "above 0, and a day at most"),
        (ACTION, {"time_limit": 86401}, "time_limit", "above 0, and a day at most"),
        (ACTION, {"time_limit": True}, "time_limit", "above 0, and a day at most"),
        (ACTION, {"takes": "seconds"}, "takes", "names a duration option"),
        (OUTPUT, {"look_every": "seconds"}, "look_every", "names a duration option"),
        (OUTPUT, {"look_every": "seconds", "options": [{"id": "seconds", "type": "integer", "label": "S"}]}, "look_every", "names a duration option"),
        (ACTION, {"takes": "seconds", "options": [{"id": "seconds", "type": "number", "label": "S"}]}, "takes", "names a duration option"),
        (ACTION, {"takes": "seconds", "time_limit": 5, "options": [{"id": "seconds", "type": "duration", "label": "S"}]}, "takes", "not both"),
        (FUNCTION, {"time_limit": 5}, "time_limit", "has no field with this name"),
        (ACTION, {"applies_to": ["output"]}, "applies_to", "'function', 'input' or both"),
        (ACTION, {"applies_to": []}, "applies_to", "'function', 'input' or both"),
    ],
)  # fmt: skip
def test_each_problem_names_its_field_and_what_to_change(base, change, field, message):
    problems = check_declaration(copy.deepcopy(base) | change, units)
    assert any(problem.field == field and message in problem.message for problem in problems), problems


@pytest.mark.parametrize(
    "base, change",
    [
        (FUNCTION, {"actions": [{"id": "high", "label": "Too high"}, {"id": "low", "label": "Too low"}]}),
        (FUNCTION, {"actions": False, "period": None}),
        (ACTION, {"time_limit": 0.5}),
        (ACTION, {"time_limit": 86400}),
        (ACTION, {"takes": "seconds", "options": [{"id": "seconds", "type": "duration", "label": "S"}]}),
        (OUTPUT, {"look_every": "seconds", "options": [{"id": "seconds", "type": "duration", "label": "S"}]}),
    ],
)
def test_how_actions_run_is_declared(base, change):
    assert check_declaration(copy.deepcopy(base) | change, units) == []


def test_every_problem_is_reported_at_once():
    problems = check_declaration({"kind": "input", "id": "X", "measurements": "none", "optoins": []}, units)
    assert {problem.field for problem in problems} == {"id", "name", "measurements", "optoins"}
    assert [problem.field for problem in check_declaration([], units)] == ["MODULE"]


def test_a_module_file_is_loaded_with_its_declaration_class_and_options(write_module):
    module = load_file(write_module(SENSOR), units)
    assert (module.kind, module.id, module.name, module.source) == ("input", "test_sensor", "Test sensor", "custom")
    assert issubclass(module.cls, Input) and module.cls.__name__ == "Sensor"
    assert module.cls.declaration["id"] == "test_sensor"
    with pytest.raises(TypeError):
        module.cls.declaration["id"] = "changed"
    assert module.validate({"offset": 2}).offset == 2
    assert module.validate({}).i2c.address == "0x76"
    assert module.options_version == 1
    own = ["i2c", "api_key", "offset", "city"]
    # After its own, those every Input has that measures by itself
    pre_output = ["pre_output", "pre_output_duration", "pre_output_during_measure"]
    assert [option["id"] for option in module.options] == [*own, *pre_output]


def problems_of(path):
    with pytest.raises(ModuleLoadError) as error:
        load_file(path, units)
    assert str(path) in str(error.value)
    return [(problem.field, problem.message) for problem in error.value.problems]


def test_an_input_cant_have_an_option_that_mycodo_gives_it(write_module):
    text = """
from mycodo.module import Input
MODULE = {"kind": "input", "id": "a", "name": "A", "period": 5, "options": [{"id": "pre_output", "type": "text",
  "label": "x"}], "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}]}
class A(Input):
    def measure(self): return {}
"""
    ((field, message),) = problems_of(write_module(text))
    assert field == "options" and message.startswith("pre_output is an option that Mycodo gives every Input")


def test_a_mycodo_8_module_is_named_as_one(write_module):
    ((field, message),) = problems_of(write_module("INPUT_INFORMATION = {'input_name_unique': 'BME280'}\n"))
    assert field == "file" and "Mycodo 8 module (INPUT_INFORMATION)" in message and "porting guide" in message


@pytest.mark.parametrize(
    ("text", "field", "message"),
    [
        ("x = 1\n", "MODULE", "has no MODULE"),
        ("MODULE = {'kind': 'input', 'id': 'a', 'name': 'A', 'measurements': []}\n", "measurements", "lists what"),
        (SENSOR.replace("class Sensor(Input):", "class Sensor:"), "class", "one class that subclasses Input. Found: none"),
        (SENSOR + "\nclass Second(Input):\n    def measure(self):\n        return {}\n", "class", "Found: Sensor, Second"),
        (SENSOR.replace("def measure(self):", "def read(self):"), "class", "Sensor needs a measure() method"),
        (SENSOR.replace('"name": "Test sensor",', '"name": "Test sensor", "listens": True,'), "class", "needs a listen()"),
        (RELAYS.replace("def set(self,", "def switch(self,"), "class", "needs a set() method"),
        (REGULATOR.replace("def run(self):", "def go(self):"), "class", "needs a run() method"),
        (REGULATOR.replace("def run(self):", "async def run(self):"), "class", "run() is an async def"),
        (REGULATOR.replace("def run(self):", "def changed(self, change):\n        pass\n\n    def run(self):"),
         "class", "needs 'on_change': True"),
        (REGULATOR.replace('"actions": True,', '"actions": True, "clock": "setpoint",'), "clock", "a boolean option"),
        (REGULATOR.replace('"actions": True,', '"actions": True, "clock": ["setpoint"],'), "clock", "a boolean option"),
        (REGULATOR.replace('"actions": True,', '"actions": True, "clock": [],'), "clock", "a boolean option"),
        (REGULATOR.replace('"types": ["on_off"]}', '"types": ["on_off"], "controls": True, "live": True}'),
         "options.raise_output", "can't be live"),
        (REGULATOR.replace('"types": ["on_off"]}', '"types": ["on_off"], "live": True}'),
         "options.raise_output", "can't be live"),
        (REGULATOR.replace('"types": ["on_off"]}', '"types": ["on_off"], "holds": True, "controls": True}'),
         "options.raise_output", "either of the two"),
        (REGULATOR.replace('"types": ["on_off"]}', '"types": ["on_off"], "holds": True, "reads": True}'),
         "options.raise_output", "only read"),
        (REGULATOR.replace('"types": ["on_off"]}', '"types": ["on_off"], "keeps_off": {"option": "no", "equals": 1}}'),
         "options.raise_output", "'keeps_off' is {"),
        (SENSOR.replace('"label": "City"', '"label": "City", "live": True'), "options.city", "for a Function's options"),
        (NOTIFY.replace("def run(self, values):", "def go(self, values):"), "class", "needs a run() method"),
        (SENSOR.replace('"options": [', '"commands": [{"id": "tare", "label": "Tare"}],\n    "options": ['),
         "commands.tare", "needs a method named tare"),
        ("import a_library_that_isnt_installed\n" + SENSOR, "file", "imports a_library_that_isnt_installed at the top"),
        ("def broken(:\n", "file", "Line 1"),
        ("raise RuntimeError('boom')\n", "file", "fails when it's loaded: RuntimeError: boom"),
    ],
)  # fmt: skip
def test_a_module_that_cant_be_used_says_why(write_module, text, field, message):
    problems = problems_of(write_module(text))
    assert any(found == field and message in said for found, said in problems), problems


def test_a_file_that_cant_be_read_or_isnt_python(tmp_path, write_module):
    assert "can't be read" in problems_of(tmp_path / "missing.py")[0][1]
    assert problems_of(write_module(SENSOR, "notes.txt"))[0][1].startswith("A module is a Python file")


def test_two_files_with_the_same_name_are_two_modules(write_module):
    first = load_file(write_module(SENSOR, "sensor.py", folder="one"), units)
    second = load_file(write_module(SENSOR.replace("test_sensor", "other_sensor"), "sensor.py", folder="two"), units)
    assert (first.id, second.id) == ("test_sensor", "other_sensor")
    assert first.cls is not second.cls and first.cls.declaration["id"] == "test_sensor"


def test_the_registry_has_the_modules_that_come_with_mycodo():
    registry = Registry.with_builtin()
    assert registry.problems == {}
    cpu_load = registry.get("input", "system_cpu_load")
    assert (cpu_load.source, cpu_load.name) == ("builtin", "CPU load")
    assert cpu_load in registry.all("input")
    outputs = [module.id for module in registry.all("output")]
    assert "gpio_on_off" in outputs and "kasa_plug" in outputs and "mqtt_on_off" in outputs
    # A file of what modules share, named with _, isn't a module
    assert not any(module.startswith("_") for module in outputs)


def test_the_registry_loads_a_folder_and_keeps_what_is_wrong_with_the_rest(write_module, tmp_path):
    write_module(SENSOR, "sensor.py", folder="custom/inputs")
    write_module(RELAYS, "relays.py", folder="custom/outputs")
    write_module("INPUT_INFORMATION = {}\n", "old.py", folder="custom/inputs")
    write_module(SENSOR, "copy_of_sensor.py", folder="custom/inputs")
    write_module("raise RuntimeError('not a module')\n", "_helpers.py", folder="custom/inputs")
    registry = Registry.with_builtin()
    registry.add_directory(tmp_path / "custom", "custom")
    modules = [(module.kind, module.id, module.source) for module in registry.all()]
    assert ("input", "system_cpu_load", "builtin") in modules
    assert [module for module in modules if module[2] != "builtin"] == [
        ("output", "test_relays", "custom"),
        ("input", "test_sensor", "custom"),
    ]
    by_file = {where.replace("\\", "/").rsplit("/", 1)[-1]: problems for where, problems in registry.problems.items()}
    assert set(by_file) == {"old.py", "sensor.py"}
    assert "Mycodo 8 module" in by_file["old.py"][0].message
    assert "Another input module already has the id test_sensor" in by_file["sensor.py"][0].message
    assert registry.find("input", "nothing") is None
    with pytest.raises(UnknownModule, match="no input module with the id nothing"):
        registry.get("input", "nothing")


@pytest.mark.parametrize(
    "change",
    [
        {"interfaces": [["i2c"]]},
        {"interfaces": [{"bus": 1}]},
        {"measurements": [{"channel": 0, "kind": ["temperature"], "unit": "celsius"}]},
        {"measurements": [{"channel": 0, "kind": "temperature", "unit": {"c": 1}}]},
        {"options": [{"id": "x", "type": ["text"], "label": "X"}]},
        {"options": [{"id": "x", "type": "channel", "label": "X", "types": "on_off"}]},
        {"options": [{"id": ["x"], "type": "text", "label": "X", "show_if": {"option": "y"}}]},
        {"options": [{"id": "x", "type": "text", "label": "X", "show_if": "y"}]},
        {5: "five", "measurments": []},
        {"dependencies": [["pip", "x"]]},
        {"commands": [{"id": ["tare"], "label": "Tare"}]},
        {"channel_options": {"startup": "off"}},
        {"period": "often"},
    ],
)
def test_a_value_of_the_wrong_type_is_a_problem_not_a_crash(change):
    assert check_declaration(copy.deepcopy(INPUT) | change, units) != []


@pytest.mark.parametrize(
    ("kind", "unit", "fits"),
    [
        ("temperature", "fahrenheit", True),
        ("temperature", "percent", False),
        ("humidity", "celsius", False),
        ("co2", "percent", True),
        # A kind without a dimension is stored as reported, in whatever unit
        ("setpoint", "celsius", True),
        ("light", "lux", True),
    ],
)
def test_a_measurements_unit_fits_its_kind(kind, unit, fits):
    declaration = copy.deepcopy(INPUT) | {"measurements": [{"channel": 0, "kind": kind, "unit": unit}]}
    problems = check_declaration(declaration, units)
    assert (problems == []) is fits
    if not fits:
        assert f"{kind} isn't measured in {unit}" in problems[0].message


def test_defaults_inside_a_group_are_checked():
    group = {"id": "rules", "type": "group_list", "label": "Rules", "options": [
        {"id": "above", "type": "integer", "label": "Above", "min": 1, "default": 0}]}  # fmt: skip
    problems = check_declaration(copy.deepcopy(INPUT) | {"options": [group]}, units)
    assert [problem.field for problem in problems] == ["options.rules.options.above"]


def test_a_file_can_have_a_class_the_modules_class_builds_on(write_module):
    text = SENSOR.replace(
        "class Sensor(Input):",
        "class Base(Input):\n    def helper(self):\n        return 1\n\n\nclass Sensor(Base):",
    )
    assert load_file(write_module(text), units).cls.__name__ == "Sensor"


def test_a_command_isnt_one_of_the_methods_every_module_has(write_module):
    text = SENSOR.replace('"options": [', '"commands": [{"id": "sleep", "label": "Sleep"}],\n    "options": [')
    assert problems_of(write_module(text))[0][1] == "Sensor needs a method named sleep for this command"


BAD_FILES = {
    "unhashable.py": SENSOR.replace('"name": "Test sensor",', '"name": "Test sensor", "interfaces": [["i2c"]],'),
    "exits.py": "import sys\nsys.exit(3)\n",
    "mixed_keys.py": "MODULE = {'kind': 'input', 5: 'five', 'measurments': []}\n",
    "kind_as_list.py": "MODULE = {'kind': ['input']}\n",
    "raises.py": "raise KeyError('boom')\n",
}


def test_one_bad_file_never_stops_the_others(write_module, tmp_path):
    for name, text in BAD_FILES.items():
        write_module(text, name)
    write_module(RELAYS, "relays.py")
    registry = Registry.with_builtin()
    registry.add_directory(tmp_path / "custom", "custom")
    assert [module.id for module in registry.all() if module.source != "builtin"] == ["test_relays"]
    assert registry.get("input", "system_cpu_load").source == "builtin"
    assert {where.replace("\\", "/").rsplit("/", 1)[-1] for where in registry.problems} == set(BAD_FILES)
    for problems in registry.problems.values():
        assert problems and all(problem.message for problem in problems)


def test_an_error_nobody_expected_is_still_that_files_problem(write_module, monkeypatch):
    from mycodo.registry import loader

    def broken_check(declaration, units):
        raise RuntimeError("a bug in the check")

    monkeypatch.setattr(loader, "check_declaration", broken_check)
    registry = Registry()
    assert registry.add_file(write_module(SENSOR)) is None
    ((problem,),) = registry.problems.values()
    assert "can't be checked: RuntimeError: a bug in the check" in problem.message


def test_a_declaration_has_its_limits():
    deep: list = []
    for _ in range(100_000):
        deep = [deep]
    itself: list = []
    itself.append(itself)
    for given in (deep, itself, "x" * 300_000, list(range(6000))):
        (problem,) = check_declaration(INPUT | {"description": given}, units)
        assert problem.field == "MODULE" and ("more than" in problem.message or "deeper" in problem.message)


def test_what_a_user_wrote_is_isolated_wherever_it_is(write_module):
    text = 'MODULE["options"] = [{"id": "code", "type": "code", "label": "Code"}]\n'
    path = write_module(SENSOR)
    assert not load_file(path, units, "builtin").isolated
    assert load_file(path, units, "custom").isolated and load_file(path, units, "package").isolated
    # Also in a module that comes with Mycodo, for a device's options or its channels'
    for name, added in (("one.py", text), ("two.py", text.replace("options", "channel_options"))):
        assert load_file(write_module(SENSOR + "\n" + added, name), units, "builtin").isolated
    # And for what's typed into a command
    command = (
        text.replace('["options"] = [', '["commands"] = [{"id": "try_it", "label": "Try", "fields": [').strip() + "}]\n"
    )
    command = SENSOR + "\n    def try_it(self, code):\n        pass\n\n" + command
    assert load_file(write_module(command, "three.py"), units, "builtin").isolated


def test_a_module_says_which_methods_it_has(write_module):
    methods = (
        "    async def setup(self):\n        pass\n\n    @classmethod\n    def validate(cls, options):\n        pass\n"
    )
    module = load_file(write_module(SENSOR + "\n" + methods), units)
    assert module.methods == {"setup": True, "measure": False, "validate": False}


def test_the_largest_whole_number_that_can_be_stored_is_taken():
    option = {"id": "a", "type": "integer", "label": "A", "max": 2**63 - 1, "min": -(2**63) + 1}
    assert check_declaration(copy.deepcopy(INPUT) | {"options": [option]}, units) == []
