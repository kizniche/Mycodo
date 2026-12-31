"""The methods service: schedules and programs as they're stored, checked and changed."""

import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text

from mycodo import methods
from mycodo.db import Method, Reference
from mycodo.services import DeviceService, InUse, NotAllowed, NotFound, ServiceError
from mycodo.services.methods import InvalidMethod, MethodService


@pytest.fixture
def service(database, registry):
    return MethodService(database, registry)


@pytest.fixture
def day(service):
    """20 from 08:00, 15 from 20:00."""
    made = service.add("schedule", "Day and night", {"kind": "temperature"})
    service.add_row(made.id, {"time": "08:00:00", "value": 20})
    return service.add_row(made.id, {"time": "20:00:00", "value": 15})


@pytest.fixture
def grow(service, day):
    """Two steps: a day at 18, then four days that follow the day and night."""
    made = service.add("program", "Grow", {"kind": "temperature"})
    service.add_row(made.id, {"name": "Sprout", "length": 86400, "value": 18})
    return service.add_row(
        made.id, {"name": "Grow", "length": 4, "counted": "days", "does": "follow", "schedule": day.id}
    )


def references(database):
    with database.read() as session:
        rows = session.scalars(select(Reference).order_by(Reference.id))
        return [(row.from_method_id, row.option, row.to_method_id) for row in rows]


def test_a_new_method_has_its_settings_and_is_the_last(service):
    first = service.add("schedule", " Lights ")
    second = service.add("program", "Cure", {"repeat": "times", "times": 3})
    assert (first.type, first.name, first.rows, first.laid, first.fault) == ("schedule", "Lights", (), (), "")
    assert first.settings["cycle"] == "day"
    assert first.settings["on_off"] is False
    assert "laid" not in first.settings
    assert (second.settings["repeat"], second.settings["times"]) == ("times", 3)
    assert [one.name for one in service.all()] == ["Lights", "Cure"]
    assert service.get(second.id) == second


def test_what_is_stored_comes_back_the_same(service, day):
    assert [row.options["time"] for row in day.rows] == ["08:00:00", "20:00:00"]
    assert [row.options["value"] for row in day.rows] == [20.0, 15.0]
    assert day.rows[0].options["then"] == "stay"
    assert service.get(day.id) == day


def test_on_stays_on_and_one_becomes_a_number(service):
    lights = service.add("schedule", "Lights", {"on_off": True})
    lights = service.add_row(lights.id, {"time": "06:00:00", "value": True})
    assert lights.rows[0].options["value"] is True
    with pytest.raises(InvalidMethod, match="Point 2") as refused:
        service.add_row(lights.id, {"time": "22:00:00", "value": 1})
    assert refused.value.row == 2
    assert len(service.get(lights.id).rows) == 1
    number = service.add("schedule", "Number")
    number = service.add_row(number.id, {"value": 1})
    assert number.rows[0].options["value"] == 1.0
    assert isinstance(number.rows[0].options["value"], float)
    with pytest.raises(InvalidMethod, match="Point 2") as refused:
        service.add_row(number.id, {"time": "01:00:00", "value": True})
    assert refused.value.row == 2


def test_what_is_not_a_setting_is_refused_in_words(service, day):
    with pytest.raises(InvalidMethod, match="'colour' isn't one of its settings"):
        service.add("schedule", "X", {"colour": "red"})
    with pytest.raises(InvalidMethod, match="cycle: one of 'once', 'day', 'week', 'month', 'year', 'every'"):
        service.change(day.id, settings={"cycle": "daily"})
    with pytest.raises(InvalidMethod, match="lowest: a number"):
        service.change(day.id, settings={"lowest": "cold"})
    with pytest.raises(InvalidMethod, match="start") as refused:
        service.change(day.id, settings={"start": "2026-01-01T00:00:00"})
    assert refused.value.row is None
    with pytest.raises(InvalidMethod, match="Point 2: 'colour' isn't one of its settings") as refused:
        service.change_row(day.id, day.rows[1].id, {"colour": "red"})
    assert refused.value.row == 2
    with pytest.raises(InvalidMethod, match="Point 3: value: a number, on or off, or nothing") as refused:
        service.add_row(day.id, {"time": "22:00:00", "value": "warm"})
    assert refused.value.row == 3
    with pytest.raises(InvalidMethod, match="changed by itself"):
        service.change(day.id, settings={"laid": []})
    with pytest.raises(ServiceError, match="a schedule or a program"):
        service.add("daily", "X")
    with pytest.raises(ServiceError, match="needs a name"):
        service.add("schedule", "  ")
    with pytest.raises(ServiceError, match="at most 100"):
        service.change(day.id, name="x" * 101)
    assert service.get(day.id) == day


