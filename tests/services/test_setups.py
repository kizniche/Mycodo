"""Setting something up with a Blueprint: answering, looking at what it adds, adding it, and taking it away."""

import copy
import random
from types import SimpleNamespace

import pytest

from mycodo.db.models import DeviceKind, Setup, SetupFile
from mycodo.module.loading import ModuleLoadError
from mycodo.registry import InvalidOptions, Registry
from mycodo.registry.blueprints import EQUIPMENT, Blueprints, BlueprintWidget, read
from mycodo.services import DashboardService, DeviceService, NotFound, ServiceError
from mycodo.services import setups as limits
from mycodo.services.devices import NotAllowed
from mycodo.services.setups import CantAdd, SetupService, _Planner

BREWING = {
    "id": "brewing",
    "name": "Brewing",
    "version": "1.0",
    "description": "For the tests.",
    "questions": [
        {"id": "probe", "type": "measurement", "label": "Temperature", "kinds": ["temperature"], "required": True},
        {"id": "city", "type": "text", "label": "City", "default": "Ghent"},
        {"id": "often", "type": "duration", "label": "Measure every"},
        {"id": "alarm", "type": "boolean", "label": "Switch something when it's done", "default": False},
    ],
    "add": [
        {
            "as": "air",
            "input": "test_sensor",
            "name": "Air",
            "period": {"answer": "often"},
            "options": {"city": {"answer": "city"}, "i2c": {"bus": 1, "address": "0x77"}},
        },
        {"as": "relays", "output": "test_relays", "name": "Relays"},
    ],
    "parts": [
        {
            "id": "boil",
            "name": "Boil",
            "questions": [
                {"id": "heater", "type": "channel", "label": "Heater", "types": ["on_off"], "required": True},
            ],
            "add": [
                {
                    "as": "control",
                    "function": "test_regulator",
                    "name": "Boil control",
                    "options": {
                        "measurement": {"answer": "probe"},
                        "raise_output": {"answer": "heater"},
                        "also_watch": [{"measurement": "air.1"}],
                    },
                },
                {
                    "as": "bell",
                    "action": "test_switch",
                    "in": "control",
                    "if": {"answer": "alarm", "equals": True},
                    "options": {"channel": {"channel": "relays.0"}},
                },
            ],
            "dashboard": {
                "rows": [
                    {
                        "height": 6,
                        "widgets": [
                            {"kind": "gauge", "name": "Wort", "options": {"measurement": {"answer": "probe"}}},
                            {"kind": "output", "name": "Relay", "options": {"channel": {"channel": "relays.0"}}},
                            {"kind": "device", "name": "Control", "width": 2,
                             "options": {"device": {"device": "control"}}},
                        ],
                    },
                ],
            },
        },
        {
            "id": "ferment",
            "name": "Ferment",
            "chosen": False,
            "dashboard": {
                "name": "Fermenter",
                "rows": [
                    {
                        "height": 10,
                        "widgets": [
                            {
                                "kind": "graph",
                                "options": {
                                    "lines": [
                                        {"measurement": {"answer": "probe"}},
                                        {"measurement": {"measurement": "air.0"}},
                                    ],
                                },
                            },
                        ],
                    },
                ],
            },
        },
    ],
}  # fmt: skip


@pytest.fixture
def devices(database, registry, tmp_path):
    return DeviceService(database, registry, sys=tmp_path / "sys")


@pytest.fixture
def boards(database, registry):
    return DashboardService(database, registry)


@pytest.fixture
def make(database, registry, devices, boards):
    """A service with this Blueprint alone."""

    def made(blueprint=BREWING):
        blueprints = Blueprints()
        blueprints._add(read(f"BLUEPRINT = {blueprint!r}", "it.py"), "it.py")
        return SetupService(database, registry, blueprints, devices, boards)

    return made


@pytest.fixture
def setups(make):
    return make()


