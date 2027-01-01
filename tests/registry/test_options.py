"""How options are declared and how the values users give are checked."""

import datetime
import time
import uuid

import pytest
from pydantic import ValidationError

from mycodo.registry import InvalidOptions, Reference, Registry, commands
from mycodo.registry import options as tools

M1, M2, M3, C1, D1 = (str(uuid.uuid4()) for _ in range(5))

OPTIONS = [
    {"id": "name", "type": "text", "label": "Name", "min_length": 2, "max_length": 10, "pattern": "^[a-z ]+$"},
    {"id": "count", "type": "integer", "label": "Count", "default": 3, "min": 1, "max": 10},
    {"id": "gain", "type": "number", "label": "Gain", "default": 1.5, "min": 0},
    {"id": "on", "type": "boolean", "label": "On", "default": True},
    {"id": "mode", "type": "select", "label": "Mode", "choices": ["fast", {"value": "slow", "label": "Slow"}]},
    {"id": "days", "type": "multi_select", "label": "Days", "choices": ["mon", "tue", "wed"], "default": ["mon"]},
    {"id": "wait", "type": "duration", "label": "Wait", "default": 60},
    {"id": "at", "type": "time_of_day", "label": "At"},
    {"id": "since", "type": "date", "label": "Since"},
    {"id": "password", "type": "secret", "label": "Password"},
    {"id": "sensor", "type": "measurement", "label": "Sensor", "required": True},
    {"id": "level", "type": "measurement_value", "label": "Level", "of": "sensor"},
    {"id": "sensors", "type": "measurements", "label": "Sensors", "min_items": 0, "max_items": 2},
    {"id": "relay", "type": "channel", "label": "Relay"},
    {"id": "other", "type": "device", "label": "Other"},
    {"id": "pin", "type": "gpio_pin", "label": "Pin"},
    {"id": "i2c", "type": "i2c", "addresses": ["0x76"]},
    {"id": "uart", "type": "uart"},
    {"id": "script", "type": "code", "label": "Script"},
    {
        "id": "rules",
        "type": "group_list",
        "label": "Rules",
        "options": [
            {"id": "sensor", "type": "measurement", "label": "Sensor", "required": True},
            {"id": "above", "type": "number", "label": "Above", "default": 0},
            {"id": "note", "type": "text", "label": "Note"},
        ],
    },
]


def test_these_options_are_declared_correctly():
    assert tools.check_options(OPTIONS, "options") == []