def test_the_calculation_says_what_cannot_be_used(service, day):
    with pytest.raises(InvalidMethod, match="Point 3 is at") as refused:
        service.add_row(day.id, {"time": "12:00:00", "value": 18})
    assert refused.value.row == 3
    middle = service.add_row(day.id, {"time": "12:00:00", "value": 18}, after=day.rows[0].id)
    assert [row.options["value"] for row in middle.rows] == [20.0, 18.0, 15.0]
    with pytest.raises(InvalidMethod, match="Choose a kind of measurement"):
        service.change(day.id, settings={"kind": "warmth"})
    with pytest.raises(InvalidMethod, match="a weekday is one of seven"):
        week = service.add("schedule", "Week", {"cycle": "week"})
        service.add_row(week.id, {"weekday": 9, "value": 1})


def test_settings_that_are_given_change_and_the_rest_stay(service, day):
    changed = service.change(day.id, name="Days", settings={"lowest": 10, "highest": 30})
    assert changed.name == "Days"
    assert (changed.settings["lowest"], changed.settings["highest"], changed.settings["kind"]) == (
        10,
        30,
        "temperature",
    )
    assert changed.rows == day.rows
    changed = service.change_row(day.id, day.rows[0].id, {"value": 22, "then": "line"})
    assert changed.rows[0].options == day.rows[0].options | {"value": 22.0, "then": "line"}


def test_points_are_added_moved_and_deleted(service):
    made = service.add("schedule", "Any", {"cycle": "every", "length": 3600})
    for value in (1, 2, 3):
        made = service.add_row(made.id, {"value": value, "after": 0})
    one, two, three = (row.id for row in made.rows)
    first = service.add_row(made.id, {"value": 0}, after=None)
    assert [row.options["value"] for row in first.rows] == [0.0, 1.0, 2.0, 3.0]
    moved = service.move_row(made.id, three, None)
    assert [row.options["value"] for row in moved.rows] == [3.0, 0.0, 1.0, 2.0]
    moved = service.move_row(made.id, three, two)
    assert [row.options["value"] for row in moved.rows] == [0.0, 1.0, 2.0, 3.0]
    with pytest.raises(NotAllowed):
        service.move_row(made.id, one, one)
    with pytest.raises(NotFound):
        service.move_row(made.id, one, "nothing")
    with pytest.raises(NotFound):
        service.delete_row(made.id, "nothing")
    left = service.delete_row(made.id, two)
    assert [row.options["value"] for row in left.rows] == [0.0, 1.0, 3.0]
    with pytest.raises(NotFound):
        service.get("nothing")


def test_a_steps_id_is_its_rows_id_and_these_are_its_steps_keeps_it(service, grow):
    sprout, growing = grow.rows
    built, held = service.built(grow.id)
    assert [step.id for step in built.steps] == [sprout.id, growing.id]
    assert list(held) == [growing.options["schedule"]]
    changed = service.set_rows(
        grow.id,
        [
            {"name": "Soak", "length": 3600, "value": 25},
            {"id": growing.id, **growing.options, "name": "Vegetative"},
        ],
    )
    assert [row.options["name"] for row in changed.rows] == ["Soak", "Vegetative"]
    assert changed.rows[1].id == growing.id
    assert changed.rows[0].id not in (sprout.id, growing.id)
    with pytest.raises(InvalidMethod, match="Step 1 has an ID that isn't one of this method's") as refused:
        service.set_rows(grow.id, [{"id": sprout.id, "length": 60, "value": 1}])
    assert refused.value.row == 1
    with pytest.raises(InvalidMethod, match="Step 2") as refused:
        service.set_rows(grow.id, [{"length": 60, "value": 1}, {"length": -1, "value": 1}])
    assert refused.value.row == 2
    assert service.get(grow.id) == changed