def test_it_keeps_the_file_it_was_made_with(make, database):
    def kept(id):
        with database.read() as session:
            row = session.get(Setup, id)
            names = {piece.id: (piece.name, piece.part) for piece in row.pieces}
            return [(one.file["version"], {names[id] for id in one.pieces if id in names}) for one in row.files]

    setups = make()
    started = answered(setups)
    setups.answer(started.id, parts=["boil"])
    setups.add(started.id)
    ((version, pieces),) = kept(started.id)
    assert version == "1.0" and {("control", "boil"), ("dashboard", "boil")} < pieces
    # Another part from a newer file: what's there goes on having the one it was made with
    setups = make(BREWING | {"version": "2.0"})
    setups.begin_more(started.id, ["ferment"])
    setups.add(started.id)
    (old, was), (new, more) = kept(started.id)
    assert (old, new, was) == ("1.0", "2.0", pieces)
    assert ("dashboard", "ferment") in more and not more & pieces
    # They go with it
    setups.remove(started.id, clear_uses=True)
    with database.read() as session:
        assert not session.query(SetupFile).count()


def test_a_dashboard_is_arranged_for_a_phone(make, boards):
    blueprint = copy.deepcopy(BREWING)
    gauge, relay, control = blueprint["parts"][0]["dashboard"]["rows"][0]["widgets"]
    relay["phone"], control["phone"] = {"position": 3, "height": 90}, {"position": 1, "hidden": True}
    gauge["phone"] = None
    setups = make(blueprint)
    started = answered(setups)
    setups.answer(started.id, parts=["boil"])
    (board,) = setups.dashboards_of(setups.add(started.id))
    named = {one.id: one for one in boards.get(board.id).widgets}
    found = [named[id] for id in boards.get(board.id).phone_order]
    # The one without a position is after those that have one
    assert [one.name for one in found] == ["Control", "Relay", "Wort"]
    assert [(one.phone_height, one.phone_hidden) for one in found] == [(None, True), (90, False), (None, False)]
    # Without any it follows the grid
    setups = make()
    started = answered(setups)
    setups.answer(started.id, parts=["boil"])
    (board,) = setups.dashboards_of(setups.add(started.id))
    assert not boards.get(board.id).phone_own


def test_a_widget_takes_the_room_of_one_left_out_above_or_below(make, boards):
    blueprint = copy.deepcopy(BREWING)
    gauge, relay, control = blueprint["parts"][0]["dashboard"]["rows"][0]["widgets"]
    del control["width"]
    never = {"kind": "text", "if": {"answer": "never", "equals": True}}
    blueprint["questions"].append({"id": "never", "type": "boolean", "label": "Never", "default": False})
    blueprint["parts"][0]["dashboard"] = {
        "widgets": [
            gauge | {"place": [0, 0, 8, 5]},
            never | {"place": [0, 5, 8, 3]},
            never | {"place": [8, 0, 8, 2]},
            relay | {"place": [8, 2, 8, 6]},
            control | {"place": [16, 0, 4, 4]},
            never | {"place": [16, 4, 8, 4]},
        ]
    }
    setups = make(blueprint)
    started = answered(setups)
    setups.answer(started.id, parts=["boil"])
    (board,) = setups.dashboards_of(setups.add(started.id))
    places = {one.name: (one.x, one.y, one.width, one.height) for one in boards.get(board.id).widgets}
    # The last one isn't as wide as the one below it was
    assert places == {"Wort": (0, 0, 8, 8), "Relay": (8, 0, 8, 8), "Control": (16, 0, 4, 4)}


def test_no_widget_is_ever_over_another():
    chance = random.Random(4)
    for _ in range(300):
        # Columns of widgets, some as wide as two of them
        widgets, tops = [], [0, 0, 0, 0]
        for _ in range(chance.randint(3, 12)):
            column, high = chance.randrange(4), chance.randint(1, 5)
            wide = 2 if column < 3 and chance.random() < 0.3 else 1
            y = max(tops[column : column + wide])
            tops[column : column + wide] = [y + high] * wide
            widgets.append(
                BlueprintWidget("text", str(len(widgets)), 1, {}, None, place=(6 * column, y, 6 * wide, high))
            )
        there = [(one, {}) for one in widgets if chance.random() < 0.6]
        planner = SimpleNamespace(_shown_ones=lambda _, there=there: there)
        taken = [
            (column, row)
            for one in _Planner._placed(planner, widgets)
            for column in range(one.place[0], one.place[0] + one.place[2])
            for row in range(one.place[1], one.place[1] + one.place[3])
        ]
        assert len(taken) == len(set(taken))


