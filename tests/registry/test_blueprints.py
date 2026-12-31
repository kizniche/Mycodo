"""Reading a Blueprint's file, and what's said about one that isn't right."""

import copy

import pytest

from mycodo.module.loading import ModuleLoadError
from mycodo.registry import Registry, blueprints
from mycodo.registry.blueprints import FILE_MOST, Blueprints, CantSave, IsThere, check_blueprint, read
from mycodo.widgets import WIDGETS

SMALL = {
    "id": "small",
    "name": "Small",
    "version": "1.0",
    "description": "Watches one thing.",
    "questions": [{"id": "every", "type": "duration", "label": "Measure every"}],
    "add": [{"as": "heat", "input": "system_temperature", "period": {"answer": "every"}}],
    "dashboard": {
        "rows": [
            {"height": 6, "widgets": [{"kind": "gauge", "options": {"measurement": {"measurement": "heat.0"}}}]},
        ]
    },
}


def file(value):
    return f'"""What it is."""\n\nBLUEPRINT = {value!r}\n'


def wrong(text):
    with pytest.raises(ModuleLoadError) as raised:
        read(text, "it.py")
    return [str(problem) for problem in raised.value.problems]


def with_changed(path, value):
    """The small one with one thing changed, by where it is: "add.0.period"."""
    found = copy.deepcopy(SMALL)
    *way, last = [int(one) if one.isdigit() else one for one in path.split(".")]
    holder = found
    for one in way:
        holder = holder[one]
    holder[last] = value
    return found


def problems(path, value):
    return " | ".join(str(problem) for problem in check_blueprint(with_changed(path, value)))


def test_a_file_is_read():
    found = read(file(SMALL), "it.py")
    assert (found.id, found.name, found.has_parts, found.source) == ("small", "Small", False, "custom")
    ((part, item),) = found.items_of([""])
    assert (part, item.name, item.kind, item.module, item.tried, item.optional) == (
        "", "heat", "input", "system_temperature", True, True,
    )  # fmt: skip
    assert [one["id"] for one in found.questions_of([])] == ["every"]
    assert found.parts[0].rows[0].widgets[0].kind == "gauge"
    assert found.modules == [("input", "system_temperature")]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("import os\nBLUEPRINT = {}", "Line 1: a Blueprint is only BLUEPRINT"),
        ("BLUEPRINT = {}\nprint(1)", "Line 2: a Blueprint is only BLUEPRINT"),
        ("BLUEPRINT = {}\nBLUEPRINT = {}", "Line 2: a Blueprint is only BLUEPRINT"),
        ("BLUEPRINT = dict(id=1)", "Line 1: only texts, numbers"),
        ("BLUEPRINT = {'id': [one for one in 'ab']}", "Line 1: only texts, numbers"),
        ("BLUEPRINT = {'id': f'{1}'}", "Line 1: only texts, numbers"),
        ("BLUEPRINT = {**{}}", "Line 1: only texts, numbers"),
        ("BLUEPRINT = {'id': -'a'}", "texts, numbers, lists and dicts only"),
        ("BLUEPRINT = {[]: 1}", "texts, numbers, lists and dicts only"),
        ("MODULE = {}", "a Blueprint is only BLUEPRINT"),
        ("'only this'", "no BLUEPRINT = {...}"),
        ("BLUEPRINT = {", "Line 1"),
        ("BLUEPRINT = " + "[" * 5000, "file"),
        ("BLUEPRINT = []", "BLUEPRINT is a dict"),
        ("#" * (FILE_MOST + 1), "more than 500 kB"),
        ("BLUEPRINT = {'id': '\\ud800'}", "half a character"),
    ],
)
def test_a_file_that_isnt_only_data_isnt_read(text, said):
    assert said in " ".join(wrong(text))