def test_a_step_that_does_not_follow_names_no_schedule(service, database, grow, day):
    assert (grow.id, f"step.{grow.rows[1].id}", day.id) in references(database)
    changed = service.change_row(grow.id, grow.rows[1].id, {"does": "stay", "value": 21})
    assert changed.rows[1].options["schedule"] == ""
    assert references(database) == []
    with pytest.raises(InvalidMethod, match="Step 1 follows a schedule, and none is picked"):
        service.change_row(grow.id, grow.rows[0].id, {"does": "follow"})
    with pytest.raises(InvalidMethod, match="Step 1: the schedule isn't there any more"):
        service.change_row(grow.id, grow.rows[0].id, {"does": "follow", "schedule": "nothing"})


def test_a_method_is_laid_over_another(service, database, day):
    factor = service.add("schedule", "Factor", {"cycle": "once"})
    laid = service.lay(day.id, "times", factor.id)
    entry = laid.laid[0]
    assert (entry.how, entry.method, entry.method_name, entry.finished) == ("times", factor.id, "Factor", "last")
    assert references(database) == [(day.id, f"laid.{entry.id}", factor.id)]
    changed = service.change_laid(day.id, entry.id, finished="finished")
    assert (changed.laid[0].id, changed.laid[0].how, changed.laid[0].finished) == (entry.id, "times", "finished")
    with pytest.raises(InvalidMethod, match="Entry 1: 'Factor' has to give differences of the same kind to shift by"):
        service.change_laid(day.id, entry.id, how="plus")
    with pytest.raises(InvalidMethod, match="Entry 1: how"):
        service.change_laid(day.id, entry.id, how="minus")
    with pytest.raises(InvalidMethod, match="Entry 2: a method can't be laid over itself") as refused:
        service.lay(day.id, "times", day.id)
    assert refused.value.row == 2
    other = service.add("schedule", "Other", {"cycle": "once"})
    service.lay(other.id, "times", factor.id)
    with pytest.raises(InvalidMethod, match="leads back to itself"):
        service.lay(factor.id, "times", other.id)
    service.delete(other.id)
    with pytest.raises(NotFound):
        service.lay(day.id, "plus", "nothing")
    with pytest.raises(NotFound):
        service.unlay(day.id, "nothing")
    assert [(use.owner_kind, use.owner_name, use.option) for use in service.used_by(factor.id)] == [
        ("method", "Day and night", "laid over it")
    ]
    assert service.unlay(day.id, entry.id).laid == ()
    assert references(database) == []
    assert service.used_by(factor.id) == []


def test_what_is_used_cannot_be_deleted_and_what_it_holds_stays(service, database, grow, day):
    with pytest.raises(InUse, match="Day and night is used by Grow") as refused:
        service.delete(day.id)
    assert [use.owner_id for use in refused.value.uses] == [grow.id]
    service.delete(grow.id)
    assert [one.name for one in service.all()] == ["Day and night"]
    assert references(database) == []
    with database.read() as session:
        assert session.execute(text("SELECT count(*) FROM method_step")).scalar_one() == 2
    service.delete(day.id)
    assert service.all() == []
    with pytest.raises(NotFound):
        service.delete(day.id)


def test_what_its_values_are_cannot_change_while_something_uses_it(service, grow, day):
    with pytest.raises(NotAllowed, match="can't be changed while something uses it: Grow"):
        service.change(day.id, settings={"kind": "humidity"})
    with pytest.raises(NotAllowed, match="Grow"):
        service.change(day.id, settings={"difference": True})
    # What it gives isn't what its values are
    assert service.change(day.id, settings={"lowest": 5, "kind": "temperature"}).settings["lowest"] == 5
    # The one that holds it gives the same values as what it holds, or it's refused
    with pytest.raises(InvalidMethod, match="Step 2: 'Day and night' gives other values than the program"):
        service.change(grow.id, settings={"kind": "humidity"})
    service.delete(grow.id)
    assert service.change(day.id, settings={"kind": "humidity"}).settings["kind"] == "humidity"


