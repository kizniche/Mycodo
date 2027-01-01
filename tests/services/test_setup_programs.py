"""Blueprints that add programs and schedules, with steps that are there or not by what was answered."""

import copy

import pytest

from mycodo.db.models import DeviceKind
from mycodo.module.loading import ModuleLoadError
from mycodo.registry import Registry
from mycodo.registry.blueprints import Blueprints, read
from mycodo.services import DashboardService, DeviceService, MethodService
from mycodo.services.making import BlueprintMaker
from mycodo.services.setups import CantAdd, SetupService

DRYING = {
    "id": "drying",
    "name": "Drying",
    "version": "1.0",
    "description": "Dries herbs in two steps.",
    "questions": [
        {"id": "heater", "type": "channel", "label": "Heater", "types": ["on_off"], "required": True},
        {"id": "fan", "type": "channel", "label": "Fan", "types": ["on_off"]},
        {"id": "warm", "type": "number", "label": "Warm", "default": 35},
        {"id": "more", "type": "number", "label": "How much warmer at the end", "default": 5},
        {"id": "lasts", "type": "duration", "label": "How long", "default": 7200},
    ],
    "add": [
        {
            "as": "runs",
            "function": "run_program",
            "name": "Runs it",
            "options": {"program": {"method": "herbs"}},
        },
        {
            "as": "airs",
            "function": "follow",
            "name": "Fan by the program",
            "options": {
                "method": {"method": "herbs"},
                "value": "fan",
                "run": {"device": "runs"},
                "output": {"answer": "fan"},
            },
        },
        {
            "as": "herbs",
            "method": "program",
            "name": "Herbs",
            "about": "Gentle first, then warmer.",
            "options": {
                "kind": "temperature",
                "others": [
                    {"id": "fan", "name": "Fan", "on_off": True, "if": {"answer": "fan", "given": True}},
                    {"id": "lamp", "name": "Lamp", "on_off": True},
                ],
            },
            "steps": [
                {
                    "name": "Fill it",
                    "value": None,
                    "tasks": [
                        {"text": "Put the herbs in", "waits": True},
                        {"text": "Open the flap", "waits": True, "if": {"answer": "fan", "given": False}},
                    ],
                },
                {
                    "name": "Gentle",
                    "length": {"answer": "lasts"},
                    "value": {"answer": "warm"},
                    "others": {"fan": True, "lamp": True},
                },
                {
                    "name": "Air it",
                    "if": [{"answer": "fan", "given": True}, {"answer": "lasts", "equals": 7200}],
                    "length": 600,
                    "value": None,
                    "others": {"fan": True},
                },
                {"name": "Warmer", "length": 1800, "value": {"sum": [{"answer": "warm"}, {"answer": "more"}]}},
            ],
        },
    ],
}


@pytest.fixture
def builtin():
    return Registry.with_builtin()


@pytest.fixture
def devices(database, builtin):
    return DeviceService(database, builtin)


@pytest.fixture
def boards(database, builtin):
    return DashboardService(database, builtin)


@pytest.fixture
def methods(database, builtin):
    return MethodService(database, builtin)


@pytest.fixture
def make(database, builtin, devices, boards, methods):
    def made(blueprint=DRYING):
        blueprints = Blueprints()
        blueprints._add(read(f"BLUEPRINT = {blueprint!r}", "it.py"), "it.py")
        return SetupService(database, builtin, blueprints, devices, boards, methods)

    return made


@pytest.fixture
def heater(devices):
    return {"channel": devices.add(DeviceKind.OUTPUT, "linked_outputs", name="Heater").channels[0].id}


@pytest.fixture
def fan(devices):
    return {"channel": devices.add(DeviceKind.OUTPUT, "linked_outputs", name="Fan").channels[0].id}


def begun(setups, blueprint="drying", **answers):
    return setups.answer(setups.begin(blueprint).id, answers=answers)


def steps(method):
    return [row.options["name"] for row in method.rows]


def problems(changes):
    with pytest.raises(ModuleLoadError) as wrong:
        read(f"BLUEPRINT = {changes!r}", "it.py")
    return [str(one) for one in wrong.value.problems]


def test_a_blueprint_adds_a_program_and_what_goes_by_it(make, devices, methods, heater, fan):
    setups = make()
    info = setups.add(begun(setups, heater=heater, fan=fan, warm=30).id)
    there, program = setups.there(info), setups.methods_of(info)["herbs"]
    assert program.name == "Drying: Herbs" and program.type == "program" and not program.fault
    assert steps(program) == ["Fill it", "Gentle", "Air it", "Warmer"]
    _, gentle, air, warmer = (row.options for row in program.rows)
    assert (gentle["value"], gentle["length"], gentle["others"]) == (30, 7200, {"fan": True, "lamp": True})
    assert warmer["value"] == 35 and air["others"] == {"fan": True}
    assert there["runs"].options["program"] == {"method": program.id}
    assert there["airs"].options["method"] == {"method": program.id}
    assert methods.used_by(program.id)


