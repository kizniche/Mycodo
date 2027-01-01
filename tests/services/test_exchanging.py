"""Two outputs of a setup that turn out to be each other's: everything of it that uses the one uses the other."""

import pytest

from mycodo.registry import ModuleLoadError, Registry
from mycodo.registry.blueprints import Blueprints, read
from mycodo.services import DashboardService, DeviceService, ServiceError
from mycodo.services.devices import state_of
from mycodo.services.setups import SetupService

from ..conftest import NOTIFY, REGULATOR, RELAYS, SENSOR
from .test_changing import CITY, CLIMATE, switched
from .test_setups import NEW_PROBE

# A board with two alike, and one of another type
THREE = RELAYS.replace(
    '{"channel": 1, "type": "pwm"}', '{"channel": 1, "type": "on_off"}, {"channel": 2, "type": "pwm"}'
)


@pytest.fixture
def registry(write_module):
    found = Registry.with_builtin()
    for name, code in (("sensor", SENSOR), ("relays", THREE), ("regulator", REGULATOR), ("switch", NOTIFY)):
        found.add_file(write_module(code, f"{name}.py"))
    assert found.problems == {}
    return found


@pytest.fixture
def devices(database, registry):
    return DeviceService(database, registry)


@pytest.fixture
def make(database, registry, devices):
    def made(blueprint):
        blueprints = Blueprints()
        blueprints._add(read(f"BLUEPRINT = {blueprint!r}", "it.py"), "it.py")
        return SetupService(database, registry, blueprints, devices, DashboardService(database, registry))

    return made


TWO = CLIMATE | {
    "questions": [
        *CLIMATE["questions"],
        {"id": "fan", "type": "channel", "label": "Fan", "types": ["on_off"], "before_trying": "Mind the blades."},
    ],
    "add": [
        *CLIMATE["add"],
        {
            "as": "blow",
            "function": "test_regulator",
            "name": "Blow",
            "options": {"measurement": {"answer": "damp"}, "raise_output": {"answer": "fan"}, "setpoint": 60,
                        "conditions": [{"measurement": {"state": "fan"}, "above": 0}]},
        },
    ],
}  # fmt: skip


@pytest.fixture
def two(make, devices):
    """What was set up with one relay board for both outputs, whose channels have names and limits."""
    setups, board = make(TWO), devices.add("output", "test_relays", name="Board")
    heat, air = board.channels[0].id, board.channels[1].id
    devices.update_channel(heat, name="Heat", settings={"max_on": 60, "after_max_on": 30})
    devices.update_channel(air, name="Air")
    started = setups.begin("climate")
    answers = {"warm": NEW_PROBE, "damp": {"with": "warm", "channel": 1}, "target": 24}
    answers |= {"heater": {"channel": heat}, "fan": {"channel": air}}
    # Not the board, which there is one of by then
    setups.answer(started.id, answers=answers, devices={"warm": CITY, "spare": {"take": "add"}})
    return setups, setups.add(started.id), board


def outputs_in(setups, info, board):
    """The number of the channel that each has, as a question, a Function, its Action and a widget have it."""
    there = setups.there(info)
    numbers = {one.id: one.number for one in board.channels}
    states = {state_of(board, one).id: one.number for one in board.channels}
    (shown_on,) = setups.dashboards_of(info)
    shown = next(one for one in setups._widgets_of(shown_on.id) if one.kind == "output")
    found = {str(one.question["id"]): numbers.get(one.value.get("channel")) for one in setups.equipment(info)}
    return {
        "asked": (found["heater"], found["fan"]),
        "functions": tuple(numbers[there[name].options["raise_output"]["channel"]] for name in ("control", "blow")),
        "states": tuple(
            states[there[name].options["conditions"][0]["measurement"]["measurement"]] for name in ("control", "blow")
        ),
        "action": numbers[there["bell"].options["channel"]["channel"]],
        "widget": numbers[shown.options["channel"]["channel"]],
    }


def test_two_outputs_are_exchanged_in_all_of_a_setup(two, devices):
    setups, info, board = two
    first = {"asked": (0, 1), "functions": (0, 1), "states": (0, 1), "action": 0, "widget": 0}
    assert outputs_in(setups, info, board) == first
    mine = devices.add("function", "test_regulator", options={"raise_output": switched(board, 0)})
    setups.note_tried(info.id, "heater")
    assert setups.tried_outputs(setups.get(info.id)) == {"heater"}
    there = setups.there(info)
    info, changed = setups.exchange(info.id, "heater", "fan")
    other = {"asked": (1, 0), "functions": (1, 0), "states": (1, 0), "action": 1, "widget": 1}
    assert outputs_in(setups, info, board) == other
    assert set(changed) == {there[name].id for name in ("control", "blow", "bell")}
    # What isn't of the setup stays as it is, and so do the outputs themselves
    assert devices.get(mine.id).options["raise_output"] == switched(board, 0)
    assert [one.name for one in devices.get(board.id).channels] == ["Heat", "Air", ""]
    # Neither was tried as what it's now
    assert setups.tried_outputs(info) == set()
    assert outputs_in(setups, setups.exchange(info.id, "fan", "heater")[0], board) == first