def test_a_function_uses_a_method(service, database, registry, tmp_path, day):
    devices = DeviceService(database, registry, sys=tmp_path / "sys")
    regulator = devices.add("function", "test_regulator", name="Regulator")
    devices.update(regulator.id, options=regulator.options | {"method": {"method": day.id}})
    assert [(use.owner_kind, use.owner_name, use.option) for use in service.used_by(day.id)] == [
        ("device", "Regulator", "method")
    ]
    with pytest.raises(InUse, match="Day and night is used by Regulator"):
        service.delete(day.id)
    with pytest.raises(NotAllowed, match="Regulator"):
        service.change(day.id, settings={"on_off": True})
    assert len(service.add_row(day.id, {"time": "22:00:00", "value": 12}).rows) == 3


def test_one_that_was_unsound_already_does_not_stop_a_change_to_what_it_holds(service, database, day):
    factor = service.add("schedule", "Factor", {"cycle": "once"})
    service.lay(day.id, "times", factor.id)
    with database.write() as session:
        # As a restored database can have it: what's on and off has no kind, and can't be scaled
        row = session.get(Method, day.id)
        row.options = row.options | {"on_off": True}
    assert service.get(day.id).fault == "On and off is no kind of measurement, and has no differences"
    changed = service.add_row(factor.id, {"at": "2027-01-01T00:00:00", "value": 2})
    assert len(changed.rows) == 1 and changed.fault == ""


def test_a_copy_has_new_ids_and_holds_the_same(service, database, grow, day):
    factor = service.add("schedule", "Factor", {"cycle": "once", "kind": "temperature", "difference": True})
    grow = service.lay(grow.id, "plus", factor.id)
    copied = service.copy(grow.id)
    assert copied.name == "Grow (copy)"
    assert copied.id != grow.id
    assert [row.options for row in copied.rows] == [row.options for row in grow.rows]
    assert not {row.id for row in copied.rows} & {row.id for row in grow.rows}
    assert copied.laid[0].method == factor.id and copied.laid[0].id != grow.laid[0].id
    assert copied.settings == grow.settings
    assert sorted(use.owner_name for use in service.used_by(day.id)) == ["Grow", "Grow (copy)"]
    assert service.copy(day.id, "Nights").name == "Nights"
    assert [one.name for one in service.all()] == ["Day and night", "Grow", "Factor", "Grow (copy)", "Nights"]


def test_one_that_is_not_stored_as_a_method_shows_why_and_the_rest_is_listed(service, database, day):
    with database.write() as session:
        session.add(Method(type="schedule", name="Old", position=5, options={"cycle": "daily"}))
    listed = {one.name: one for one in service.all()}
    assert "cycle: one of" in listed["Old"].fault
    assert listed["Day and night"].fault == ""
    with pytest.raises(InvalidMethod):
        service.built(listed["Old"].id)
    assert listed["Old"].id not in service.every()
    # It can be put right, and deleted
    assert service.change(listed["Old"].id, settings={"cycle": "day"}).fault == ""
    service.delete(listed["Old"].id)


def test_what_is_built_is_what_the_calculation_takes(service, grow, day):
    built, held = service.built(day.id)
    assert held == {}
    noon = datetime.datetime(2027, 3, 1, 12, tzinfo=ZoneInfo("UTC"))
    assert methods.value(built, noon).value == 20.0
    assert methods.value(built, noon.replace(hour=23)).value == 15.0
    program, held = service.built(grow.id)
    record = methods.begin(noon.astimezone(datetime.UTC))
    place = methods.place(program, record, noon + datetime.timedelta(days=1, hours=11))
    assert methods.value(program, noon + datetime.timedelta(days=1, hours=11), place=place, methods=held).value == 15.0
    assert set(service.every()) == {day.id, grow.id}


def test_a_method_has_at_most_a_thousand_points(service):
    made = service.add("schedule", "Long", {"cycle": "every", "length": 100000})
    with pytest.raises(InvalidMethod, match="1000"):
        service.set_rows(made.id, [{"value": 1, "after": index} for index in range(1001)])
    assert len(service.set_rows(made.id, [{"value": 1, "after": index} for index in range(1000)]).rows) == 1000