@pytest.mark.parametrize(
    ("path", "value", "said"),
    [
        ("id", "Not This", "lowercase letters"),
        ("name", " ", "This is needed"),
        ("autor", "me", "Is it misspelled?"),
        ("link", "javascript:alert(1)", "a web address"),
        ("link", "http", "a web address"),
        ("guide", "one text", "guide is a list"),
        ("requires_mycodo", "newest", "a version of Mycodo"),
        ("requires_mycodo", "99.0", "It's for Mycodo 99.0 or newer"),
        ("parts", [], "There's no field with this name here"),
        ("questions.0.type", "code", "can't be of the type code"),
        ("questions.0.type", "secret", "can't be of the type secret"),
        ("questions.0.type", "gpio", "Unknown option type 'gpio'"),
        ("questions.0.id", "heat", "Something else is called heat already"),
        ("questions.0.default", "often", "The default isn't a value this option accepts"),
        (
            "questions.0",
            {"id": "every", "type": "duration", "label": "Every", "min": 5, "default": 1},
            "The default isn't a value",
        ),
        ("add.0.as", "Heat!", "Say what it's called"),
        ("add.0.output", "gpio_output", "Say which module it is"),
        ("add.0.in", "heat", "only an Action does"),
        ("add.0.period", 0, "a number of seconds"),
        ("add.0.period", True, "a number of seconds"),
        ("add.0.period", {"answer": "often"}, "the id of a question"),
        ("add.0.if", {"answer": "every"}, "'equals': value"),
        ("add.0.if", {"answer": "often", "equals": 1}, "There's no question 'often'"),
        ("add.0.optional", "yes", "True or False"),
        ("add.0.options", {"host": "mqtt://192.0.2.7"}, "An address of somebody's own"),
        ("add.0.options", {"to": [{"mail": "someone@example.org"}]}, "An address of somebody's own"),
        ("add.0.options", {"zone": {"answer": "often"}}, "the id of a question"),
        ("dashboard.rows", {}, "A dashboard is"),
        ("dashboard.rows.0.height", 0, "A row is 1 to"),
        ("dashboard.rows.0.widgets", [], "widgets is a list"),
        ("dashboard.rows.0.widgets.0.kind", "spinner", "There's no such widget"),
        ("dashboard.rows.0.widgets.0.width", 25, "its share of the row"),
        ("dashboard.rows.0.widgets.0.options", {"measurement": {"measurement": "cold.0"}}, "is called 'cold'"),
        ("dashboard.rows.0.widgets.0.options", {"measurement": {"measurement": "heat"}}, "is named as heat.0"),
        ("dashboard.rows.0.widgets.0.options", {"measurement": {"measurement": "heat.²"}}, "is named as heat.0"),
        ("dashboard.rows.0.widgets.0.options", {"measurement": {"measurement": "heat.99999"}}, "is named as heat.0"),
        ("dashboard.rows.0.widgets.0.options", {"device": {"device": "heat.0"}}, "is named as heat"),
        ("dashboard.rows.0.widgets.0.options", {"channel": {"channel": "heat.0"}}, "isn't an Output"),
        ("dashboard.rows.0.widgets.0.options", {"needle": 1}, "This widget has no such option. It has: measurement"),
        ("dashboard.rows.0.widgets.0.options", {"measurement": {"state": "every"}}, "a question for a channel"),
        ("dashboard.rows.0.widgets.0.options", {"measurement": {"state": "heat.0"}}, "isn't an Output"),
        ("dashboard.rows.0.widgets.0.options", {"title_size": b"1"}, "text, a number, True, False, None"),
        ("dashboard.rows.0.widgets.0.phone", 1, "This is {'position': 1, 'height': 120"),
        ("dashboard.rows.0.widgets.0.phone", {"place": 1}, "no field with this name"),
        ("dashboard.rows.0.widgets.0.phone", {"position": 0}, "from 1 to 200"),
        ("dashboard.rows.0.widgets.0.phone", {"height": 20}, "from 50 to 2000"),
        ("dashboard.rows.0.widgets.0.phone", {"hidden": 1}, "True or False"),
        ("dashboard.rows.0.widgets.0.place", [0, 0, 4, 4], "no field with this name"),
        ("dashboard", {"widgets": []}, "each with its kind and its place"),
        ("dashboard", {"widgets": [{"kind": "text"}]}, "[column, row, width, height]"),
        ("dashboard", {"widgets": [{"kind": "text", "place": [0, 0, 4, True]}]}, "[column, row, width, height]"),
        ("dashboard", {"widgets": [{"kind": "text", "place": [21, 0, 4, 4]}]}, "The grid has 24 columns"),
        ("dashboard", {"widgets": [{"kind": "text", "place": [0, -1, 4, 4]}]}, "The grid has 24 columns"),
        (
            "dashboard",
            {"widgets": [{"kind": "text", "place": [0, 0, 4, 4]}, {"kind": "text", "place": [3, 3, 4, 4]}]},
            "widgets[1].place: Another widget is there already",
        ),
        ("dashboard", {"widgets": [], "rows": []}, "no field with this name"),
        ("add.0.channels", [1], "a dict by the number of the channel"),
        ("add.0.channels", {"0": {"name": "Pump"}}, "A channel is given by its number"),
        ("add.0.channels", {0: {"nam": "Pump"}}, "Is it misspelled?"),
        ("add.0.channels", {0: {"name": 3}}, "add[0].channels.0.name"),
        ("add.0.channels", {0: {"options": {"zone": {"answer": "often"}}}}, "the id of a question"),
        ("add.0.measurements", {0: {"options": {}}}, "There's no field with this name here"),
        ("add.0.measurements", {0: {"enabled": "no"}}, "True or False"),
    ],
)
def test_what_isnt_right_is_said_with_where_it_is(path, value, said):
    assert said in problems(path, value)