def test_a_widget_beside_takes_the_room_too():
    """As in System Measurements without its memory and its disk: gauges with a value under each."""
    widgets = [
        BlueprintWidget("text", name, 1, {}, None, place=(x, y, 6, high))
        for x, name in enumerate(("processor", "memory", "disk"))
        for x, y, high in ((6 * x, 0, 8), (6 * x, 8, 3))
    ]

    def places(*names):
        there = [(one, {}) for one in widgets if one.name in names]
        return [one.place for one in _Planner._placed(SimpleNamespace(_shown_ones=lambda _: there), widgets)]

    assert places("processor") == [(0, 0, 18, 8), (0, 8, 18, 3)]
    assert places("processor", "disk") == [(0, 0, 12, 8), (0, 8, 12, 3), (12, 0, 6, 8), (12, 8, 6, 3)]
    assert places("memory") == [(0, 0, 18, 8), (0, 8, 18, 3)]


def everything(devices, boards):
    return (
        [one.name for one in devices.all()],
        [one.name for one in boards.all()],
        [one.name for one in devices.groups()],
    )


NEW_PROBE = {"new": "test_sensor", "channel": 0}
NEW_HEATER = {"new": "test_relays", "channel": 0}


def answered(setups, **more):
    """A draft with new devices for both questions."""
    started = setups.begin("brewing")
    setups.answer(
        started.id,
        answers={"probe": NEW_PROBE, "heater": NEW_HEATER} | more,
        devices={"probe": {"options": {"city": "Lier"}, "name": "Kettle probe"}},
    )
    return started


def test_a_draft_adds_nothing_and_is_taken_again(setups, devices, boards):
    started = setups.begin("brewing")
    assert (started.name, started.added_at, started.parts) == ("Brewing", None, [])
    assert setups.begin("brewing").id == started.id
    setups.answer(started.id, answers={"city": "Lier"})
    assert setups.begin("brewing").id != started.id
    assert everything(devices, boards) == ([], [], [])
    setups.forget(started.id)
    with pytest.raises(NotFound):
        setups.get(started.id)
    with pytest.raises(NotFound):
        setups.begin("unknown")


def test_what_isnt_answered_is_in_the_way(setups):
    plan = setups.look(setups.begin("brewing").id)
    assert plan.errors == {"probe": "This needs an answer", "heater": "This needs an answer"}
    assert "Temperature: This needs an answer" in plan.problems["probe"]
    control = plan.device("control")
    assert control.take == "leave_out" and "It needs an answer to “Temperature”" in control.why


def test_the_new_devices_that_can_be_what_a_question_asks_for(setups):
    probe, _, _, _, heater = setups.blueprint("brewing").questions_of(["boil"])
    # The dew point isn't a temperature, and the PWM channel isn't on or off
    assert [(one.module, one.channel, one.name) for one in setups.offered(probe)] == [("test_sensor", 0, "Test sensor")]
    assert [(one.module, one.channel, one.name) for one in setups.offered(heater)] == [
        ("test_relays", 0, "Test relays, Relay")
    ]
    several = {"id": "any", "type": "measurement"}
    assert [one.name for one in setups.offered(several)] == [
        "Test sensor, channel 0",
        "Test sensor, Air humidity",
        "Test sensor, channel 2",
    ]