def test_what_isnt_there_goes_out_of_the_program(make, devices, heater):
    setups = make()
    plan = setups.look(begun(setups, heater=heater).id)
    assert plan.device("airs").take == "leave_out"
    info = setups.add(plan_id(setups))
    program = setups.methods_of(info)["herbs"]
    assert steps(program) == ["Fill it", "Gentle", "Warmer"]
    assert [one["id"] for one in program.settings["others"]] == ["lamp"]
    assert program.rows[1].options["others"] == {"lamp": True}
    # And what's to do by hand then is
    assert [task["text"] for task in program.rows[0].options["tasks"]] == ["Put the herbs in", "Open the flap"]


def plan_id(setups):
    return setups.all()[0].id


def test_a_look_adds_no_program_but_shows_it(make, methods, heater, fan):
    setups = make()
    plan = setups.look(begun(setups, heater=heater, fan=fan).id)
    (planned,) = plan.methods
    assert planned.about == "Gentle first, then warmer." and steps(planned.method)[1] == "Gentle"
    assert methods.all() == [] and not plan.problems


def test_a_program_that_cant_be_like_that_is_said_and_nothing_is_added(make, devices, methods, heater):
    wrong = copy.deepcopy(DRYING)
    wrong["add"][2]["steps"][1]["lenght"] = 5
    setups = make(wrong)
    info = begun(setups, heater=heater)
    before = len(devices.all())
    with pytest.raises(CantAdd) as error:
        setups.add(info.id)
    assert "Herbs: Step 2: 'lenght' isn't one of its settings" in str(error.value)
    assert len(devices.all()) == before and methods.all() == []


def test_removing_a_setup_takes_its_program_but_not_one_that_something_else_goes_by(make, devices, methods, heater):
    setups = make()
    info = setups.add(begun(setups, heater=heater).id)
    program = setups.methods_of(info)["herbs"]
    assert [name for _, name in setups.going(info.id).methods] == ["Drying: Herbs"]
    own = devices.add(DeviceKind.FUNCTION, "run_program", name="Mine", options={"program": {"method": program.id}})
    going = setups.going(info.id)
    assert going.methods == () and going.methods_staying == ((program.id, "Drying: Herbs"),)
    setups.remove(info.id)
    assert methods.get(program.id).name == "Drying: Herbs" and setups.all() == []
    assert devices.get(own.id).options["program"] == {"method": program.id}


def test_removing_it_deletes_the_program(make, methods, heater):
    setups = make()
    info = setups.add(begun(setups, heater=heater).id)
    setups.remove(info.id)
    assert methods.all() == []


LIGHT = {
    "id": "light",
    "name": "Light",
    "version": "1.0",
    "description": "For the tests.",
    "add": [
        {
            "as": "weeks",
            "method": "program",
            "name": "Weeks",
            "options": {"on_off": True},
            "steps": [
                {"name": "Long days", "length": 14, "counted": "days", "does": "follow",
                 "schedule": {"method": "day"}},
            ],
        },
        {
            "as": "day",
            "method": "schedule",
            "name": "Day",
            "options": {"on_off": True},
            "points": [{"time": "06:00", "value": True}, {"time": "22:00", "value": False}],
        },
    ],
}  # fmt: skip


def test_a_program_follows_a_schedule_of_the_same_file(make, methods):
    setups = make(LIGHT)
    info = setups.add(setups.begin("light").id)
    found = setups.methods_of(info)
    assert found["weeks"].rows[0].options["schedule"] == found["day"].id and not found["weeks"].fault
    setups.remove(info.id)
    assert methods.all() == []


def test_a_schedule_that_something_else_follows_stays_with_what_holds_it(make, methods):
    setups = make(LIGHT)
    info = setups.add(setups.begin("light").id)
    found = setups.methods_of(info)
    step = {"name": "Mine", "length": 14, "counted": "days", "does": "follow", "schedule": found["day"].id}
    own = methods.change(methods.add("program", "Mine", {"on_off": True}).id, rows=[step])
    going = setups.going(info.id)
    assert [name for _, name in going.methods] == ["Light: Weeks"]
    assert [name for _, name in going.methods_staying] == ["Light: Day"]
    setups.remove(info.id)
    assert {one.id for one in methods.all()} == {own.id, found["day"].id}


def test_a_method_of_all_parts_is_there_while_one_of_them_goes_by_it(make, methods, heater, fan):
    parted = {key: value for key, value in DRYING.items() if key != "add"}
    runs, airs, herbs = copy.deepcopy(DRYING["add"])
    parted |= {
        "add": [herbs],
        "parts": [
            {"id": "one", "name": "One", "add": [runs]},
            {"id": "two", "name": "Two", "add": [{**runs, "as": "again"}], "chosen": False},
            {"id": "none", "name": "None", "dashboard": {"rows": [{"height": 4, "widgets": [{"kind": "text"}]}]}},
        ],
    }
    setups = make(parted)
    only = setups.begin("drying")
    setups.answer(only.id, parts=["none"], answers={"heater": heater})
    assert setups.look(only.id).methods == []
    setups.answer(only.id, parts=["one"])
    info = setups.add(only.id)
    more = setups.add(setups.begin_more(info.id, ["two"]).id)
    assert len(methods.all()) == 1
    assert setups.there(more)["again"].options["program"] == setups.there(more)["runs"].options["program"]
    setups.remove(info.id, ["one"])
    assert len(methods.all()) == 1
    setups.remove(info.id)
    assert methods.all() == []