@pytest.mark.parametrize(
    ("options", "field", "message"),
    [
        ("not a list", "options", "list of options"),
        (["text"], "options[0]", "dict with an id and a type"),
        ([{"id": "Name", "type": "text", "label": "x"}], "options.Name", "lowercase"),
        ([{"id": "model_name", "type": "text", "label": "x"}], "options.model_name", "not model_"),
        ([{"id": "a", "type": "text", "label": "x"}, {"id": "a", "type": "text", "label": "y"}], "options.a", "Two"),
        ([{"id": "a", "type": "slider", "label": "x"}], "options.a", "Unknown option type 'slider'"),
        ([{"id": "a", "type": "text", "label": "x", "choices": []}], "options.a", "text option has no choices"),
        ([{"id": "a", "type": "text"}], "options.a", "Add a label"),
        ([{"id": "a", "type": "select", "label": "x"}], "options.a", "Add choices"),
        ([{"id": "a", "type": "select", "label": "x", "choices": [{"label": "A"}]}], "options.a", "needs a 'value'"),
        ([{"id": "a", "type": "number", "label": "x", "min": "1"}], "options.a", "min is a number"),
        ([{"id": "a", "type": "text", "label": "x", "pattern": "("}], "options.a", "regular expression"),
        ([{"id": "a", "type": "measurement", "label": "x", "kinds": "temperature"}], "options.a", "kinds is a list"),
        ([{"id": "a", "type": "channel", "label": "x", "types": ["relay"]}], "options.a", "on_off, pwm and amount"),
        ([{"id": "a", "type": "text", "label": "x", "show_if": {"option": "b"}}], "options[0].show_if", "another"),
        ([{"id": "a", "type": "measurement_value", "label": "x", "of": "b"}], "options.a", "'of' names"),
        (
            [{"id": "a", "type": "group_list", "label": "x", "options": [
                {"id": "b", "type": "group_list", "label": "y", "options": []}]}],
            "options.a.options.b",
            "inside another",
        ),
        ([{"id": "a", "type": "group_list", "label": "x"}], "options.a.options", "list of options"),
        ([{"id": "copy", "type": "text", "label": "x"}], "options.copy", "can't have the id copy"),
        ([{"id": "a", "type": "integer", "label": "x", "step": 0}], "options.a", "step is a whole number above 0"),
        ([{"id": "a", "type": "integer", "label": "x", "step": 0.5}], "options.a", "step is a whole number above 0"),
        ([{"id": "a", "type": "number", "label": "x", "step": -1}], "options.a", "step is above 0"),
        ([{"id": "json", "type": "text", "label": "x"}], "options.json", "can't have the id json"),
        ([{"id": "a", "type": ["text"], "label": "x"}], "options.a", "Unknown option type"),
        ([{"id": "a", "type": "channel", "label": "x", "types": "on_off"}], "options.a", "types is a list"),
        ([{"id": "a", "type": "channel", "label": "x", "types": [["on_off"]]}], "options.a", "types is a list"),
        ([{"id": ["a"], "type": "text", "label": "x", "show_if": {"option": "b"}}], "options[0]", "lowercase"),
        (
            [{"id": "a", "type": "text", "label": "x"},
             {"id": "b", "type": "text", "label": "y", "show_if": {"option": "a", "is": "x"}}],
            "options[1].show_if",
            "'equals': value",
        ),
        (
            [{"id": "a", "type": "text", "label": "x"},
             {"id": "b", "type": "text", "label": "y", "show_if": {"option": "a", "in": "x"}}],
            "options[1].show_if",
            "'in': [values]",
        ),
        ([{"id": "a", "type": "group_list", "label": "x", "item_label": 3, "options": []}], "options.a", "item_label"),
        (
            [{"id": "a", "type": "group_list", "label": "x", "options": [{"id": "b", "type": "secret", "label": "y"}]}],
            "options.a.options.b",
            "secret option can't be inside a group_list",
        ),
        (
            [{"id": "a", "type": "group_list", "label": "x", "options": [{"id": "b", "type": "code", "label": "y"}]}],
            "options.a.options.b",
            "code option can't be inside a group_list",
        ),
        ([{"id": "a", "type": "gpio_pin", "label": "x", "can": "fly"}], "options.a", 'can is "pwm" or left out'),
        ([{"id": "a", "type": "text", "label": "x", "can": "pwm"}], "options.a", "can"),
        ([{"id": "a", "type": "method", "label": "x", "kinds": ["daily"]}], "options.a", "schedule and program"),
        ([{"id": "a", "type": "method", "label": "x", "kinds": "program"}], "options.a", "kinds is a list"),
        ([{"id": "a", "type": "method", "label": "x", "values_of": "b"}], "options.a", "'values_of' names"),
        ([{"id": "a", "type": "measurement", "label": "x", "converts_to": "a"}], "options.a", "'converts_to' names"),
        ([{"id": "a", "type": "number", "label": "x", "values_of": "b"}], "options.a", "values_of"),
        ([{"id": "a", "type": "method", "label": "x", "day_begins": "b"}], "options.a", "the time a new day begins at"),
        ([{"id": "a", "type": "method", "label": "x", "starts_on": "a"}], "options.a", "the date it begins on"),
        ([{"id": "a", "type": "method", "label": "x", "by": "b"}], "options.a", "the run it's read by"),
        (
            [{"id": "a", "type": "method", "label": "x", "by": "b"},
             {"id": "b", "type": "device", "label": "y", "kinds": ["function"], "modules": ["run_program"]}],
            "options.a",
            "reads True",
        ),
        (
            [{"id": "a", "type": "method", "label": "x", "by": "b"},
             {"id": "b", "type": "device", "label": "y", "kinds": ["function"], "reads": True}],
            "options.a",
            "modules ['run_program']",
        ),
        ([{"id": "a", "type": "method", "label": "x", "keeps_place": "yes"}], "options.a", "keeps_place is True or"),
        ([{"id": "a", "type": "device", "label": "x", "reads": 1}], "options.a", "reads is True or False"),
        ([{"id": "a", "type": "text", "label": "x", "reads": True}], "options.a", "reads"),
        (
            [{"id": "b", "type": "measurement", "label": "x"},
             {"id": "a", "type": "measurement_value", "label": "y", "of": "b", "difference": "yes"}],
            "options.a",
            "difference",
        ),
    ],
)  # fmt: skip
def test_what_is_wrong_with_a_declaration_is_said_with_its_place(options, field, message):
    problems = tools.check_options(options, "options")
    assert any(problem.field == field and message in problem.message for problem in problems), problems