def test_looking_says_what_would_be_added_and_adds_nothing(setups, devices, boards):
    plan = setups.look(answered(setups).id)
    assert plan.problems == {}
    assert [(one.name, one.part, one.take) for one in plan.devices] == [
        ("probe", "", "add"),
        ("heater", "boil", "add"),
        ("air", "", "add"),
        ("relays", "", "add"),
        ("control", "boil", "add"),
    ]
    assert plan.device("probe").title == "Kettle probe" and plan.device("probe").can_be_tried
    assert not plan.device("heater").can_be_tried
    assert [(one.name, len(one.widgets)) for one in plan.dashboards] == [("Brewing: Boil", 3)]
    assert everything(devices, boards) == ([], [], [])


def test_all_of_it_is_added_and_nothing_is_active(setups, devices, boards):
    started = answered(setups, often=45, alarm=True)
    done = setups.add(started.id)
    found = {one.name: one for one in devices.all()}
    assert set(found) == {"Kettle probe", "Test relays", "Air", "Relays", "Boil control", "Test switch"}
    assert not any(one.enabled for one in found.values())
    assert found["Air"].period == 45 and found["Air"].options["city"] == "Ghent"
    control = found["Boil control"].options
    assert control["measurement"] == {"measurement": found["Kettle probe"].measurements[0].id}
    assert control["raise_output"] == {"channel": found["Test relays"].channels[0].id}
    assert control["also_watch"] == [{"measurement": found["Air"].measurements[1].id}]
    assert found["Test switch"].parent_id == found["Boil control"].id
    assert found["Test switch"].options["channel"] == {"channel": found["Relays"].channels[0].id}
    assert [one.name for one in devices.groups()] == ["Brewing"]
    assert all(one.group_id == done.group_id for one in found.values() if one.kind != DeviceKind.ACTION)
    (board,) = boards.all()
    widgets = boards.get(board.id).widgets
    assert [(one.x, one.width, one.height) for one in widgets] == [(0, 6, 6), (6, 6, 6), (12, 12, 6)]
    assert widgets[2].options["device"] == {"device": found["Boil control"].id}
    # The question's answer is the device that's there now, and nothing of the draft is kept
    assert done.answers["answers"]["probe"] == {"measurement": found["Kettle probe"].measurements[0].id}
    assert done.draft is None and done.parts == ["boil"] and done.added_at is not None
    with pytest.raises(ServiceError, match="added already"):
        setups.add(started.id)


def test_one_thing_that_cant_be_added_and_none_is(setups, devices, boards):
    started = answered(setups)
    setups.answer(started.id, devices={"control": {"options": {"setpoint": 5000}}})
    plan = setups.look(started.id)
    assert list(plan.problems) == ["control"] and "above 1000" in plan.problems["control"]
    with pytest.raises(CantAdd) as raised:
        setups.add(started.id)
    assert "Boil control" in str(raised.value) and set(raised.value.problems) == {"control"}
    assert everything(devices, boards) == ([], [], [])
    assert setups.get(started.id).added_at is None
    setups.answer(started.id, devices={"control": None})
    assert setups.look(started.id).problems == {}


def test_whats_needed_and_not_set_is_said_before_its_added(setups):
    started = answered(setups)
    setups.answer(started.id, devices={"probe": {"options": {}}})
    plan = setups.look(started.id)
    assert plan.problems == {} and plan.device("probe").missing == ["City"]


def test_what_needs_something_thats_left_out_is_left_out_too(setups, boards):
    started = answered(setups, alarm=True)
    setups.answer(started.id, devices={"relays": {"take": "leave_out"}, "air": {"take": "leave_out"}})
    plan = setups.look(started.id)
    assert plan.problems == {}
    assert plan.device("air").why == "You left it out"
    # The only line of that list is gone, and it was all there was of it
    assert plan.device("control").why == "It needs Air, which is left out"
    assert plan.device("bell").why == "It needs Boil control, which is left out"
    assert [one.name for one in plan.dashboards[0].widgets] == ["Wort"]
    assert plan.dashboards[0].widgets[0].place == (0, 0, 24, 6)


