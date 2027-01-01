"""Making a Blueprint from what there is: what's in the file, what isn't, and that it sets up the same again."""

import pytest

from mycodo.registry import Registry
from mycodo.registry.blueprints import ADDRESS, EQUIPMENT, Blueprints, read
from mycodo.services import DashboardService, DeviceService, MethodService, NotFound, ServiceError
from mycodo.services.making import BlueprintMaker
from mycodo.services.setups import SetupService

from .test_changing import measured, switched
from .test_setups import boards, devices  # noqa: F401

KEY = f"NNSXS.{'A' * 40}.{'B' * 52}"
SECRET, CODE = "k3y-that-stays-here", "print('mine')"


@pytest.fixture
def maker(database, registry, devices, boards):  # noqa: F811
    return BlueprintMaker(registry, devices, boards, MethodService(database, registry))


@pytest.fixture
def there(devices, boards):  # noqa: F811
    """A tent: a sensor, relays, a Function with an Action, and a dashboard."""
    probe = devices.add(
        "input",
        "test_sensor",
        name="Tent probe",
        options={"city": "Lier", "api_key": SECRET, "offset": 1.5, "i2c": {"bus": 1, "address": "0x77"}},
    )
    probe = devices.update(probe.id, period=45)
    relays = devices.add("output", "test_relays", name="Tent relays")
    devices.update_channel(relays.channels[0].id, name="Lamp", options={"startup": "on"}, settings={"max_on": 90.0,
                                                                                    "after_max_on": 30.0})  # fmt: skip
    control = devices.add(
        "function",
        "test_regulator",
        name="Tent control",
        options={
            "measurement": measured(probe, 0),
            "setpoint": 24,
            "raise_output": switched(relays),
            "also_watch": [measured(probe, 0), measured(probe, 1)],
            "target": {"device": relays.id},
            "code": CODE,
            "conditions": [{"measurement": measured(probe, 1), "above": 60}],
        },
        edit_code=True,
    )
    bell = devices.add(
        "action", "test_switch", name="Bell", parent_id=control.id, options={"channel": switched(relays)}
    )
    board = boards.add("Tent")
    boards.add_widget(board.id, "gauge", "Warm", {"measurement": measured(probe, 0)}, (0, 0, 12, 6))
    boards.add_widget(board.id, "output", "Lamp", {"channel": switched(relays)}, (12, 0, 12, 6))
    boards.add_widget(
        board.id, "graph", "", {"lines": [{"measurement": measured(probe, 1), "name": "Damp"}]}, (0, 6, 24, 10)
    )
    return {"probe": probe, "relays": relays, "control": control, "bell": bell, "board": board}


def made_of(made):
    return read(made.text, "made.py").declaration


def ids(there, *names):
    return [there[name].id for name in names]


def test_asking_for_the_hardware(maker, there):
    made = maker.make(
        name="My tent!",
        description="A tent that stays warm.",
        author="Someone",
        devices=ids(there, "probe", "relays", "control"),
        asked=ids(there, "probe", "relays"),
        dashboards=ids(there, "board"),
    )
    found = made_of(made)
    assert (found["id"], found["name"], found["version"], found["author"]) == ("my_tent", "My tent!", "1.0", "Someone")
    assert {(one["type"], one["label"]) for one in found["questions"]} == {
        ("measurement", "Tent probe, Temperature"),
        ("measurement", "Tent probe, Air humidity"),
        ("channel", "Tent relays, Lamp"),
    }
    assert all(one["required"] for one in found["questions"])
    control, bell = found["add"]
    assert {one["id"] for one in found["questions"]} == {
        "tent_probe_temperature", "tent_relays_lamp", "tent_probe_air_humidity",
    }  # fmt: skip
    named = {one["label"]: {"answer": one["id"]} for one in found["questions"]}
    assert control["options"] == {
        "measurement": named["Tent probe, Temperature"],
        "setpoint": 24,
        "raise_output": named["Tent relays, Lamp"],
        "also_watch": [named["Tent probe, Temperature"], named["Tent probe, Air humidity"]],
        "conditions": [{"measurement": named["Tent probe, Air humidity"], "above": 60}],
    }
    assert bell == {
        "as": "bell", "action": "test_switch", "name": "Bell", "in": "tent_control",
        "options": {"channel": named["Tent relays, Lamp"]},
    }  # fmt: skip
    first, second = found["dashboard"]["rows"]
    assert (first["height"], [one["kind"] for one in first["widgets"]]) == (6, ["gauge", "output"])
    assert second["widgets"][0]["options"]["lines"] == [
        {"measurement": named["Tent probe, Air humidity"], "name": "Damp"}
    ]
    # What was left out is said, and what isn't somebody's own isn't
    assert set(made.left_out) == {"Tent control: Target", "Tent control: Code"}
    assert {"Tent control", "Bell", "Warm", "Damp"} <= set(made.typed) and "Tent" not in made.typed