@pytest.fixture(scope="module")
def model():
    return tools.build_model("test_options", OPTIONS)


def test_options_not_given_get_their_defaults(model):
    values = tools.validate(model, {})
    assert (values.count, values.gain, values.on, values.days, values.wait) == (3, 1.5, True, ["mon"], 60)
    assert (values.name, values.sensor, values.sensors, values.rules, values.i2c) == (None, None, [], [], None)
    assert tools.to_stored(values)["days"] == ["mon"]


def test_values_come_back_with_real_types_and_are_stored_as_json(model):
    given = {
        "name": "grow tent",
        "count": 5,
        "mode": "slow",
        "at": "06:30",
        "since": "2026-12-01",
        "sensor": {"measurement": M1},
        "level": 21.5,
        "sensors": [{"measurement": M2}, {"measurement": M3}],
        "relay": {"channel": C1},
        "other": {"device": D1},
        "pin": "GPIO17",
        "i2c": {"address": "0x76"},
        "uart": {"device": "/dev/ttyAMA0", "baud": 115200},
        "rules": [{"sensor": {"measurement": M2}, "above": 30}, {"sensor": {"measurement": M3}}],
    }
    values = tools.validate(model, given)
    assert values.at == datetime.time(6, 30) and values.since == datetime.date(2026, 12, 1)
    assert (values.sensor.measurement, values.relay.channel, values.other.device) == (M1, C1, D1)
    assert (values.i2c.bus, values.i2c.address, values.uart.baud) == (1, "0x76", 115200)
    assert [(rule.sensor.measurement, rule.above) for rule in values.rules] == [(M2, 30), (M3, 0)]
    stored = tools.to_stored(values)
    assert (stored["at"], stored["since"], stored["i2c"]) == (
        "06:30:00",
        "2026-12-01",
        # What the bus is goes in when a device's options are saved
        {"bus": 1, "address": "0x76", "path": None},
    )
    # An item has an ID of its own, given when it's first saved
    assert stored["rules"][1] == {"sensor": {"measurement": M3}, "above": 0.0, "note": None, "id": None}
    # What's stored is accepted again as it is
    assert tools.to_stored(tools.validate(model, stored)) == stored
    with pytest.raises(Exception, match="frozen"):
        values.count = 9


@pytest.mark.parametrize(
    ("given", "option"),
    [
        ({"name": "x"}, "name"),
        ({"name": "much too long a name"}, "name"),
        ({"name": "UPPER"}, "name"),
        ({"count": 0}, "count"),
        ({"count": 11}, "count"),
        ({"count": 2.5}, "count"),
        ({"count": "many"}, "count"),
        ({"count": True}, "count"),
        ({"gain": False}, "gain"),
        ({"wait": True}, "wait"),
        ({"at": 3600}, "at"),
        ({"since": 20261201}, "since"),
        ({"name": "ab1"}, "name"),
        ({"rules": "none"}, "rules"),
        ({"rules": ["none"]}, "rules.0"),
        ({"gain": -1}, "gain"),
        ({"gain": float("nan")}, "gain"),
        ({"mode": "medium"}, "mode"),
        ({"days": ["mon", "sun"]}, "days.1"),
        ({"wait": -5}, "wait"),
        ({"at": "25:00"}, "at"),
        ({"since": "yesterday"}, "since"),
        ({"sensor": {"measurement": "not-an-id"}}, "sensor.measurement"),
        ({"sensor": {"channel": C1}}, "sensor.measurement"),
        ({"sensor": M1}, "sensor"),
        ({"sensors": [{"measurement": M1}] * 3}, "sensors"),
        ({"i2c": {"address": "118"}}, "i2c.address"),
        ({"i2c": {"address": "0x76", "speed": 1}}, "i2c.speed"),
        ({"uart": {"device": "ttyAMA0"}}, "uart.device"),
        ({"pin": ""}, "pin"),
        ({"rules": [{"above": 1, "below": 2}]}, "rules.0.below"),
        ({"unknown": 1}, "unknown"),
    ],
)
def test_a_value_that_doesnt_fit_names_its_option(model, given, option):
    with pytest.raises(InvalidOptions) as error:
        tools.validate(model, given)
    assert option in error.value.errors, error.value.errors


