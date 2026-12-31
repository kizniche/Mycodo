"""Changing the hardware of what was set up with a Blueprint, in one place. And what else a file can say of what it
adds: channels, measurements, places, and one sensor for two questions."""

import uuid

import pytest

from mycodo.registry import Registry
from mycodo.registry.blueprints import Blueprints
from mycodo.services import DashboardService, DeviceService, NotFound, ServiceError
from mycodo.services.devices import state_of
from mycodo.services.setups import CantAdd, SetupService

from .test_setups import (  # noqa: F401
    NEW_HEATER,
    NEW_PROBE,
    boards,
    devices,
    make,
    setups,
)

CLIMATE = {
    "id": "climate",
    "name": "Climate",
    "version": "1.0",
    "description": "For the tests.",
    "questions": [
        {"id": "warm", "type": "measurement", "label": "Temperature", "kinds": ["temperature"], "required": True},
        {"id": "damp", "type": "measurement", "label": "Humidity", "kinds": ["humidity"]},
        {"id": "heater", "type": "channel", "label": "Heater", "types": ["on_off"], "required": True},
        {"id": "target", "type": "measurement_value", "label": "Keep it at", "of": "warm", "default": 21},
    ],
    "add": [
        {
            "as": "spare",
            "output": "test_relays",
            "name": "Spare",
            "channels": {0: {"name": "Pump", "options": {"startup": "on"}, "settings": {"max_on": 60,
                                                                                      "after_max_on": 30}}},
            "measurements": {0: {"name": "Ran for", "enabled": False}},
        },
        {
            "as": "control",
            "function": "test_regulator",
            "name": "Control",
            "options": {
                "measurement": {"answer": "warm"},
                "setpoint": {"answer": "target"},
                "raise_output": {"answer": "heater"},
                "also_watch": [{"answer": "warm"}, {"answer": "damp"}],
                "conditions": [{"measurement": {"state": "heater"}, "above": 0}],
            },
        },
        {"as": "bell", "action": "test_switch", "in": "control", "options": {"channel": {"answer": "heater"}}},
    ],
    "dashboard": {
        "widgets": [
            {"kind": "gauge", "place": [0, 0, 8, 6], "options": {"measurement": {"answer": "warm"}}},
            {"kind": "gauge", "place": [8, 0, 8, 6], "options": {"measurement": {"answer": "damp"}}},
            {"kind": "measurement", "place": [0, 6, 8, 4],
             "options": {"values": [{"measurement": {"answer": "damp"}}]}},
            {"kind": "output", "place": [4, 10, 8, 6], "options": {"channel": {"answer": "heater"}}},
        ],
    },
}  # fmt: skip
CITY = {"options": {"city": "Lier"}}


@pytest.fixture
def climate(make):  # noqa: F811
    """A service, and what was set up with new devices for each question."""
    setups = make(CLIMATE)  # noqa: F811
    started = setups.begin("climate")
    answers = {"warm": NEW_PROBE, "damp": {"with": "warm", "channel": 1}, "heater": NEW_HEATER, "target": 24}
    setups.answer(started.id, answers=answers, devices={"warm": CITY})
    return setups, setups.add(started.id)


def measured(device, channel):
    return {"measurement": next(one.id for one in device.measurements if one.channel == channel)}


def switched(device, channel=0):
    return {"channel": device.channels[channel].id}


def test_what_a_file_sets_of_channels_and_measurements(climate):
    setups, info = climate  # noqa: F811
    spare = setups.there(info)["spare"]
    pump = spare.channels[0]
    assert (pump.name, pump.options, pump.settings["max_on"]) == ("Pump", {"startup": "on"}, 60)
    assert spare.channels[1].name == "" and spare.channels[1].options == {"startup": "off"}
    ran = next(one for one in spare.measurements if one.kind == "duration_time")
    assert (ran.name, ran.enabled) == ("Ran for", False)
    # Not what records the state of the same channel
    assert state_of(spare, pump).name == ""


def test_one_new_sensor_answers_two_questions(climate, devices):  # noqa: F811
    setups, info = climate  # noqa: F811
    there = setups.there(info)
    assert [one.name for one in devices.all("input")] == ["Test sensor"]
    probe, control = there["warm"], there["control"]
    assert control.options["also_watch"] == [measured(probe, 0), measured(probe, 1)]
    # A question's own unit goes along: it's as it was typed
    assert control.options["setpoint"] == 24
    kept = {str(one.question["id"]): one for one in setups.equipment(info)}
    assert kept["damp"].value == measured(probe, 1) and kept["damp"].device.id == probe.id
    assert set(kept) == {"warm", "damp", "heater"}