def test_adding_the_same_devices(maker, there):
    made = maker.make(
        name="Tent",
        description="All of it.",
        devices=ids(there, "probe", "relays", "control"),
        asked=[],
        dashboards=ids(there, "board"),
    )
    found = made_of(made)
    assert "questions" not in found
    probe, relays, control, bell = found["add"]
    assert probe == {
        "as": "tent_probe", "input": "test_sensor", "name": "Tent probe", "period": 45,
        "options": {"offset": 1.5, "city": "Lier"},
    }  # fmt: skip
    assert relays["channels"] == {
        0: {"name": "Lamp", "options": {"startup": "on"}, "settings": {"max_on": 90, "after_max_on": 30}},
    }
    assert control["options"]["raise_output"] == {"channel": "tent_relays.0"}
    assert control["options"]["target"] == {"device": "tent_relays"}
    assert control["options"]["also_watch"] == [{"measurement": "tent_probe.0"}, {"measurement": "tent_probe.1"}]
    # Neither the key nor the code, nor where the sensor is connected
    assert SECRET not in made.text and "mine" not in made.text and "0x77" not in made.text
    assert "Tent probe: API key" in made.left_out and any("i2c" in one.lower() for one in made.left_out)


def test_it_sets_up_the_same_again(maker, there, database, registry, devices, boards):  # noqa: F811
    made = maker.make(
        name="Tent", description="All of it.", devices=ids(there, "probe", "relays", "control"), asked=[],
        dashboards=ids(there, "board"),
    )  # fmt: skip
    blueprints = Blueprints()
    blueprints._add(read(made.text, "it.py"), "it.py")
    setups = SetupService(database, registry, blueprints, devices, boards)
    started = setups.begin("tent")
    for name in ("tent_probe", "tent_relays", "tent_control"):
        setups.answer(started.id, devices={name: {"take": "add"}})
    done = setups.add(started.id)
    again = setups.there(done)
    assert set(again) == {"tent_probe", "tent_relays", "tent_control", "bell"}
    control = again["tent_control"]
    assert control.options["measurement"] == measured(again["tent_probe"], 0)
    assert control.options["raise_output"] == switched(again["tent_relays"]) == again["bell"].options["channel"]
    assert control.options["code"] == "x" and control.options["setpoint"] == 24
    assert again["tent_probe"].period == 45 and again["tent_probe"].saved_secrets == ()
    lamp = again["tent_relays"].channels[0]
    assert (lamp.name, lamp.options["startup"], lamp.settings["max_on"]) == ("Lamp", "on", 90)
    (board,) = setups.dashboards_of(done)
    places = [(one.kind, one.x, one.y, one.width, one.height) for one in boards.get(board.id).widgets]
    assert places == [("gauge", 0, 0, 12, 6), ("output", 12, 0, 12, 6), ("graph", 0, 6, 24, 10)]
    # And it's made into the same file again
    second = maker.make(
        name="Tent", description="All of it.", asked=[], dashboards=[board.id],
        devices=[again[name].id for name in ("tent_probe", "tent_relays", "tent_control")],
    )  # fmt: skip
    assert second.text == made.text


def test_what_uses_something_that_wasnt_chosen(maker, there):
    made = maker.make(name="Only the control", description="It.", devices=ids(there, "control"), asked=[])
    found = made_of(made)
    assert [one["type"] for one in found["questions"]] == ["measurement", "channel", "measurement"]
    assert "Tent control: Target" in made.left_out


def test_widgets_that_show_nothing_of_it(maker, there, boards):  # noqa: F811
    boards.add_widget(
        there["board"].id, "device", "Its state", {"device": {"device": there["control"].id}}, (0, 16, 5, 4)
    )
    boards.add_widget(there["board"].id, "text", "Note", {"text": "Mail me@example.com"}, (7, 16, 5, 4))
    boards.add_widget(there["board"].id, "text", "Hello", {"text": "Water it on Sunday"}, (12, 16, 5, 4))
    made = maker.make(name="Board", description="It.", dashboards=ids(there, "board"))
    found = made_of(made)
    widgets = found["dashboard"]["widgets"]
    assert [one["place"] for one in widgets][-1] == [12, 16, 5, 4]
    assert "Its state on Tent" in made.left_out and "me@example.com" not in made.text
    assert "Water it on Sunday" in made.typed


def test_several_dashboards_are_parts(maker, there, boards):  # noqa: F811
    other = boards.add("Tent")
    boards.add_widget(other.id, "gauge", "", {"measurement": measured(there["probe"], 0)}, (0, 0, 8, 6))
    empty = boards.add("Nothing")
    made = maker.make(
        name="Two", description="It.", devices=ids(there, "probe"), asked=[],
        dashboards=[there["board"].id, other.id, empty.id],
    )  # fmt: skip
    parts = made_of(made)["parts"]
    assert [(one["id"], one["name"]) for one in parts] == [("tent", "Tent"), ("tent_2", "Tent")]


def test_nothing_that_can_be_made(maker, there):
    for more, said in (
        ({}, "Choose what's to be in it"),
        ({"devices": ids(there, "probe"), "asked": ids(there, "probe")}, "Nothing is left"),
        ({"devices": ids(there, "probe"), "name": " "}, "needs a name"),
    ):
        with pytest.raises(ServiceError, match=said):
            maker.make(**{"name": "It", "description": "It.", **more})
    with pytest.raises(NotFound):
        maker.make(name="It", description="It.", devices=["gone"])