def test_parts_have_ids_of_their_own_and_share_whats_above_them():
    part = {"id": "boil", "name": "Boil", "add": [{"as": "load", "input": "system_cpu_load"}]}
    whole = {name: SMALL[name] for name in ("id", "name", "version", "description", "questions", "add")}
    found = read(file(whole | {"parts": [part, part | {"id": "chill", "add": []}]}), "it.py")
    assert found.has_parts and [one.id for one in found.parts] == ["boil", "chill"]
    assert [(part, item.name) for part, item in found.items_of(["boil"])] == [("", "heat"), ("boil", "load")]
    assert [(part, item.name) for part, item in found.items_of(["chill"])] == [("", "heat")]
    assert "an id of its own" in str(check_blueprint(whole | {"parts": [part, part]}))
    assert "parts is a list" in str(check_blueprint(whole | {"parts": "boil"}))
    assert "no field with this name" in str(check_blueprint(whole | {"parts": [part], "dashboard": {}}))


def test_a_part_uses_its_own_and_whats_for_all_parts():
    whole = {name: SMALL[name] for name in ("id", "name", "version", "description", "questions", "add")}
    asked = {"id": "city", "type": "text", "label": "City"}
    load = {"as": "load", "input": "system_cpu_load"}
    regulator = {"as": "control", "function": "pid"}

    def said(**second):
        first = {"id": "boil", "name": "Boil", "questions": [asked], "add": [load, regulator]}
        return str(check_blueprint(whole | {"parts": [first, {"id": "chill", "name": "Chill"} | second]}))

    other = {"as": "other", "input": "system_disk"}
    assert said(add=[other | {"options": {"path": {"answer": "every"}}}]) == "[]"
    assert "city is in another part" in said(add=[other | {"options": {"path": {"answer": "city"}}}])
    assert "city is in another part" in said(add=[other | {"if": {"answer": "city", "equals": "Ghent"}}])
    assert "control is in another part" in said(add=[{"as": "bell", "action": "wait", "in": "control"}])
    late = {"id": "late", "type": "text", "label": "Late", "show_if": {"option": "city", "equals": "Ghent"}}
    assert "city is in another part" in said(questions=[late], add=[other])
    gauge = {"kind": "gauge", "options": {"measurement": {"measurement": "load.0"}}}
    assert "load is in another part" in said(dashboard={"rows": [{"height": 6, "widgets": [gauge]}]})
    # What's for all parts can't count on one of them either
    above = whole | {"add": [other | {"options": {"path": {"answer": "city"}}}]}
    assert "city is in another part" in str(
        check_blueprint(above | {"parts": [{"id": "boil", "name": "Boil", "questions": [asked], "add": [load]}]})
    )


def test_a_question_for_equipment_has_no_default():
    probe = {"id": "probe", "type": "measurement", "label": "Probe", "default": {"measurement": "abc"}}
    assert "no default" in problems("questions", [SMALL["questions"][0], probe])


def test_what_nobody_expected_is_a_problem_of_that_file_only(tmp_path):
    (tmp_path / "bad.py").write_text("BLUEPRINT = 7")
    (tmp_path / "good.py").write_text(file(SMALL))
    (tmp_path / "zagain.py").write_text(file(SMALL))
    (tmp_path / "latin.py").write_bytes(b"BLUEPRINT = {'id': '\xe9'}")
    found = Blueprints()
    found.add_directory(tmp_path, "custom")
    assert [one.id for one in found.all()] == ["small"]
    said = {path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]: str(problems[0]) for path, problems in found.problems.items()}
    assert set(said) == {"bad.py", "zagain.py", "latin.py"}
    assert "already" in said["zagain.py"] and "can't be read" in said["latin.py"]