def test_a_device_thats_there_is_used(setups, devices):
    mine = devices.add("output", "test_relays", name="Mine")
    probe = devices.add("input", "test_sensor", name="My probe", options={"city": "Lier"})
    started = setups.begin("brewing")
    setups.answer(
        started.id,
        answers={
            "probe": {"measurement": probe.measurements[0].id},
            "heater": {"channel": mine.channels[0].id},
        },
    )
    plan = setups.look(started.id)
    # The same as would be added: used by itself. The Air sensor is on another address
    assert (plan.device("relays").take, plan.device("relays").device.id) == ("use", mine.id)
    assert plan.device("air").take == "add" and [one.id for one in plan.device("air").instead] == [probe.id]
    setups.answer(started.id, devices={"relays": {"take": "add"}, "air": {"take": "use", "device": probe.id}})
    plan = setups.look(started.id)
    assert (plan.device("relays").take, plan.device("air").take) == ("add", "use")
    done = setups.add(started.id)
    assert [(one.name, one.added) for one in done.pieces if one.device_id] == [
        ("air", False),
        ("relays", True),
        ("control", True),
    ]
    going = setups.going(done.id)
    assert [one.name for one in going.staying] == ["My probe"]
    setups.remove(done.id)
    assert {one.name for one in devices.all()} == {"Mine", "My probe"}


def test_another_device_for_a_question_starts_with_its_own_settings(setups):
    started = answered(setups)
    assert "probe" in setups.get(started.id).draft["devices"]
    # The same module: what was set stays
    draft = setups.answer(started.id, answers={"probe": NEW_PROBE | {"channel": 1}}).draft
    assert "probe" in draft["devices"]
    draft = setups.answer(started.id, answers={"probe": {"new": "test_relays", "channel": 0}}).draft
    assert "probe" not in draft["devices"]
    assert "can't be what's asked for" in setups.look(started.id).problems["probe"]


def test_a_part_is_added_later_with_the_answers_there_are(setups, devices, boards):
    done = setups.add(answered(setups).id)
    before = {one.id for one in devices.all()}
    with pytest.raises(ServiceError, match="isn't there yet"):
        setups.begin_more(done.id, ["boil"])
    setups.begin_more(done.id, ["ferment"])
    plan = setups.look(done.id)
    # Nothing is asked again, and what's there is there
    # What was left empty is asked again, since this part can need it
    assert [one["id"] for one in plan.questions] == ["often"] and plan.problems == {}
    assert {one.take for one in plan.devices} == {"there"}
    done = setups.add(done.id)
    assert done.parts == ["boil", "ferment"] and {one.id for one in devices.all()} == before
    assert [one.name for one in boards.all()] == ["Brewing: Boil", "Brewing: Fermenter"]


def test_a_part_goes_and_what_another_one_uses_stays(setups, devices, boards):
    started = answered(setups)
    setups.answer(started.id, parts=["boil", "ferment"])
    done = setups.add(started.id)
    going = setups.going(done.id, ["boil"])
    # The relays are for the boil only, and the probe and the air are on the other dashboard too
    assert {one.name for one in going.devices} == {"Test relays", "Relays", "Boil control"}
    assert {one.name for one in going.staying} == {"Kettle probe", "Air"}
    assert [name for _, name in going.dashboards] == ["Brewing: Boil"] and going.uses == ()
    setups.remove(done.id, ["boil"])
    left = setups.get(done.id)
    assert left.parts == ["ferment"] and {one.name for one in devices.all()} == {"Kettle probe", "Air"}
    setups.remove(done.id, ["ferment"])
    assert everything(devices, boards) == ([], [], [])
    assert setups.all() == []


def test_what_something_else_uses_isnt_taken_away_unasked(setups, devices, boards):
    done = setups.add(answered(setups).id)
    probe = next(one for one in devices.all() if one.name == "Kettle probe")
    board = boards.add("Mine")
    boards.add_widget(board.id, "gauge", "Of mine", {"measurement": {"measurement": probe.measurements[0].id}})
    assert [use.owner_kind for use in setups.going(done.id).uses] == ["widget"]
    with pytest.raises(ServiceError, match="is used by"):
        setups.remove(done.id)
    assert len(devices.all()) == 5 and len(boards.all()) == 2
    setups.remove(done.id, clear_uses=True)
    assert everything(devices, boards) == ([], ["Mine"], [])