def test_an_unknown_option_is_called_that(model):
    with pytest.raises(InvalidOptions, match="unknown: No such option"):
        tools.validate(model, {"unknown": 1})


def test_everything_the_values_point_at_is_found_with_its_path(model):
    stored = tools.to_stored(
        tools.validate(
            model,
            {
                "sensor": {"measurement": M1},
                "sensors": [{"measurement": M2}, {"measurement": M3}],
                "relay": {"channel": C1},
                "other": {"device": D1},
                "rules": [{"sensor": {"measurement": M2}}, {"sensor": {"measurement": M1}}],
            },
        )
    )
    assert tools.references(OPTIONS, stored) == [
        Reference("sensor", "measurement", M1),
        Reference("sensors.0", "measurement", M2),
        Reference("sensors.1", "measurement", M3),
        Reference("relay", "channel", C1),
        Reference("other", "device", D1),
        Reference("rules.0.sensor", "measurement", M2),
        Reference("rules.1.sensor", "measurement", M1),
    ]
    assert tools.references(OPTIONS, tools.to_stored(tools.validate(model, {}))) == []


def test_the_methods_in_use_are_found_by_where_theyre_picked():
    options = [
        {"id": "by", "type": "select", "label": "By", "choices": ["number", "method"]},
        {"id": "plan", "type": "method", "label": "Plan", "show_if": {"option": "by", "equals": "method"}},
        {
            "id": "zones",
            "type": "group_list",
            "label": "Zones",
            "options": [{"id": "plan", "type": "method", "label": "Plan"}],
        },
    ]
    assert tools.check_options(options, "options") == []
    values = {"by": "method", "plan": {"method": "m"}, "zones": [{"id": "z", "plan": {"method": "n"}}, {"id": "y"}]}
    assert tools.methods_chosen(options, values) == {"plan": tools.Chosen("m"), "zones.z.plan": tools.Chosen("n")}
    assert tools.methods_chosen(options, values | {"by": "number"}) == {"zones.z.plan": tools.Chosen("n")}


# What a Function that runs a program has beside it
PROGRAM = [
    {"id": "program", "type": "method", "label": "Program", "kinds": ["program"], "others_by": "others"},
    {"id": "value", "type": "text", "label": "Value", "value_of": "program"},
    {"id": "or_own", "type": "boolean", "label": "Or its own", "show_if": {"option": "value", "given": True}},
    {"id": "power", "type": "text", "label": "Power", "value_of": "program", "values_in": "percent"},
    {
        "id": "others",
        "type": "group_list",
        "label": "Its other values",
        "options": [
            {"id": "which", "type": "text", "label": "Which", "value_of": "program"},
            {"id": "measurement", "type": "measurement", "label": "Measurement"},
        ],
    },
]


def test_the_values_of_a_program_that_are_gone_by_are_found():
    assert tools.check_options(PROGRAM, "options") == []
    listed = [
        {"id": "a", "which": "hot", "measurement": {"measurement": M1}},
        {"id": "b", "which": "pump"},
        {"id": "c"},
    ]
    values = {"program": {"method": "m"}, "value": "hot", "power": "burner", "others": listed}
    found = tools.methods_chosen(PROGRAM, values)["program"]
    assert found.values == (
        ("value", "hot"),
        ("power", "burner"),
        ("others.0.which", "hot"),
        ("others.1.which", "pump"),
    )
    assert found.others_by == (("hot", M1),) and found.other_values == {"hot", "burner", "pump"}
    # The power says for itself what it's in: it isn't what the method's own option is about
    assert tools.value_of(PROGRAM, values, "program") == "hot"
    assert tools.value_of(PROGRAM, values | {"value": ""}, "program") == ""
    assert list(tools.given_in(PROGRAM, values)) == [("power", "m", "percent", "burner")]
    # Shown once anything is given
    assert "or_own" in tools.shown_options(PROGRAM, values)
    assert "or_own" not in tools.shown_options(PROGRAM, values | {"value": ""})


POWER = {"id": "power", "type": "text", "label": "Power", "value_of": "program", "values_in": "percent"}
HEATER = {"id": "heater", "type": "channel", "label": "Heater"}
AIR = {"id": "air", "type": "measurement", "label": "Air"}
BAND = {"id": "band", "type": "measurement_value", "label": "Band", "of": "air", "holds_within": "program"}