@pytest.mark.parametrize(
    "text",
    ["192.168.0.5", "at 2001:db8::5", "fe80::1", "2001:db8:0:0:0:0:0:5", "50:C7:BF:00:00:01", "50-c7-bf-00-00-01",
     "someone@example.com"],
)  # fmt: skip
def test_what_is_an_address(text):
    assert ADDRESS.search(text)


@pytest.mark.parametrize("text", ["12:30:00", "values[::2]", "values[0::2]", "a::b", "home/tent/1.2.3", "2026-12-30"])
def test_what_isnt_one(text):
    assert not ADDRESS.search(text)


def test_whats_somebodys_own_stays_out(database, tmp_path):
    """Names of computers and accounts look like any text, so the modules say which options those are."""
    registry = Registry.with_builtin()
    devices = DeviceService(database, registry, sys=tmp_path / "sys")  # noqa: F811
    own = {"host": "heater.my-home.lan", "username": "someone"}
    one = devices.add("output", "mqtt_on_off", name="Heater",
                      options=own | {"client_id": "my-client", "topic": "heater/set"})  # fmt: skip
    other = devices.add("input", "ttn_storage", name="Node", options={
        "application": "my-application", "device": "my-node", "key": KEY,
        "values": [{"path": "temperature", "kind": "temperature", "unit": "celsius"}]})  # fmt: skip
    devices.update(other.id, start_offset=5)
    maker = BlueprintMaker(registry, devices, DashboardService(database, registry), MethodService(database, registry))
    made = maker.make(name="Mine", description="Mine.", devices=[one.id, other.id], asked=[])
    for text in (*own.values(), "my-client", "my-application", "my-node", KEY):
        assert text not in made.text and text not in made.typed, text
    assert "heater/set" in made.text
    assert {"Heater: Broker", "Heater: Username", "Heater: Client ID", "Node: Application ID", "Node: API key",
            "When Node begins to measure"} <= set(made.left_out)  # fmt: skip


def test_each_module_with_a_login_says_whats_somebodys_own():
    """An option of a new module that's called like one of these is looked at here."""
    for module in Registry.with_builtin().all():
        for option in module.options:
            if option["id"] in {"host", "username", "user", "client_id", "account", "email", "url"}:
                assert option.get("private"), f"{module.id}: {option['id']}"


def test_the_unit_something_is_shown_in_is_said(maker, there, devices):  # noqa: F811
    devices.update_measurement(measured(there["probe"], 0)["measurement"], display_unit="fahrenheit")
    made = maker.make(name="Tent", description="It.", devices=ids(there, "probe"), asked=[])
    assert "The unit that Temperature of Tent probe is shown in" in made.left_out


def test_names_that_arent_ids(maker, devices):  # noqa: F811
    for name in ("Größe 1", "Größe 1", "温度", "9 lives"):
        devices.add("input", "test_sensor", name=name, options={"city": 'A "quoted" \\ one'})
    made = maker.make(name="温度", description="Ünï.", devices=[one.id for one in devices.all()], asked=[])
    found = made_of(made)
    assert len({one["as"] for one in found["add"]}) == 4 and found["id"].isascii()
    assert {one["name"] for one in found["add"]} == {"Größe 1", "温度", "9 lives"}
    assert found["add"][0]["options"]["city"] == 'A "quoted" \\ one'


@pytest.mark.parametrize("blueprint", [one.id for one in Blueprints.with_builtin().all()])
def test_what_a_blueprint_of_mycodo_adds_can_be_saved_as_one(database, tmp_path, blueprint):
    registry = Registry.with_builtin()
    devices = DeviceService(database, registry, sys=tmp_path / "sys")  # noqa: F811
    boards = DashboardService(database, registry)  # noqa: F811
    setups = SetupService(database, registry, Blueprints.with_builtin(), devices, boards)
    started = setups.begin(blueprint)
    for question in setups.look(started.id).questions:
        if question["type"] in EQUIPMENT and question.get("required"):
            kind = "htu21d" if question["type"] == "measurement" else "gpio_on_off"
            new = next(one for one in setups.offered(question) if one.module == kind)
            setups.answer(started.id, answers={question["id"]: {"new": kind, "channel": new.channel}})
    done = setups.add(started.id)
    maker = BlueprintMaker(registry, devices, boards, MethodService(database, registry))
    made = maker.make(
        name="Again",
        description="It.",
        devices=[one.id for one in devices.all() if one.parent_id is None],
        dashboards=[one.id for one in setups.dashboards_of(done)],
    )
    again = read(made.text, "again.py")
    # Also what's its own on a phone
    was, now = (
        [dict(one.phone) for row in found.parts[0].rows for one in row.widgets if one.phone]
        for found in (setups.blueprint(blueprint), again)
    )
    assert now == was
    assert len(again.parts[0].widgets) == len(boards.get(setups.dashboards_of(done)[0].id).widgets)