def test_the_group_stays_with_what_the_user_put_into_it(setups, devices):
    done = setups.add(answered(setups).id)
    devices.add("input", "test_sensor", name="My own", group_id=done.group_id)
    setups.remove(done.id)
    assert [one.name for one in devices.all()] == ["My own"] and [one.name for one in devices.groups()] == ["Brewing"]


def test_whats_added_can_be_deleted_by_itself(setups, devices, boards):
    done = setups.add(answered(setups).id)
    relays = next(one for one in devices.all() if one.name == "Relays")
    devices.delete(relays.id, clear_uses=True)
    boards.delete(boards.all()[0].id)
    assert {one.name for one in setups.get(done.id).pieces} == {"probe", "heater", "air", "control"}
    setups.remove(done.id)
    assert everything(devices, boards) == ([], [], [])


def test_a_file_cant_set_a_password_or_code(make):
    changed = copy.deepcopy(BREWING)
    changed["add"][0]["options"]["api_key"] = "abc"
    setups = make(changed)
    plan = setups.look(answered(setups).id)
    assert plan.problems == {"air": "Air: A Blueprint can't set API key: only you can"}
    assert plan.device("control").why == "It needs Air, which can't be added"
    changed = copy.deepcopy(BREWING)
    changed["parts"][0]["add"][0]["options"]["code"] = "import os"
    setups = make(changed)
    plan = setups.look(answered(setups).id)
    assert plan.problems == {"control": "Boil control: A Blueprint can't set Code: only you can"}


def test_code_typed_in_needs_who_may(setups, devices):
    started = answered(setups)
    planned = setups.look(started.id).device("control")
    assert not planned.changed
    setups.answer(started.id, devices={"control": {"options": {"code": "y = 1"}}})
    assert "control" in setups.look(started.id).problems
    assert setups.look(started.id, edit_code=True).problems == {}


def test_code_of_someone_who_may_not_isnt_kept(setups):
    started = answered(setups)
    options = setups.look(started.id).device("control").values
    with pytest.raises(NotAllowed, match="permission to edit code"):
        setups.set_device(started.id, "control", options | {"code": "y = 1"})
    assert "y = 1" not in str(setups.get(started.id).draft)
    setups.set_device(started.id, "control", options | {"code": "y = 1"}, edit_code=True)
    # What someone else wrote stays when the rest is changed
    setups.set_device(started.id, "control", setups.look(started.id).device("control").values | {"setpoint": 30})
    kept = setups.look(started.id).device("control").values
    assert (kept["code"], kept["setpoint"]) == ("y = 1", 30)


def test_a_password_that_isnt_sent_back_stays(setups):
    started = answered(setups)
    options = setups.look(started.id).device("probe").values
    setups.set_device(started.id, "probe", options | {"api_key": "abc"})
    setups.set_device(started.id, "probe", options | {"api_key": None, "city": "Mechelen"})
    kept = setups.look(started.id).device("probe").values
    assert (kept["api_key"], kept["city"]) == ("abc", "Mechelen")


def test_what_cant_be_added_is_said_and_so_is_what_needs_it(setups, make, devices, boards):
    changed = copy.deepcopy(BREWING)
    # A module's own check, which only adding it asks: and it has an Action in it
    changed["parts"][0]["add"][0]["options"]["target"] = {"device": "control2"}
    changed["parts"][0]["add"].append({"as": "control2", "function": "test_regulator", "name": "Second"})
    setups = make(changed)
    plan = setups.look(answered(setups, alarm=True).id)
    assert "Target" in plan.problems["control"]
    assert plan.device("bell").problem == "It needs Boil control, which can't be added"
    with pytest.raises(CantAdd):
        setups.add(setups.all()[0].id)
    assert everything(devices, boards) == ([], [], [])