def test_what_a_power_drives_and_what_a_distance_does_are_declared_right():
    program = {key: value for key, value in PROGRAM[0].items() if key != "others_by"}
    good = [program, POWER | {"drives": ["heater"], "below_0": "heater", "only_on_off": True}, HEATER, AIR]
    good += [BAND | {"goes_past": {"option": "power", "in": ["x"]}, "side": "above", "difference": True}]
    assert tools.check_options(good, "options") == []


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ([PROGRAM[1]], "'value_of' names the method option whose value it is"),
        ([PROGRAM[0] | {"others_by": "value"}, PROGRAM[1]], "'others_by'"),
        ([PROGRAM[0], PROGRAM[4] | {"options": PROGRAM[4]["options"][:1]}], "'others_by' names a list"),
        ([{"id": "a", "type": "text", "label": "A", "values_in": "percent"}], "'values_in' goes with 'value_of'"),
        ([PROGRAM[0], POWER | {"drives": ["value"]}, HEATER], "'drives' lists the channel options"),
        ([PROGRAM[0], POWER | {"below_0": "heater"}, HEATER], "'drives' lists the channel options"),
        ([PROGRAM[0], POWER | {"drives": ["heater"], "only_on_off": 1}, HEATER], "only_on_off is True or False"),
        ([PROGRAM[0], AIR, BAND | {"goes_past": {"option": "gone", "equals": 1}}], "'goes_past' is"),
        ([PROGRAM[0], AIR, BAND | {"goes_past": {"option": "air"}}], "'goes_past' is"),
        ([PROGRAM[0], AIR, BAND | {"side": "left"}], "side is 'below' or 'above'"),
        ([{"id": "a", "type": "text", "label": "A"},
          {"id": "b", "type": "text", "label": "B", "show_if": {"option": "a", "given": False}}], "'given': True"),
    ],
)  # fmt: skip
def test_what_names_a_programs_value_is_declared_right(options, message):
    problems = tools.check_options(options, "options")
    assert problems and message in " ".join(one.message for one in problems), problems


def test_required_options_without_a_value_are_listed(model):
    stored = tools.to_stored(tools.validate(model, {"rules": [{"above": 1}, {"sensor": {"measurement": M1}}]}))
    assert tools.missing_required(OPTIONS, stored) == ["sensor", "rules.0.sensor"]
    stored["sensor"] = {"measurement": M1}
    stored["rules"][0]["sensor"] = {"measurement": M2}
    assert tools.missing_required(OPTIONS, stored) == []


def test_paths():
    stored = {"rules": [{"sensor": {"measurement": M1}, "note": "a"}, {"sensor": None, "note": "b"}], "password": "c"}
    assert tools.paths_of_type(OPTIONS, stored, "secret") == ["password"]
    assert tools.paths_of_type(OPTIONS, stored, "text") == ["name", "rules.0.note", "rules.1.note"]
    assert tools.get_path(stored, "rules.1.note") == "b"
    tools.set_path(stored, "rules.1.note", None)
    tools.set_path(stored, "password", None)
    assert (stored["rules"][1]["note"], stored["password"], stored["rules"][0]["note"]) == (None, None, "a")
    assert tools.option_at(OPTIONS, "rules.0.sensor")["type"] == "measurement"
    assert tools.option_at(OPTIONS, "sensors.1")["id"] == "sensors"
    assert tools.option_at(OPTIONS, "nothing.here") is None
    # Values that aren't what the options expect are walked without failing
    assert tools.paths_of_type(OPTIONS, {"rules": "none"}, "text") == ["name"]
    assert tools.paths_of_type(OPTIONS, {"rules": ["none", 5]}, "text") == ["name"]


def test_a_pattern_has_to_match_the_whole_text():
    model = tools.build_model("patterns", [
        {"id": "word", "type": "text", "label": "Word", "pattern": "[a-z]+"},
        {"id": "either", "type": "text", "label": "Either", "pattern": "on|off"},
    ])  # fmt: skip
    assert tools.validate(model, {"word": "abc", "either": "off"}).word == "abc"
    for given in ({"word": "ABC1abc"}, {"word": "abc1"}, {"word": "abc\n"}, {"either": "only"}, {"either": "xoff"}):
        with pytest.raises(InvalidOptions):
            tools.validate(model, given)