def test_what_an_output_is_called_goes_along_when_its_connected_the_other_way_around(two, devices):
    setups, info, board = two
    spare = setups.there(info)["spare"].channels[1].id
    heat, air, _ = (one.id for one in board.channels)
    devices.update_channel(heat, settings={"interlocks": [{"channel": spare, "wait": 3}]})
    _, changed = setups.exchange(info.id, "heater", "fan", connected=True)
    # The Output as well: its limits are others now
    assert changed[0] == board.id and len(changed) == 4
    channels = devices.get(board.id).channels
    assert [(one.name, one.settings["max_on"]) for one in channels[:2]] == [("Air", 0), ("Heat", 60)]
    (lock,) = devices.interlocks()
    assert (set(lock.channel_ids), lock.wait) == ({air, spare}, 3)
    # And the two with each other stay so
    devices.update_channel(heat, settings={"interlocks": [{"channel": air, "wait": 1}]})
    setups.exchange(info.id, "heater", "fan", connected=True)
    assert {frozenset(one.channel_ids) for one in devices.interlocks()} == {
        frozenset((heat, air)),
        frozenset((heat, spare)),
    }


def test_two_devices_are_exchanged_with_their_names(make, devices):
    setups = make(TWO)
    fan = devices.add("output", "linked_outputs", name="Fan")
    started = setups.begin("climate")
    answers = {"warm": NEW_PROBE, "damp": {"with": "warm", "channel": 1}, "fan": switched(fan)}
    setups.answer(started.id, answers=answers | {"heater": {"new": "linked_outputs", "channel": 0}},
                  devices={"warm": CITY, "heater": {"name": "Heater"}})  # fmt: skip
    info = setups.add(started.id)
    heater = setups.there(info)["heater"]
    info, _ = setups.exchange(info.id, "heater", "fan", connected=True)
    assert (devices.get(fan.id).name, devices.get(heater.id).name) == ("Heater", "Fan")
    there = setups.there(info)
    assert there["fan"].id == heater.id and "heater" not in there
    # The one it added goes with it, and the one that was there stays
    gone = setups.remove(info.id)
    assert heater.id in {one.id for one in gone.devices} and devices.get(fan.id).name == "Heater"


@pytest.mark.parametrize(("one", "other", "said"), [("heater", "heater", "same"), ("heater", "warm", "no such output")])
def test_what_cant_be_exchanged(two, one, other, said):
    setups, info, _ = two
    with pytest.raises(ServiceError, match=said):
        setups.exchange(info.id, one, other)


def test_outputs_of_another_type_arent_exchanged(make, devices):
    setups = make(TWO | {"questions": [*CLIMATE["questions"], {"id": "fan", "type": "channel", "label": "Fan"}]})
    fan = devices.add("output", "test_relays", name="Fan")
    started = setups.begin("climate")
    answers = {"warm": NEW_PROBE, "heater": {"new": "test_relays", "channel": 0}, "fan": switched(fan, 2)}
    setups.answer(started.id, answers=answers, devices={"warm": CITY, "blow": {"take": "leave_out"}})
    info = setups.add(started.id)
    before = setups.equipment(info)
    with pytest.raises(ServiceError, match="They can't be exchanged. Heater: This has to be a channel of the type"):
        setups.exchange(info.id, "heater", "fan")
    assert setups.equipment(setups.get(info.id)) == before


def test_the_limits_of_another_type_arent_taken_over(make, devices):
    """Both questions take either type, as those for a heater do."""
    either = {"type": "channel", "types": ["on_off", "pwm"]}
    first, *others = CLIMATE["questions"]
    questions = [one | either if one["id"] == "heater" else one for one in (first, *others)]
    setups = make(TWO | {"questions": [*questions, {"id": "fan", "label": "Fan", **either}]})
    board = devices.add("output", "test_relays", name="Board")
    devices.update_channel(board.channels[0].id, settings={"max_on": 60, "after_max_on": 30})
    started = setups.begin("climate")
    answers = {"warm": NEW_PROBE, "heater": switched(board, 0), "fan": switched(board, 2)}
    setups.answer(started.id, answers=answers, devices={"warm": CITY, "blow": {"take": "leave_out"}})
    info = setups.add(started.id)
    with pytest.raises(ServiceError, match="Connect them the other way around instead"):
        setups.exchange(info.id, "heater", "fan", connected=True)
    assert devices.get(board.id).channels[0].settings["max_on"] == 60


def test_the_same_output_for_two_questions_is_named(make, devices):
    setups, board = make(TWO), devices.add("output", "test_relays", name="Board")
    started = setups.begin("climate")
    for heater, fan, labels in (
        (switched(board, 0), switched(board, 0), [["Heater", "Fan"]]),
        (switched(board, 0), switched(board, 1), []),
        ({"new": "test_relays", "channel": 0}, {"with": "heater", "channel": 1}, []),
        ({"new": "test_relays", "channel": 0}, {"new": "test_relays", "channel": 0}, []),
    ):
        # One after the other: a channel of a new one can only be chosen once that's there to choose
        setups.answer(started.id, answers={"warm": NEW_PROBE, "heater": heater}, devices={"warm": CITY})
        setups.answer(started.id, answers={"fan": fan})
        plan = setups.look(started.id)
        assert (setups.chosen_twice(plan), plan.problems) == (labels, {})


@pytest.mark.parametrize(
    ("question", "said"),
    [
        ({"id": "x", "type": "channel", "label": "X", "before_trying": " "}, "This is a text"),
        ({"id": "x", "type": "number", "label": "X", "before_trying": "Mind it"}, "Only an output is tried"),
    ],
)
def test_what_to_see_to_before_an_output_is_tried(question, said):
    with pytest.raises(ModuleLoadError) as wrong:
        read(f"BLUEPRINT = {CLIMATE | {'questions': [*CLIMATE['questions'], question]}!r}", "it.py")
    assert said in str(wrong.value.problems)