def test_what_nobody_expected_is_this_blueprints_problem(setups, devices, monkeypatch):
    started = answered(setups)

    def surprised(*given):
        raise KeyError("heat")

    monkeypatch.setattr(limits, "needed_by", surprised)
    plan = setups.look(started.id)
    assert "Something in this Blueprint can't be used: KeyError" in plan.problems[""] and plan.parts == ["boil"]
    with pytest.raises(ServiceError, match="can't be used"):
        setups.add(started.id)
    monkeypatch.undo()
    monkeypatch.setattr(limits, "_settled", surprised)
    assert "can't be used" in setups.look(started.id).problem
    assert devices.all() == []


def test_a_new_device_for_a_question_is_a_module_and_a_number(setups):
    for channel in ("0", None, [0], 7, 0.5):
        started = answered(setups, probe={"new": "test_sensor", "channel": channel})
        assert "probe" in setups.look(started.id).problems, channel


def test_what_was_left_empty_is_asked_with_the_next_part(make):
    changed = copy.deepcopy(BREWING)
    changed["questions"][0]["required"] = False
    changed["parts"][0]["add"], changed["parts"][0]["dashboard"] = [{"as": "load", "input": "system_uptime"}], None
    setups = make(changed)
    started = answered(setups, probe=None)
    setups.answer(started.id, devices={"load": {"take": "leave_out"}, "heater": {"options": {}}})
    setups.add(started.id)
    more = setups.begin_more(started.id, ["ferment"])
    assert "probe" in [one["id"] for one in setups.look(more.id).questions]
    setups.answer(more.id, answers={"probe": NEW_PROBE}, devices={"probe": {"options": {"city": "Lier"}}})
    plan = setups.look(more.id)
    assert plan.problems == {} and len(plan.dashboards[0].widgets[0].options["lines"]) == 2


def test_a_module_that_isnt_installed(make):
    changed = copy.deepcopy(BREWING)
    changed["add"][1]["output"] = "somebodys_relays"
    setups = make(changed)
    started = answered(setups)
    plan = setups.look(started.id)
    assert plan.device("relays").why == "The module somebodys_relays isn't installed" and plan.problems == {}
    changed["add"][1]["optional"] = False
    setups = make(changed)
    assert "isn't installed" in setups.look(started.id).problems["relays"]


def test_things_that_need_each_other_in_a_circle(make):
    changed = copy.deepcopy(BREWING)
    control = changed["parts"][0]["add"][0]
    changed["parts"][0]["add"].append(copy.deepcopy(control) | {"as": "other"})
    control["options"]["also_watch"] = [{"measurement": "other.0"}]
    changed["parts"][0]["add"][-1]["options"]["also_watch"] = [{"measurement": "control.0"}]
    with pytest.raises(ModuleLoadError, match="in a circle: control, bell, other"):
        make(changed)


def test_a_try_counts_for_the_settings_it_was_of(setups):
    started = answered(setups)
    planned = setups.look(started.id).device("probe")
    assert planned.tried is None
    tried = {"of": limits.tried_with(planned), "works": True, "said": ""}
    setups.answer(started.id, devices={"probe": {"tried": tried}})
    assert setups.look(started.id).device("probe").tried["works"]
    setups.answer(started.id, devices={"probe": {"options": {"city": "Mechelen"}}})
    assert setups.look(started.id).device("probe").tried is None


def test_only_what_was_changed_is_kept_and_the_rest_follows_the_answers(setups):
    started = answered(setups)
    air = setups.look(started.id).device("air")
    assert air.values["city"] == "Ghent" and air.values["offset"] == 0 and air.values == air.begins
    setups.set_device(started.id, "air", air.values | {"offset": 2}, "Outside")
    assert setups.get(started.id).draft["devices"]["air"] == {"options": {"offset": 2}, "name": "Outside"}
    setups.answer(started.id, answers={"city": "Mechelen"})
    air = setups.look(started.id).device("air")
    assert (air.title, air.values["city"], air.values["offset"]) == ("Outside", "Mechelen", 2)
    with pytest.raises(NotFound):
        setups.set_device(started.id, "nothing", {})