def test_an_answer_that_goes_with_another_one_that_was_changed(make, devices):  # noqa: F811
    setups = make(CLIMATE)  # noqa: F811
    started = setups.begin("climate")
    other = devices.add("input", "test_sensor", options={"city": "Aalst"})
    setups.answer(
        started.id,
        answers={"warm": NEW_PROBE, "damp": {"with": "warm", "channel": 1}, "heater": NEW_HEATER},
        devices={"warm": CITY},
    )
    assert setups.look(started.id).problems == {}
    setups.answer(started.id, answers={"warm": measured(other, 0)})
    assert "chosen differently" in setups.look(started.id).errors["damp"]
    setups.answer(started.id, answers={"warm": NEW_PROBE, "damp": {"with": "warm", "channel": 7}})
    assert "damp" in setups.look(started.id).errors


def test_the_state_of_an_output_that_was_asked_for(climate):
    setups, info = climate  # noqa: F811
    there = setups.there(info)
    heater = there["heater"]
    (condition,) = there["control"].options["conditions"]
    assert condition["measurement"] == {"measurement": state_of(heater, heater.channels[0]).id}


def test_widgets_that_have_a_place(make, boards):  # noqa: F811
    setups = make(CLIMATE)  # noqa: F811
    started = setups.begin("climate")
    setups.answer(started.id, answers={"warm": NEW_PROBE, "heater": NEW_HEATER}, devices={"warm": CITY})
    (board,) = setups.dashboards_of(setups.add(started.id))
    # Nothing is said of the humidity: what's left stays where it is, and an empty row goes
    assert [(one.kind, one.x, one.y, one.width, one.height) for one in boards.get(board.id).widgets] == [
        ("gauge", 0, 0, 8, 6),
        ("output", 4, 6, 8, 6),
    ]


def test_another_sensor_is_used_everywhere(climate, devices, boards):  # noqa: F811
    setups, info = climate  # noqa: F811
    before = setups.there(info)["warm"]
    alone = devices.add("function", "test_regulator", options={"measurement": measured(before, 0)}, name="Alone")
    changing = setups.begin_swap(info.id, "warm")
    assert changing.changing == "warm" and setups.look(info.id).errors == {"warm": "This needs an answer"}
    setups.answer(info.id, answers={"warm": NEW_PROBE}, devices={"warm": CITY | {"name": "Better one"}})
    plan = setups.look(info.id)
    assert plan.problems == {} and [one.name for one in plan.devices] == ["warm"] and plan.dashboards == []
    assert {use.owner_name for use in plan.swap.uses} >= {"Control"}
    assert {use.owner_name for use in plan.swap.others} >= {"Alone"} and not plan.swap.can_go
    # Looking changes nothing
    assert setups.there(info)["control"].options["measurement"] == measured(before, 0)
    done, changed = setups.add_or_swap(info.id)
    new = next(one for one in devices.all("input") if one.name == "Better one")
    control = setups.there(done)["control"]
    assert control.options["measurement"] == measured(new, 0) and changed == [control.id]
    # Only what was asked: the humidity stays with the one before
    assert control.options["also_watch"] == [measured(new, 0), measured(before, 1)]
    (board,) = setups.dashboards_of(done)
    shown = [one.options.get("measurement") for one in boards.get(board.id).widgets if one.kind == "gauge"]
    assert shown == [measured(new, 0), measured(before, 1)]
    assert devices.get(alone.id).options["measurement"] == measured(before, 0)
    assert done.draft is None and not new.enabled
    kept = {str(one.question["id"]): one.device.id for one in setups.equipment(done)}
    assert kept["warm"] == new.id and kept["damp"] == before.id
    # Both are of the setup, and go with it
    assert {before.id, new.id} <= {one.id for one in setups.added(done)}


def test_another_output_with_its_state_and_the_one_before_is_deleted(climate, devices, boards):  # noqa: F811
    setups, info = climate  # noqa: F811
    before = setups.there(info)["heater"]
    plug = devices.add("output", "test_relays", name="Plug")
    setups.begin_swap(info.id, "heater")
    setups.answer(info.id, answers={"heater": switched(plug)}, goes=True)
    plan = setups.look(info.id)
    assert plan.swap.can_go and plan.swap.goes and plan.problems == {} and plan.devices == []
    done, changed = setups.add_or_swap(info.id)
    there = setups.there(done)
    control, bell = there["control"], there["bell"]
    assert control.options["raise_output"] == switched(plug) == bell.options["channel"]
    assert control.options["conditions"][0]["measurement"] == {"measurement": state_of(plug, plug.channels[0]).id}
    with pytest.raises(NotFound):
        devices.get(before.id)
    # What used it is told of first, and it last
    assert changed[-1] == before.id and set(changed) == {control.id, bell.id, before.id}
    (board,) = setups.dashboards_of(done)
    assert [one.options["channel"] for one in boards.get(board.id).widgets if one.kind == "output"] == [switched(plug)]
    # It was there before, so it stays when the setup is taken away
    gone = setups.remove(done.id)
    assert plug.id not in {one.id for one in gone.devices} and devices.get(plug.id).name == "Plug"