def test_a_point_is_changed_and_moved_in_one_change(service, day):
    morning, evening = (row.id for row in day.rows)
    # Neither half can be done by itself
    with pytest.raises(InvalidMethod, match="Point 2 is at"):
        service.change_row(day.id, evening, {"time": "03:00:00"})
    with pytest.raises(InvalidMethod, match="Point 2 is at"):
        service.move_row(day.id, evening, None)
    both = service.change_row(day.id, evening, {"time": "03:00:00"}, after=None)
    assert [(row.id, row.options["time"]) for row in both.rows] == [(evening, "03:00:00"), (morning, "08:00:00")]
    # One that's refused changes nothing, the options neither
    with pytest.raises(NotFound):
        service.change_row(day.id, evening, {"value": 1}, after="nothing")
    assert service.get(day.id) == both


def test_what_uses_a_method_says_where_as_a_person_finds_it(service, grow, day):
    assert [(use.owner_name, use.option) for use in service.used_by(day.id)] == [("Grow", "step 2, Grow")]
    service.change_row(grow.id, grow.rows[1].id, {"name": ""})
    service.add_row(grow.id, {"length": 60, "value": 1}, after=None)
    assert [use.option for use in service.used_by(day.id)] == ["step 3"]


def test_a_value_has_to_be_said_and_nothing_is_one(service, day, grow):
    with pytest.raises(InvalidMethod, match="Point 3: value is missing: a number, on or off, or null") as refused:
        service.add_row(day.id, {"time": "22:00:00"})
    assert refused.value.row == 3
    assert service.add_row(day.id, {"time": "22:00:00", "value": None}).rows[2].options["value"] is None
    with pytest.raises(InvalidMethod, match="Step 3: value is missing") as refused:
        service.add_row(grow.id, {"length": 60})
    assert refused.value.row == 3
    with pytest.raises(InvalidMethod, match="Step 1: value is missing"):
        service.set_rows(grow.id, [{"length": 60, "does": "line"}])
    assert service.add_row(grow.id, {"length": 60, "value": None}).rows[2].options["value"] is None
    # A step that follows a schedule has none to say
    assert service.get(grow.id).rows[1].options["value"] is None


def test_a_new_method_is_the_last_after_one_was_deleted(service):
    first, second, third = (service.add("schedule", name) for name in ("B", "C", "A"))
    service.delete(first.id)
    service.add("schedule", "Aa")
    service.copy(second.id, "Ab")
    assert [one.name for one in service.all()] == ["C", "A", "Aa", "Ab"]


def test_one_that_is_wrong_in_two_places_is_mended_a_part_at_a_time(service, database):
    with database.write() as session:
        old = Method(type="schedule", name="Old", options={"cycle": "daily"})
        session.add(old)
        session.flush()
        session.execute(
            text("INSERT INTO method_step (id, method_id, position, options) VALUES ('p', :id, 0, :options)"),
            {"id": old.id, "options": '{"colour": "red"}'},
        )
        old_id = old.id
    assert "cycle: one of" in service.get(old_id).fault
    renamed = service.change(old_id, name="Older")
    assert renamed.name == "Older" and "cycle: one of" in renamed.fault
    half = service.change(old_id, settings={"cycle": "day"})
    # Its settings are right now, and its point isn't yet
    assert half.settings["cycle"] == "day" and half.fault.startswith("Point 1: ")
    # What's written is still checked by itself
    with pytest.raises(InvalidMethod, match="cycle: one of"):
        service.change(old_id, settings={"cycle": "hourly"})
    mended = service.set_rows(old_id, [{"time": "08:00:00", "value": 20}])
    assert mended.fault == ""
    # Sound again, it can't be made unsound
    with pytest.raises(InvalidMethod, match="Point 2 is at"):
        service.add_row(old_id, {"time": "07:00:00", "value": 1})