def test_the_ones_that_come_with_mycodo_are_right():
    found, registry = Blueprints.with_builtin(), Registry.with_builtin()
    assert found.problems == {} and registry.problems == {}
    assert found.find("system_measurements") is not None
    for blueprint in found.all():
        for kind, module_id in blueprint.modules:
            assert registry.find(kind, module_id) is not None, module_id
        for part in blueprint.parts:
            assert all(widget.kind in WIDGETS for row in part.rows for widget in row.widgets)
        for _, item in blueprint.items_of([part.id for part in blueprint.parts]):
            assert item.about, f"{item.name} doesn't say what it's there for"


def test_a_folder_of_ones_own(tmp_path):
    folder = tmp_path / "own"
    found = Blueprints.with_builtin(folder)
    there = {one.id for one in found.all()}
    text = file(SMALL)
    saved = found.save(text)
    assert (saved.id, saved.source, found.text_of(saved)) == ("small", "custom", text)
    assert (folder / "small.py").read_text(encoding="utf-8") == text and list(folder.glob(".*")) == []
    # Another program with the same folder has it too, also what was put there by hand
    other = Blueprints.with_builtin(folder)
    (folder / "by_hand.py").write_text(file(SMALL | {"id": "by_hand", "name": "By hand"}), encoding="utf-8")
    (folder / "broken.py").write_text("BLUEPRINT = 7", encoding="utf-8")
    for each in (found, other):
        assert {one.id for one in each.all()} == there | {"small", "by_hand"}
        assert [path.rsplit("broken", 1)[-1] for path in each.problems] == [".py"]
    with pytest.raises(IsThere) as error:
        found.save(file(SMALL | {"name": "Another"}))
    assert error.value.blueprint.name == SMALL["name"]
    assert found.save(file(SMALL | {"name": "Another"}), replace=True).name == "Another"
    assert other.find("small").name == "Another"
    # A changed file is read again, and one that's gone isn't there
    (folder / "by_hand.py").write_text(file(SMALL | {"id": "by_hand", "name": "Changed by hand"}), encoding="utf-8")
    assert found.find("by_hand").name == "Changed by hand"
    (folder / "broken.py").unlink()
    assert found.problems == {}
    found.delete("small")
    assert other.find("small") is None and not (folder / "small.py").exists()
    with pytest.raises(CantSave, match="no such"):
        found.delete("small")


def test_what_comes_with_mycodo_stays(tmp_path):
    found = Blueprints.with_builtin(tmp_path)
    with pytest.raises(CantSave, match="comes with Mycodo"):
        found.save(file(SMALL | {"id": "system_measurements"}), replace=True)
    with pytest.raises(CantSave, match="comes with Mycodo"):
        found.delete("system_measurements")
    # Nor does one that's put there by hand take its place
    (tmp_path / "mine.py").write_text(file(SMALL | {"id": "system_measurements"}), encoding="utf-8")
    assert found.find("system_measurements").source == "builtin" and len(found.problems) == 1
    with pytest.raises(CantSave, match="no folder"):
        Blueprints().save(file(SMALL))


def test_a_file_that_cant_be_read_isnt_written_over(tmp_path):
    found = Blueprints(tmp_path)
    (tmp_path / "small.py").write_text("BLUEPRINT = {", encoding="utf-8")
    assert found.save(file(SMALL)).path.name == "small-2.py"
    assert (tmp_path / "small.py").read_text(encoding="utf-8") == "BLUEPRINT = {"
    blocked = Blueprints(tmp_path / "small.py")
    with pytest.raises(CantSave, match="can't be saved"):
        blocked.save(file(SMALL))
    assert blocked.all() == []


def test_no_endless_number_of_files(tmp_path, monkeypatch):
    monkeypatch.setattr(blueprints, "FILES_MOST", 2)
    found = Blueprints(tmp_path)
    for name in ("one", "two"):
        found.save(file(SMALL | {"id": name}))
    with pytest.raises(CantSave, match="2 Blueprints of your own at most"):
        found.save(file(SMALL | {"id": "three"}))
    assert found.save(file(SMALL | {"id": "two", "name": "Again"}), replace=True).name == "Again"