def test_whats_not_there_yet_can_be_chosen_in_a_form(setups, devices):
    started = answered(setups)
    control = setups.look(started.id).device("control")
    assert control.values["measurement"] == {"measurement": "@probe.0:temperature"}
    assert control.values["also_watch"] == [{"measurement": "@air.1"}]
    setups.set_device(started.id, "control", control.values | {"measurement": {"measurement": "@air.0"}})
    done = setups.add(started.id)
    found = {one.name: one for one in devices.all()}
    assert found["Boil control"].options["measurement"] == {"measurement": found["Air"].measurements[0].id}
    assert done.added_at is not None


def test_a_setting_that_isnt_right_is_said_at_its_field(setups):
    started = answered(setups)
    setups.answer(started.id, devices={"air": {"options": {"offset": 50}}})
    assert set(setups.look(started.id).device("air").errors) == {"offset"}


def test_a_users_module_looks_at_its_own_and_whats_wrong_is_its_problem_only(database, registry, tmp_path, boards):
    """In a process of its own, which the whole write waits for: it's begun again after that, with the same IDs."""
    looked = []

    class Checks:
        def validate(self, module, options):
            looked.append(options.setpoint)
            if options.setpoint > 1000:
                raise InvalidOptions({"setpoint": "Too much"})

    module = registry.find("function", "test_regulator")
    object.__setattr__(module, "cls", None)
    devices = DeviceService(database, registry, sys=tmp_path / "sys", checks=Checks())
    blueprints = Blueprints()
    blueprints._add(read(f"BLUEPRINT = {BREWING!r}", "it.py"), "it.py")
    setups = SetupService(database, registry, blueprints, devices, boards)
    started = answered(setups)
    assert setups.look(started.id).problems == {} and looked == [20]
    setups.answer(started.id, devices={"control": {"options": {"setpoint": 5000}}})
    plan = setups.look(started.id)
    assert plan.problems == {"control": "Boil control: Setpoint: Too much"}
    assert plan.device("control").errors == {"setpoint": "Too much"}
    setups.answer(started.id, devices={"control": None})
    assert setups.add(started.id).added_at is not None and len(devices.all()) == 5


def test_there_isnt_an_endless_number_of_setups(setups, monkeypatch):
    monkeypatch.setattr(limits, "SETUPS_MOST", 1)
    answered(setups)
    with pytest.raises(ServiceError, match="1 setups at most"):
        setups.begin("brewing")
    with pytest.raises(ServiceError, match="It needs a name"):
        setups.answer(setups.all()[0].id, name=" ")


@pytest.mark.parametrize("blueprint", [one.id for one in Blueprints.with_builtin().all()])
def test_each_that_comes_with_mycodo_with_everything_and_with_one_thing_left_out(database, tmp_path, blueprint):
    registry = Registry.with_builtin()
    devices, boards = DeviceService(database, registry, sys=tmp_path / "sys"), DashboardService(database, registry)
    setups = SetupService(database, registry, Blueprints.with_builtin(), devices, boards)
    started = setups.begin(blueprint)
    parts = [part.id for part in setups.blueprint(blueprint).parts]
    setups.answer(started.id, parts=parts)
    # Something new for each question that asks for equipment
    for question in setups.look(started.id).questions:
        if question["type"] in EQUIPMENT and question.get("required"):
            new = setups.offered(question)[0]
            setups.answer(started.id, answers={question["id"]: {"new": new.module, "channel": new.channel}})
    names = [one.name for one in setups.look(started.id).devices if one.optional]
    for name in names:
        setups.answer(started.id, devices={name: {"take": "leave_out"}})
        plan = setups.look(started.id)
        assert plan.problems == {}, name
        for board in plan.dashboards:
            for widget in board.widgets:
                assert widget.place[0] + widget.place[2] <= 24 and widget.place[2] >= 2, widget
        setups.answer(started.id, devices={name: None})
    done = setups.add(started.id)
    assert len([one for one in done.pieces if one.device_id]) >= len(names)
    for part in setups.blueprint(blueprint).parts:
        assert any((piece.dashboard_id or piece.method_id) and piece.part == part.id for piece in done.pieces)