def test_whole_numbers_are_whole_numbers_and_too_many_rows_are_counted_first(service):
    week = service.add("schedule", "Week", {"cycle": "week"})
    for wrong in (True, "3", 2.0):
        with pytest.raises(InvalidMethod, match="Point 1: weekday"):
            service.add_row(week.id, {"weekday": wrong, "value": 1})
    with pytest.raises(InvalidMethod, match="week_begins"):
        service.change(week.id, settings={"week_begins": "1"})
    program = service.add("program", "P")
    with pytest.raises(InvalidMethod, match="times"):
        service.change(program.id, settings={"repeat": "times", "times": True})
    # Not one of them is looked at: none is what a step is
    with pytest.raises(InvalidMethod, match="It has 1001 steps; the most is 1000") as refused:
        service.set_rows(program.id, [{"nothing": "right"}] * 1001)
    assert refused.value.row is None


def test_while_mending_a_step_cannot_follow_a_schedule_that_is_not_there(service, database, grow, day):
    with database.write() as session:
        # Unsound, as a restored database can have it: a length below nothing
        session.execute(
            text("UPDATE method_step SET options = json_set(options, '$.length', -5) WHERE id = :id"),
            {"id": grow.rows[0].id},
        )
    assert service.get(grow.id).fault.startswith("Step 1 needs a length")
    with pytest.raises(InvalidMethod, match="Step 2: the schedule isn't there any more") as refused:
        service.change_row(grow.id, grow.rows[1].id, {"schedule": "nothing"})
    assert refused.value.row == 2
    with pytest.raises(InvalidMethod, match="Step 3 follows a schedule, and none is picked"):
        service.add_row(grow.id, {"length": 60, "does": "follow"})
    assert references(database) == [(grow.id, f"step.{grow.rows[1].id}", day.id)]
    # What's wrong with it otherwise is still taken, and it's mended
    assert service.change_row(grow.id, grow.rows[1].id, {"name": "Later"}).fault.startswith("Step 1 needs a length")
    assert service.change_row(grow.id, grow.rows[0].id, {"length": 60}).fault == ""


def test_a_step_that_stops_following_has_to_say_its_value(service, grow):
    following = grow.rows[1].id
    with pytest.raises(InvalidMethod, match="Step 2: value is missing") as refused:
        service.change_row(grow.id, following, {"does": "stay"})
    assert refused.value.row == 2
    assert service.change_row(grow.id, following, {"does": "stay", "value": None}).rows[1].options["value"] is None
    # One that stays and has its value keeps it when something else of it changes
    assert service.change_row(grow.id, grow.rows[0].id, {"name": "Seed"}).rows[0].options["value"] == 18.0


def test_a_unit_is_only_for_showing_and_goes_with_the_kind(service, day):
    changed = service.change(day.id, settings={"unit": "fahrenheit"})
    assert (changed.settings["unit"], changed.rows) == ("fahrenheit", day.rows)
    with pytest.raises(InvalidMethod, match="Its values can't be shown in that unit"):
        service.change(day.id, settings={"unit": "percent"})
    # Another kind has other units
    service.set_rows(day.id, [])
    assert service.change(day.id, settings={"kind": "humidity"}).settings["unit"] == ""
    assert service.units_for("temperature")[0] == "celsius"
    assert "fahrenheit" in service.units_for("temperature", difference=True)


def test_rows_are_tried_without_saving_them(service, day, grow):
    made, held, wrong = service.tried(day.id, [{"time": "10:00", "value": 5}])
    assert ([point.value for point in made.points], held, wrong) == ([5], {}, None)
    # A program's comes with the schedules its steps follow
    steps = [{"length": 60, "does": "follow", "schedule": day.id}]
    _, held, wrong = service.tried(grow.id, steps)
    assert (list(held), wrong) == ([day.id], None)
    # One that can be read and not used says why, and one that can't be read is refused
    _, _, wrong = service.tried(grow.id, [{"length": 60, "does": "follow", "schedule": "gone"}])
    assert (wrong.row, "isn't there" in str(wrong)) == (1, True)
    with pytest.raises(InvalidMethod) as refused:
        service.tried(day.id, [{"time": "10:00", "value": 5}, {"time": "25:00", "value": 5}])
    assert refused.value.row == 2
    assert (service.get(day.id), service.get(grow.id)) == (day, grow)