@pytest.mark.parametrize("pattern", ["(", "a)|(b", "(?!admin)[a-z]+", r"(a)\1", "((a{1000}){1000}){1000}", 3, None])
def test_a_pattern_that_cant_be_used_is_refused(pattern):
    problems = tools.check_options([{"id": "a", "type": "text", "label": "A", "pattern": pattern}], "options")
    assert len(problems) == 1 and "regular expression" in problems[0].message


def test_no_pattern_can_keep_the_process_busy():
    # With Python's own engine this takes years, and nothing else runs meanwhile
    options = [{"id": "a", "type": "text", "label": "A", "pattern": "(a+)+b"}]
    assert tools.check_options(options, "options") == []
    model, began = tools.build_model("busy", options), time.monotonic()
    with pytest.raises(InvalidOptions):
        tools.validate(model, {"a": "a" * 5000})
    assert time.monotonic() - began < 1


def test_code_says_what_its_written_in():
    code = {"id": "a", "type": "code", "label": "A"}
    assert tools.check_options([code | {"language": "shell"}], "options") == []
    assert "python" in tools.check_options([code | {"language": "perl"}], "options")[0].message


SHOWN = [
    {"id": "interface", "type": "select", "label": "Interface", "choices": ["i2c", "uart", "ftdi"], "default": "i2c"},
    {"id": "address", "type": "text", "label": "Address", "required": True,
     "show_if": {"option": "interface", "equals": "i2c"}},
    {"id": "port", "type": "text", "label": "Port", "required": True,
     "show_if": {"option": "interface", "in": ["uart", "ftdi"]}},
    {"id": "sensors", "type": "measurements", "label": "Sensors", "min_items": 2,
     "show_if": {"option": "interface", "equals": "ftdi"}},
    {"id": "rules", "type": "group_list", "label": "Rules", "min_items": 1,
     "show_if": {"option": "interface", "equals": "uart"}, "options": [
         {"id": "mode", "type": "select", "label": "Mode", "choices": ["a", "b"], "default": "a"},
         {"id": "only_b", "type": "text", "label": "Only for b", "required": True,
          "show_if": {"option": "mode", "equals": "b"}},
     ]},
]  # fmt: skip


def test_an_option_that_isnt_shown_isnt_needed():
    assert tools.check_options(SHOWN, "options") == []
    model = tools.build_model("shown", SHOWN)

    def missing(**given):
        return tools.missing_required(SHOWN, tools.to_stored(tools.validate(model, given)))

    assert missing() == ["address"]
    assert missing(address="0x76") == []
    assert missing(interface="uart") == ["port", "rules"]
    assert missing(interface="uart", port="/dev/ttyS0", rules=[{}]) == []
    assert missing(interface="uart", port="/dev/ttyS0", rules=[{"mode": "b"}]) == ["rules.0.only_b"]
    assert missing(interface="uart", port="/dev/ttyS0", rules=[{"mode": "b", "only_b": "x"}]) == []
    # What's inside a list that isn't shown isn't needed either
    assert missing(address="0x76", rules=[{"mode": "b"}]) == []


def test_a_list_can_be_empty_until_the_device_is_activated():
    model = tools.build_model("shown", SHOWN)
    # A new device starts with empty lists, whatever min_items says
    stored = tools.to_stored(tools.validate(model, {"interface": "ftdi", "port": "x"}))
    assert stored["sensors"] == []
    assert tools.missing_required(SHOWN, stored) == ["sensors"]
    stored["sensors"] = [{"measurement": M1}]
    assert tools.missing_required(SHOWN, stored) == ["sensors"]
    stored["sensors"] = [{"measurement": M1}, {"measurement": M2}]
    assert tools.missing_required(SHOWN, stored) == []


def test_steps():
    options = [
        {"id": "even", "type": "integer", "label": "Even", "step": 2},
        {"id": "fine", "type": "number", "label": "Fine", "step": 0.1},
    ]
    assert tools.check_options(options, "options") == []
    model = tools.build_model("steps", options)
    assert tools.validate(model, {"even": 4, "fine": 0.25}).even == 4
    with pytest.raises(InvalidOptions, match="even"):
        tools.validate(model, {"even": 3})