def newer(setups, version="1.1"):
    """The same file, in another version."""
    setups.blueprints._found.clear()
    setups.blueprints._add(read(f"BLUEPRINT = {DRYING | {'version': version}!r}", "it.py"), "it.py")


def test_another_version_is_set_up_beside_the_first_and_says_which_it_is(make, devices, boards, methods, heater, fan):
    setups = make()
    first = setups.add(begun(setups, heater=heater).id)
    again = setups.begin("drying")
    assert (again.name, setups.other_versions(setups.blueprint("drying"))) == ("Drying 2", [])
    setups.forget(again.id)
    newer(setups)
    assert [one.id for one in setups.other_versions(setups.blueprint("drying"))] == [first.id]
    info = begun(setups, heater=heater, fan=fan)
    assert info.name == "Drying 1.1"
    second = setups.add(info.id)
    assert {one.name for one in methods.all()} == {"Drying: Herbs", "Drying 1.1: Herbs"}
    assert {one.group.name for one in devices.arrangement() if one.group} >= {"Drying", "Drying 1.1"}
    assert setups.methods_of(first)["herbs"].id != setups.methods_of(second)["herbs"].id


def test_an_output_that_something_else_switches_is_named(make, devices, heater, fan):
    setups = make()
    first = setups.add(begun(setups, heater=heater, fan=fan).id)
    more = begun(setups, heater=heater, fan=fan)
    assert setups.used_already(more, setups.look(more.id)) == [("Fan", ["Fan by the program"])]
    plan = setups.look(more.id)
    assert setups.chosen_twice(plan) == []
    # What was answered to a question that isn't asked any more doesn't count
    plan.questions = [one | {"show_if": {"option": "nothing", "equals": 1}} for one in plan.questions]
    assert setups.used_already(more, plan) == []
    # Not by what's of the setup itself
    assert setups.used_already(first, setups.look(more.id)) == []


def changed(path, value):
    """The file with something else in one place."""
    found = copy.deepcopy(DRYING)
    at = found
    for one in path[:-1]:
        at = at[one]
    at[path[-1]] = value
    return found


@pytest.mark.parametrize(
    "path,value,said",
    [
        (("add", 2, "method"), "recipe", "A method is a 'program' or a 'schedule'"),
        (("add", 2, "steps"), [], "steps is a list of dicts"),
        (("add", 2, "points"), [], "There's no field with this name here"),
        (("add", 2, "steps", 1, "value"), {"sum": []}, "a list of numbers and answers"),
        (("add", 2, "steps", 1, "value"), {"sum": [{"answer": "heater"}]}, "is of another type"),
        (("add", 2, "steps", 1, "value"), {"answer": "heater"}, "A method names no equipment"),
        (("add", 2, "steps", 1, "schedule"), {"device": "runs"}, "A method names no device"),
        (("add", 2, "steps", 1, "schedule"), {"method": "herbs"}, "need each other in a circle"),
        (("add", 2, "steps", 2, "if"), [{"answer": "fan", "given": 1}], "'given' is True"),
        (("add", 2, "steps", 2, "if"), {"answer": "nobody", "given": True}, "There's no question 'nobody'"),
        (("add", 2, "steps", 2, "if"), {"fan": True}, "a list of them that all have to be met"),
        (("add", 0, "options", "program"), {"method": "airs"}, "airs is a device of this file"),
        (("add", 1, "options", "run"), {"device": "herbs"}, "herbs is a method of this file"),
        (("add", 2, "steps", 0, "tasks", 0, "text"), "Call 192.168.0.5", "An address of somebody's own"),
    ],
)
def test_whats_wrong_with_a_method_in_a_file_is_said(path, value, said):
    assert any(said in one for one in problems(changed(path, value)))


def test_a_group_with_a_program_can_be_saved_and_set_up_again(
    database, builtin, devices, boards, methods, make, heater
):
    setups = make()
    info = setups.add(begun(setups, heater=heater).id)
    made = BlueprintMaker(builtin, devices, boards, methods).make(
        name="Mine", description="What I use.", devices=[one.id for one in setups.added(info)]
    )
    again = read(made.text, "it.py")
    ((_, one),) = again.methods_of([""])
    assert (one.type, one.title) == ("program", "Drying: Herbs")
    assert [row["name"] for row in one.rows] == ["Fill it", "Gentle", "Warmer"]