def test_a_cycle_changes_together_with_its_points(service, day):
    # Points without a date can't be of one that runs once, so neither can change alone
    with pytest.raises(InvalidMethod):
        service.change(day.id, settings={"cycle": "once"})
    changed = service.change(day.id, settings={"cycle": "once"}, rows=[{"at": "2026-06-01T08:00", "value": 3}])
    assert (changed.settings["cycle"], len(changed.rows), changed.fault) == ("once", 1, "")
    # What's wrong with one stops both
    with pytest.raises(InvalidMethod):
        service.change(day.id, name="Other", settings={"cycle": "day"}, rows=[{"time": "x", "value": 1}])
    assert service.get(day.id) == changed


# A program's other values, and how its steps end

BREW = {
    "kind": "temperature",
    "others": [
        {"name": "Hot water", "kind": "temperature", "unit": "fahrenheit"},
        {"name": " Pumpe für Würze ", "on_off": True},
        {"name": "Power", "kind": "duty_cycle", "unit": "celsius"},
        {"name": "Hot  water!"},
        {"name": "%"},
    ],
}


def test_a_programs_other_values_have_ids_from_their_names(service):
    made = service.add("program", "Brew", BREW)
    others = made.settings["others"]
    assert [one["id"] for one in others] == ["hot_water", "pumpe_für_würze", "power", "hot_water_2", "value"]
    assert others[1]["name"] == "Pumpe für Würze"
    # A unit that isn't one of its kind's is none
    assert [one["unit"] for one in others[:3]] == ["fahrenheit", "", ""]
    renamed = service.change(made.id, settings={"others": [others[0] | {"name": "Sparge"}, *others[1:]]})
    assert renamed.settings["others"][0] == others[0] | {"name": "Sparge"}
    assert [one["id"] for one in service.copy(made.id).settings["others"]] == [one["id"] for one in others]
    program, _ = service.built(made.id)
    # As for the program's own, a temperature has a degree that's close enough
    assert [one.near for one in program.others] == [1.0, None, None, None, None]


def test_a_step_with_other_values_and_an_ending_of_its_own(service):
    made = service.add("program", "Brew", BREW)
    step = {
        "name": "Strike",
        "value": 66,
        "counts": "near",
        "by": "hot_water",
        "side": "above",
        "others": {"hot_water": 78, "pumpe_für_würze": True, "power": None},
        "longest": 5400,
        "then": "stop",
        "attended": True,
        "tasks": [{"text": "It's hot", "ends": True}],
    }
    found = service.add_row(made.id, step)
    [row] = found.rows
    # What gives nothing isn't kept: a value that's added later gives nothing either
    assert row.options["others"] == {"hot_water": 78.0, "pumpe_für_würze": True}
    program, _ = service.built(made.id)
    built = program.steps[0]
    assert (built.by, built.side, built.longest, built.then) == ("hot_water", "above", 5400.0, "stop")
    assert built.attended and built.tasks[0].ends and dict(built.others) == row.options["others"]
    for wrong in ({"by": "gone"}, {"others": {"gone": 3}}, {"others": {"hot_water": True}}, {"then": "next"}):
        with pytest.raises(InvalidMethod) as refused:
            service.change_row(made.id, row.id, wrong)
        assert refused.value.row == 1
    with pytest.raises(InvalidMethod, match="kind of measurement"):
        service.change(made.id, settings={"others": [*found.settings["others"], {"name": "No", "kind": "nonsense"}]})
    # One that's taken away goes out of the steps, except where a step waits for it
    others = found.settings["others"]
    left = service.change(made.id, settings={"others": [others[0]]})
    assert left.rows[0].options["others"] == {"hot_water": 78.0}
    with pytest.raises(InvalidMethod) as refused:
        service.change(made.id, settings={"others": []})
    assert refused.value.row == 1


def test_a_program_from_before_there_were_any(service, database):
    made = service.add("program", "Old", {"kind": "temperature"})
    made = service.add_row(made.id, {"name": "Mash", "length": 3600, "value": 66})
    before, _ = service.built(made.id)
    with database.write() as session:
        row = session.get_one(Method, made.id)
        row.options = {key: value for key, value in row.options.items() if key != "others"}
        new = ("others", "by", "side", "longest", "then", "attended")
        for step in row.steps:
            step.options = {key: value for key, value in step.options.items() if key not in new}
    assert service.built(made.id)[0] == before