def test_an_option_behind_a_hidden_option_is_hidden_too():
    options = [
        {"id": "mode", "type": "select", "label": "Mode", "choices": ["a", "b"], "default": "a"},
        {"id": "only_b", "type": "text", "label": "Only b", "show_if": {"option": "mode", "equals": "b"}},
        {"id": "deeper", "type": "text", "label": "Deeper", "required": True,
         "show_if": {"option": "only_b", "equals": "x"}},
        {"id": "first", "type": "text", "label": "First", "required": True,
         "show_if": {"option": "second", "equals": "x"}},
        {"id": "second", "type": "text", "label": "Second", "show_if": {"option": "first", "equals": "x"}},
    ]  # fmt: skip
    assert tools.check_options(options, "options") == []
    # only_b still holds "x" from when the mode was b, but it's hidden now, and so is what hangs on it
    assert tools.missing_required(options, {"mode": "a", "only_b": "x"}) == []
    assert tools.missing_required(options, {"mode": "b", "only_b": "x"}) == ["deeper"]
    assert tools.missing_required(options, {"mode": "b", "only_b": "y"}) == []
    # Two options that each wait for the other are never shown, so never needed
    assert tools.missing_required(options, {"mode": "a", "first": "x", "second": "x"}) == []


@pytest.mark.parametrize("typed", ["0026-03-01", "1899-12-31", "2201-01-01"])
def test_a_date_in_a_year_nobody_means_is_refused(typed):
    model = tools.build_model("options", [{"id": "on", "type": "date", "label": "On"}])
    with pytest.raises(tools.InvalidOptions, match="from 1900 to 2200"):
        tools.validate(model, {"on": typed})
    assert tools.to_stored(tools.validate(model, {"on": "2026-03-01"})) == {"on": "2026-03-01"}


def test_the_commands_that_say_something_to_a_device():
    pid = Registry.with_builtin().find("function", "pid")
    method = {"method": "3e5b2a52-7b0c-4c55-9d5e-6a1f0c2b9e11"}

    def offered(**options):
        return {command["id"] for command in commands.offered(pid, options)}

    by_number = {"set_setpoint", "change_setpoint"}
    always = {"choose_method", "hold", "pause", "resume", "convert", "by_hand"}
    assert offered(setpoint_source="number") == always | by_number
    assert offered(setpoint_source="schedule", setpoint_method=method) == always | {"start_over"}
    # A program is begun where it runs
    by_run = {"setpoint_program": method, "setpoint_run": {"device": method["method"]}}
    assert offered(setpoint_source="program", **by_run) == always
    # One that was chosen before counts for nothing while it isn't followed
    assert offered(setpoint_source="number", setpoint_method=method) == always | by_number
    # With a set time there's more of it to give, and it can begin again
    assert offered(setpoint_source="number", lasts="for") == always | by_number | {"more_time", "start_time_over"}
    assert offered(setpoint_source="schedule", setpoint_method=method, lasts="for") == always | {"start_over"}
    assert commands.offered(None, {}) == []


def test_an_option_for_some_types_of_channel():
    options = [
        {"id": "fan", "type": "channel", "label": "Fan"},
        {"id": "least", "type": "number", "label": "At least", "show_if": {"option": "fan", "types": ["pwm"]}},
    ]
    assert tools.check_options(options, "options") == []
    # Without a channel there's no type
    assert tools.shown_options(options, {}) == {"fan"}
    assert tools.shown_options(options, {"fan": {"channel": "x"}}) == {"fan", "least"}
    assert (
        "can't be required" in tools.check_options([options[0], options[1] | {"required": True}], "options")[0].message
    )
    for wrong in ({"option": "fan", "types": []}, {"option": "fan", "types": ["pwm"], "equals": 1}):
        assert (
            "with 'types' is"
            in tools.check_options([options[0], options[1] | {"show_if": wrong}], "options")[0].message
        )
    text = options[0] | {"type": "text"}
    assert "with 'types' is" in tools.check_options([text, options[1]], "options")[0].message


def test_a_color_is_what_a_browsers_color_field_sends():
    options = [{"id": "color", "type": "color", "label": "Color", "default": "#257de0"}]
    assert tools.check_options(options, "options") == []
    model = tools.build_model("Colors", options)
    assert model().color == "#257de0" and model(color="#FF00aa").color == "#FF00aa"
    for wrong in ("red", "#fff", "#257de0;x", "#257de0\n", "#25 de0", ""):
        with pytest.raises(ValidationError):
            model(color=wrong)