def test_what_doesnt_fit_isnt_taken(climate, devices):  # noqa: F811
    setups, info = climate  # noqa: F811
    there = setups.there(info)
    setups.begin_swap(info.id, "warm")
    for answer, said in (
        (measured(there["warm"], 0), "the one it uses now"),
        (measured(there["warm"], 1), "has to measure temperature"),
        ({"measurement": str(uuid.uuid4())}, "isn't there any more"),
    ):
        setups.answer(info.id, answers={"warm": answer})
        assert said in setups.look(info.id).errors["warm"]
        with pytest.raises(CantAdd):
            setups.add(info.id)
    setups.forget(info.id)
    setups.begin_swap(info.id, "heater")
    setups.answer(info.id, answers={"heater": switched(there["spare"], 1)})
    assert "a channel of the type on_off" in setups.look(info.id).errors["heater"]
    # And nothing has changed
    assert setups.there(info)["control"].options == there["control"].options


def test_one_change_at_a_time_and_only_of_what_is_there(climate):
    setups, info = climate  # noqa: F811
    with pytest.raises(NotFound):
        setups.begin_swap(info.id, "target")
    setups.begin_swap(info.id, "warm")
    assert setups.begin_swap(info.id, "warm").changing == "warm"
    with pytest.raises(ServiceError, match="isn't finished"):
        setups.begin_swap(info.id, "heater")
    setups.forget(info.id)
    assert setups.get(info.id).draft is None and setups.get(info.id).added_at is not None


def test_hardware_that_was_deleted_gets_another(climate, devices):  # noqa: F811
    setups, info = climate  # noqa: F811
    devices.delete(setups.there(info)["heater"].id, clear_uses=True)
    assert setups.there(info)["control"].options["raise_output"] is None
    held = next(one for one in setups.equipment(setups.get(info.id)) if one.question["id"] == "heater")
    assert held.device is None
    plug = devices.add("output", "test_relays", name="Plug")
    setups.begin_swap(info.id, "heater")
    setups.answer(info.id, answers={"heater": switched(plug)})
    plan = setups.look(info.id)
    assert plan.problems == {} and {use.owner_name for use in plan.swap.uses} == {"Control", "Test switch"}
    done, _ = setups.add_or_swap(info.id)
    there = setups.there(done)
    assert there["control"].options["raise_output"] == switched(plug) == there["bell"].options["channel"]


@pytest.mark.parametrize("direction", ["raise", "lower", "both"])
@pytest.mark.parametrize("how", ["thermostat", "pid"])
def test_keeping_a_temperature(database, tmp_path, direction, how):
    registry = Registry.with_builtin()
    devices = DeviceService(database, registry, sys=tmp_path / "sys")  # noqa: F811
    boards = DashboardService(database, registry)  # noqa: F811
    setups = SetupService(database, registry, Blueprints.with_builtin(), devices, boards)  # noqa: F811
    started = setups.begin("keep_temperature")
    new = {"new": "htu21d", "channel": 0}
    answers = {"probe": new, "direction": direction, "how": how, "target": 24, "apart": 0.3}
    if direction != "lower":
        answers["heater"] = {"new": "gpio_on_off", "channel": 0}
    if direction != "raise":
        answers["cooler"] = {"new": "gpio_pwm", "channel": 0}
    setups.answer(started.id, answers=answers)
    assert setups.look(started.id).problems == {}
    done = setups.add(started.id)
    there = setups.there(done)
    control = there[how]
    assert ("pid" in there) != ("thermostat" in there)
    assert (control.options["setpoint"], control.options["direction"]) == (24, direction)
    if how == "thermostat":
        assert (control.options["below"], control.options["above"]) == (0.3, 0.3)
    for option, question in (("raise_output", "heater"), ("lower_output", "cooler")):
        wanted = switched(there[question]) if question in answers else None
        assert control.options[option] == wanted
    (board,) = setups.dashboards_of(done)
    widgets = boards.get(board.id).widgets
    assert sorted(one.kind for one in widgets) == sorted(
        ["gauge", "pid", "graph"] + ["output"] * (2 if direction == "both" else 1)
    )
    graph = next(one for one in widgets if one.kind == "graph")
    assert [one["name"] for one in graph.options["lines"]] == [
        "Temperature",
        "Setpoint",
        *(["Heating"] if direction != "lower" else []),
        *(["Cooling"] if direction != "raise" else []),
    ]
