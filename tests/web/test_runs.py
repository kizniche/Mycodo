# The fixtures of other files are used by name
# ruff: noqa: F811
"""Where runs and what goes by them stand, on the pages of a program and of a run."""

import re
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.db import DeviceState
from mycodo.services import DeviceService
from mycodo.services.devices import METHOD_KEY
from mycodo.web.daemon import DaemonRefused
from mycodo.web.devices import chooses_devices
from tests.web.test_devices import client, daemon, log_in, token  # noqa: F401
from tests.web.test_methods import HTMX, day, fields, grow, methods, said, settings, table  # noqa: F401

LAMP = """
from mycodo.module import Function

MODULE = {
    "kind": "function", "id": "lamp", "name": "Lamp", "period": 10,
    "options": [
        {"id": "plan", "type": "method", "label": "Follows", "by": "plan_run"},
        {"id": "plan_run", "type": "device", "kinds": ["function"], "modules": ["run_program"], "reads": True,
         "label": "Run by"},
    ],
}


class Lamp(Function):
    def run(self):
        pass
"""


@pytest.fixture
def devices(client, database, write_module):
    client.registry.add_file(write_module(LAMP, "lamp.py"), "builtin")
    return DeviceService(database, client.registry)


@pytest.fixture
def begun(client, database, devices, grow):
    """A run of the program that began so many days ago."""

    def begun(days, name="Grow run", method=grow):
        run = devices.add("function", "run_program", name=name)
        devices.update(run.id, options={"program": {"method": method.id}}, enabled=True)
        start = datetime.now(UTC) - timedelta(days=days, hours=1)
        kept = {"method": method.id, "start": start.isoformat()}
        with database.write() as session:
            session.merge(DeviceState(device_id=run.id, key=METHOD_KEY + "program", value=kept))
        return run

    return begun


def reader(devices, method, run, name="Side tent"):
    lamp = devices.add("function", "lamp", name=name)
    options = {"plan": {"method": method.id}, "plan_run": {"device": run.id}}
    has = devices.get(run.id).options
    if has["program"] != {"method": method.id}:
        devices.update(run.id, options=has | {"in_step": [{"program": {"method": method.id}}]})
    return devices.update(lamp.id, options=options, enabled=True)


def test_a_programs_page_says_where_each_run_of_it_stands(client, devices, grow, begun):
    begun(11)
    begun(20, "Second run")
    asleep = devices.add("function", "run_program", name="Not yet")
    devices.update(asleep.id, options={"program": {"method": grow.id}})
    new = devices.add("function", "run_program", name="Just added")
    devices.update(new.id, options={"program": {"method": grow.id}}, enabled=True)

    page = client.get(f"/methods/{grow.id}").text
    listed = page[page.index('id="used-by"') :]
    rows = {name: row for row in listed.split("<tr>") for name in re.findall(r'href="/functions/[^"]*">([^<]*)', row)}
    assert "Day 12 of 42, Seedling, day 12 of 14, until" in rows["Grow run"]
    assert "Day 21 of 42, Vegetative, day 7 of 28, until" in rows["Second run"]
    # One that isn't active stands nowhere, and one the daemon hasn't begun yet says so
    assert "Day" not in rows["Not yet"] and "started" not in rows["Not yet"]
    assert "It hasn't started" in rows["Just added"].replace("&#39;", "'")
    # And on the drawing, each at its place
    drawn = page[page.index('<svg class="drawing"') :].split("</svg>")[0]
    assert re.findall(r'class="place[^>]*>([^<]*)<', drawn) == ["Grow run", "Second run"]
    left, right = (int(x) for x in re.findall(r'<line class="now" x1="(\d+)"', drawn))
    assert left < right


def test_a_schedules_page_has_no_place_to_say(client, devices, day, begun):
    begun(3)
    page = client.get(f"/methods/{day.id}")
    assert page.status_code == 200 and "Where it stands" not in page.text


def test_a_change_that_moves_a_run_is_shown_and_asked_about_before_its_saved(client, methods, grow, begun, daemon):
    run, second = begun(11), begun(20, "Second run")
    typed = table(client, grow) | {"row.0.length": "5"}

    # Saved without having seen it: nothing is, and the page says what it would do
    first = client.post(f"/methods/{grow.id}/rows", data=typed)
    assert first.status_code == 409 and "Not saved yet. It puts what uses it in another step" in said(first)
    assert methods.get(grow.id).rows[0].options["length"] == 14 and not daemon.reloaded
    text = " ".join(said(first).split())
    assert "Grow run: Day 12 of 42, Seedling, day 12 of 14" in text and "→ Day 6 of 33, Vegetative, day 1 of 28" in text
    # What stays in its step on its day is listed too: the program's days are others for it
    assert "Second run: Day 21 of 42, Vegetative, day 7 of 28" in text and "→ Day 12 of 33, Vegetative, day 7" in text
    seen = re.search(r'name="seen" value="([^"]*)" form="rows-form"', first.text)
    assert seen and run.id in seen[1] and second.id not in seen[1]

    # It was on the page: now it's saved
    again = client.post(f"/methods/{grow.id}/rows", data=typed | {"seen": seen[1]})
    assert again.status_code == 303 and methods.get(grow.id).rows[0].options["length"] == 5


def test_whoever_saw_it_as_it_was_drawn_isnt_asked_again(client, methods, grow, begun):
    begun(11)
    typed = table(client, grow) | {"row.0.length": "5"}
    drawn = client.post(f"/methods/{grow.id}/rows", data=typed | {"do": "draw"}, headers=HTMX)
    seen = re.search(r'name="seen" value="([^"]*)"', drawn.text)[1]
    # Another change since, by which it'd be somewhere else: that wasn't seen
    other = client.post(f"/methods/{grow.id}/rows", data=typed | {"seen": seen, "row.1.length": "0"})
    assert other.status_code in (400, 409)
    assert client.post(f"/methods/{grow.id}/rows", data=typed | {"seen": seen}).status_code == 303


def test_a_change_that_leaves_every_run_in_its_step_is_saved_at_once(client, methods, grow, begun):
    begun(11)
    typed = table(client, grow) | {"row.0.length": "20", "row.0.value": "23"}
    drawn = client.post(f"/methods/{grow.id}/rows", data=typed | {"do": "draw"}, headers=HTMX)
    assert "Seedling, day 12 of 20" in drawn.text and 'name="seen"' not in drawn.text
    # Which days each step is on goes with the drawing
    assert '<div class="small muted" id="span-1" hx-swap-oob="true">day 21 to 48</div>' in drawn.text
    assert client.post(f"/methods/{grow.id}/rows", data=typed).status_code == 303


def test_a_step_thats_taken_away_under_a_run_is_asked_about(client, methods, grow, begun):
    begun(11)
    drawn = client.post(f"/methods/{grow.id}/rows", data=table(client, grow) | {"do": "remove.0"}, headers=HTMX)
    assert "Vegetative, day 1 of 28" in drawn.text and 'name="seen"' in drawn.text


def test_settings_that_finish_a_run_are_asked_about(client, methods, grow, begun):
    begun(11)
    typed = settings(client, grow) | {"repeat": "for", "lasts": "10", "lasts_unit": "days"}
    asked = client.post(f"/methods/{grow.id}", data=typed)
    text = " ".join(said(asked).split())
    assert asked.status_code == 409 and "Seedling, day 12 of 14" in text and "→ Finished" in text
    assert methods.get(grow.id).settings["repeat"] == "once"
    seen = fields(asked.text, f'action="/methods/{grow.id}" id="settings"')
    assert seen["seen"] and seen["repeat"] == "for"
    assert client.post(f"/methods/{grow.id}", data=seen).status_code == 303
    assert methods.get(grow.id).settings["repeat"] == "for"


def test_a_run_in_a_later_round_finishes_it_when_the_program_runs_once(client, methods, grow, begun):
    methods.change(grow.id, settings={"repeat": "times", "times": 3})
    begun(50)
    assert "round 2, day 9 of 14" in said(client.get(f"/methods/{grow.id}"))
    # It stays where it is, so there's nothing to ask
    assert client.post(f"/methods/{grow.id}", data=settings(client, grow) | {"repeat": "once"}).status_code == 303


def test_a_runs_page_shows_its_place_and_what_goes_by_it(client, methods, devices, grow, begun):
    run = begun(11)
    side = methods.add("program", "Side", {"kind": "temperature"})
    steps = [("Seedling", 5, 20), ("Vegetative", 30, 22)]
    methods.set_rows(side.id, [{"name": n, "length": d, "counted": "days", "value": v} for n, d, v in steps])
    reader(devices, side, run)
    reader(devices, grow, run, "Same program")

    for page in (client.get(f"/functions/{run.id}"), client.get(f"/functions/{run.id}/run")):
        assert page.status_code == 200
        part = page.text[page.text.index("What goes by this run") :].split("</table>")[0]
        rows = {name: row for row in part.split("<tr>") for name in re.findall(r'href="/functions/[^"]*">([^<]*)', row)}
        assert "Day 12 of 42, Seedling, day 12 of 14" in page.text and ">now</text>" in page.text
        # Behind or ahead of the run: said, as its steps have other lengths
        assert "Vegetative, day 7 of 30" in rows["Side tent"] and "Not where this run is" in rows["Side tent"]
        assert "Seedling, day 12 of 14" in rows["Same program"] and "Not where" not in rows["Same program"]
        assert all('class="drawing small"' in rows[name] for name in ("Side tent", "Same program"))
    # The program's own page marks the same one
    assert "Not where Grow run is" in said(client.get(f"/methods/{side.id}"))


def test_what_goes_by_a_run_waits_with_it_and_moves_with_a_change_to_its_program(client, devices, grow, begun):
    run = begun(11)
    reader(devices, grow, run)
    drawn = client.post(
        f"/methods/{grow.id}/rows", data=table(client, grow) | {"row.0.length": "5", "do": "draw"}, headers=HTMX
    )
    text = " ".join(said(drawn).split())
    assert text.count("Vegetative, day 1 of 28") == 2, "the reader is where its run is"
    devices.update(run.id, enabled=False)
    assert "Waiting for Grow run" in said(client.get(f"/methods/{grow.id}"))


def test_a_change_that_moves_what_reads_another_program_by_a_run_is_asked_about(client, methods, devices, grow, begun):
    run = begun(11)
    side = methods.add("program", "Side", {"kind": "humidity"})
    steps = [("Humid", 12, 80), ("Dry", 30, 50)]
    methods.set_rows(side.id, [{"name": n, "length": d, "counted": "days", "value": v} for n, d, v in steps])
    tent = reader(devices, side, run)
    # The run goes on in its first step, on the first day. What goes by its time is at that day too
    methods.set_rows(grow.id, [{"id": row.id} | row.options for row in methods.get(grow.id).rows])
    asked = client.post(f"/methods/{grow.id}/rows", data=table(client, grow) | {"row.0.length": "5"})
    text = " ".join(said(asked).split())
    assert asked.status_code == 409 and "Grow run: Day 12 of 42" in text and "Side tent: Day 12 of 42, Humid" in text
    # Now one whose run stays in its step, and only the reader is somewhere else
    devices.update(run.id, enabled=False)
    late = begun(20, "Late run")
    beside = {"in_step": [{"program": {"method": side.id}}]}
    devices.update(late.id, options=devices.get(late.id).options | beside)
    devices.update(tent.id, options={"plan": {"method": side.id}, "plan_run": {"device": late.id}})
    asked = client.post(f"/methods/{grow.id}/rows", data=table(client, grow) | {"row.0.length": "4"})
    text = " ".join(said(asked).split())
    assert asked.status_code == 409 and "Side tent: Day 21 of 42, Dry, day 9 of 30" in text
    assert "→ Day 11 of 42, Humid, day 11 of 12" in text
    seen = re.search(r'name="seen" value="([^"]*)"', asked.text)[1]
    assert tent.id in seen and late.id not in seen


def test_steps_that_are_taken_away_under_a_run_are_asked_about(client, methods, grow, begun):
    begun(11)
    change = settings(client, grow) | {"highest": "20"}
    # The page that offers the box says what ticking it does, and whoever ticks it there has seen that
    offered = client.post(f"/methods/{grow.id}", data=change)
    text = " ".join(said(offered).split())
    assert offered.status_code == 400 and 'name="take_rows"' in offered.text
    assert "Seedling, day 12 of 14" in text and "→ It has no steps yet" in text
    # Without having seen it nothing is saved
    unseen = client.post(f"/methods/{grow.id}", data=change | {"take_rows": "1"})
    assert unseen.status_code == 409 and len(methods.get(grow.id).rows) == 2
    form = fields(unseen.text, f'action="/methods/{grow.id}" id="settings"')
    assert form["take_rows"] == "1" and form["seen"]
    form = fields(offered.text, f'action="/methods/{grow.id}" id="settings"') | {"take_rows": "1"}
    assert client.post(f"/methods/{grow.id}", data=form).status_code == 303
    assert methods.get(grow.id).rows == ()


def test_a_run_that_waits_for_the_clock_says_that_in_place_of_where_it_is(client, devices, grow, begun, daemon):
    run = begun(11)
    reader(devices, grow, run)
    daemon.states[run.id] = {"state": "running", "waiting": "the clock isn't right yet", "waits_for_clock": True}
    for page in (client.get(f"/functions/{run.id}"), client.get(f"/functions/{run.id}/run")):
        text = said(page)
        assert "It waits until the system's clock is right" in text and "Waits with this run" in text
        assert "Day 12 of" not in text and ">now</text>" not in page.text


def test_a_runs_page_says_what_its_lists_do(client, begun):
    here = f"/functions/{begun(1).id}"
    page = said(client.get(here))
    assert "Not when the run is put on another step or day" in page
    # How they run is asked once there's one
    assert "They end, and those that are due now run" not in page
    added = client.post(f"{here}/actions/add", data={"csrf": client.csrf, "module": "wait", "list": "begins"})
    assert added.status_code == 303
    page = said(client.get(here))
    assert "They end, and those that are due now run" in page and "is left out, which its log says" in page


def test_only_a_run_has_the_part_and_it_needs_the_right_to_look(client, devices, grow, begun, daemon):
    lamp = reader(devices, grow, begun(1))
    assert 'id="run-place"' not in client.get(f"/functions/{lamp.id}").text
    answer = client.get(f"/functions/{lamp.id}/run")
    assert "What goes by" not in answer.text


def test_an_option_that_only_reads_a_run_chooses_no_device_to_run(client, devices):
    assert not chooses_devices(client.registry.find("function", "lamp"))


def test_a_commands_field_begins_with_its_default(client, begun):
    page = client.get(f"/functions/{begun(1).id}").text
    form = page[page.index("/commands/move") :]
    assert re.search(r'<option value="days" selected>', form[: form.index("</form>")])


# Steps that wait for the measurement


HOLDS = """
from mycodo.module import Function

MODULE = {
    "kind": "function", "id": "holds", "name": "Holds", "period": 10,
    "options": [
        {"id": "measurement", "type": "measurement", "label": "Measurement"},
        {"id": "plan", "type": "method", "label": "Follows", "by": "plan_run", "values_of": "measurement"},
        {"id": "which", "type": "text", "label": "Which value", "value_of": "plan"},
        {"id": "plan_run", "type": "device", "kinds": ["function"], "modules": ["run_program"], "reads": True,
         "label": "Run by"},
    ],
}


class Holds(Function):
    def run(self):
        pass
"""


@pytest.fixture
def mash(methods):
    made = methods.add("program", "Mash day", {"kind": "temperature"})
    return methods.set_rows(made.id, [{"name": "Mash", "length": 3600, "value": 66, "counts": "near"}])


@pytest.fixture
def kettle(devices):
    """Two thermometers."""
    names = ("Kettle", "Room")
    return [{"measurement": devices.add("input", "gauge", name=name).measurements[0].id} for name in names]


def adds_a_run(client, device, program, **typed):
    """Press the button that adds a Run a Program for it, with what else is typed."""
    page = f"/functions/{device.id}"
    form = fields(client.get(page).text, f'action="{page}"') | {"option.setpoint_source": "program"} | typed
    button = re.search(r'name="run_it" value="([^"]*)"', client.post(f"{page}/form", data=form, headers=HTMX).text)
    return client.post(page, data=form | {"run_it": button[1], f"new_run.{button[1]}": program and program.id})


def the_runs(devices):
    return [one for one in devices.all() if one.module == "run_program"]


def test_a_button_adds_the_run_of_a_program(client, devices, mash, kettle, daemon):
    heater = devices.add("function", "bang_bang", name="Heater", options={"measurement": kettle[0]})
    none = adds_a_run(client, heater, None)
    assert none.status_code == 400 and "Choose a program for it first" in said(none) and not the_runs(devices)
    # Not while something that's typed is no number
    assert adds_a_run(client, heater, mash, start_offset="soon").status_code == 400 and not the_runs(devices)
    done = adds_a_run(client, heater, mash, **{"option.below": "0.5"})
    assert done.status_code == 303, said(done)
    [run] = the_runs(devices)
    assert (run.name, run.enabled, run.options["program"]) == ("Mash day", False, {"method": mash.id})
    assert run.options["measurement"] == kettle[0]
    now = devices.get(heater.id).options
    assert now["setpoint_program"] == {"method": mash.id} and now["setpoint_run"] == {"device": run.id}
    shown = client.get(done.headers["location"])
    assert f'<a href="/functions/{run.id}">Mash day</a>, which runs the program. Activate that' in shown.text
    # Enter in a field presses the first button, which saves
    page = client.get(f"/functions/{heater.id}").text
    first = re.search(r"<button[^>]*>", page[page.index(f'action="/functions/{heater.id}" id="settings"') :])[0]
    assert 'class="unseen"' in first and "run_it" not in first
    # Without a measurement it couldn't know when it's there
    bare = devices.add("function", "bang_bang", name="Bare")
    refused = adds_a_run(client, bare, mash)
    assert refused.status_code == 400 and "Not added. The program has steps that wait" in said(refused)
    assert the_runs(devices) == [devices.get(run.id)]


def test_a_run_thats_added_is_chosen_where_the_rest_isnt_saved_yet(client, devices, mash, kettle):
    other = devices.add("function", "bang_bang", name="Other", options={"measurement": kettle[0]})
    wrong = adds_a_run(client, other, mash, **{"option.below": "2"})
    text = said(wrong)
    assert wrong.status_code == 400 and "so it could wait for ever" in text and '"Mash day" was added' in text
    [run] = the_runs(devices)
    assert "setpoint_run" not in devices.get(other.id).options or not devices.get(other.id).options["setpoint_run"]
    # It's chosen on that page, so the next time it's saved there's no second one
    page = f"/functions/{other.id}"
    form = fields(wrong.text, f'action="{page}"')
    assert form["option.setpoint_run"] == run.id
    assert client.post(page, data=form | {"option.below": "0.5"}).status_code == 303
    assert the_runs(devices) == [devices.get(run.id)]


def test_which_of_a_runs_programs_is_asked_where_it_has_several(client, devices, methods, mash, kettle):
    options = {"program": {"method": mash.id}, "measurement": kettle[0]}
    run = devices.add("function", "run_program", name="Mash day", options=options)
    heater = devices.add("function", "bang_bang", name="Heater", options={"measurement": kettle[0]})
    page = f"/functions/{heater.id}"
    form = fields(client.get(page).text, f'action="{page}"') | {"option.setpoint_source": "program"}
    form |= {"shown.setpoint_run": "1", "option.setpoint_run": run.id}

    def shown():
        return client.post(f"{page}/form", data=form, headers=HTMX).text

    assert "Which of its programs" not in shown()
    side = methods.copy(mash.id, "Side")
    methods.copy(mash.id, "Nobody runs this")
    devices.update(run.id, options=options | {"in_step": [{"program": {"method": side.id}}]})
    text = shown()
    asked = text[text.index('name="option.setpoint_program"') :].split("</select>")[0]
    assert re.findall(r'<option value="([^"]*)"', asked) == [mash.id, side.id]


def test_a_runs_page_says_when_something_holds_another_measurement(client, devices, mash, kettle, write_module):
    client.registry.add_file(write_module(HOLDS, "holds.py"), "builtin")
    options = {"program": {"method": mash.id}, "measurement": kettle[0]}
    run = devices.add("function", "run_program", name="Mash day", options=options)
    for name, measured in zip(("Heater", "Fan"), kettle, strict=True):
        held = {"measurement": measured, "plan": {"method": mash.id}, "plan_run": {"device": run.id}}
        devices.update(devices.add("function", "holds", name=name, options=held).id, enabled=True)
    page = client.get(f"/functions/{run.id}/run")
    text = said(page)
    assert "It holds Room" in text and "It holds Kettle" not in text


HOT = {"name": "Hot water", "kind": "temperature"}


def test_a_value_of_the_program_is_chosen_after_the_run_is_added(client, devices, methods):
    made = methods.add("program", "Brew", {"kind": "temperature", "others": [HOT, {"name": "Pump", "on_off": True}]})
    methods.set_rows(made.id, [{"name": "Boil", "length": 3600, "value": 98, "others": {"pump": True}}])
    pump = devices.add("function", "follow", name="Pump")
    page = f"/functions/{pump.id}"
    first = adds_a_run(client, pump, made, **{"option.source": "program"})
    [run] = the_runs(devices)
    # Its own value is a temperature, which doesn't switch a pump: that's said where the value is chosen
    assert first.status_code == 400 and "Which value of the program" in said(first)
    form = fields(first.text, f'action="{page}"') | {"option.value": "pump"}
    done = client.post(page, data=form)
    assert done.status_code == 303, said(done)
    has = devices.get(pump.id).options
    assert (has["run"], has["program"], has["value"]) == ({"device": run.id}, {"method": made.id}, "pump")


def test_a_run_of_several_values_isnt_told_what_measures_which(client, devices, methods, kettle):
    made = methods.add("program", "Brew", {"kind": "temperature", "others": [HOT]})
    step = {"name": "Mash", "length": 3600, "value": 66, "others": {"hot_water": 78}}
    methods.set_rows(made.id, [step])
    tank = devices.add("function", "bang_bang", name="Tank heater", options={"measurement": kettle[1]})
    assert adds_a_run(client, tank, made).status_code == 303
    [run] = the_runs(devices)
    assert run.options["measurement"] is None
    methods.copy(made.id, "Waits")
    waits = next(one for one in methods.all() if one.name == "Waits")
    methods.set_rows(waits.id, [step | {"counts": "near"}])
    other = devices.add("function", "bang_bang", name="Other", options={"measurement": kettle[1]})
    refused = adds_a_run(client, other, waits)
    assert refused.status_code == 400 and 'Add "Run a Program" on the page Functions for this one' in said(refused)
    assert the_runs(devices) == [devices.get(run.id)]


def test_a_runs_page_says_when_another_value_is_held_by_another_measurement(
    client, devices, methods, kettle, write_module
):
    client.registry.add_file(write_module(HOLDS, "holds.py"), "builtin")
    made = methods.add("program", "Brew", {"kind": "temperature", "others": [HOT]})
    methods.set_rows(
        made.id,
        [{"length": 0, "value": 66, "others": {"hot_water": 75}, "counts": "near", "by": "hot_water", "side": "above"}],
    )
    options = {"program": {"method": made.id}, "others": [{"value": "hot_water", "measurement": kettle[1]}]}
    run = devices.add("function", "run_program", name="Brew day", options=options)
    for name, measured, which in (
        ("Mash", kettle[0], ""),
        ("Hot", kettle[0], "hot_water"),
        ("Right", kettle[1], "hot_water"),
    ):
        held = {"measurement": measured, "plan": {"method": made.id}, "which": which, "plan_run": {"device": run.id}}
        devices.update(devices.add("function", "holds", name=name, options=held).id, enabled=True)
    text = client.get(f"/functions/{run.id}/run").text
    rows = {name: row for row in text.split("<tr>") for name in re.findall(r'href="/functions/[^"]*">([^<]*)', row)}
    # No step waits for the program's own value
    assert {name: "It holds" in row for name, row in rows.items()} == {"Mash": False, "Hot": True, "Right": False}


def test_a_runs_page_lists_whats_to_do_and_ticks_it_off(client, daemon, database, devices, methods):
    made = methods.add("program", "Brew", {"kind": "temperature", "unit": "celsius"})
    tasks = [{"text": "Stir <it>", "after": 0, "of": "begin"}, {"text": "Hops", "after": 600, "of": "end"}]
    methods.set_rows(made.id, [{"name": "Mash", "length": 3600, "value": 66, "tasks": tasks}])
    run = devices.add("function", "run_program", name="Brewing")
    devices.update(run.id, options={"program": {"method": made.id}}, enabled=True)
    start = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    daemon.kept_runs[run.id] = {"method": made.id, "start": start}
    daemon.states[run.id] = {"state": "running"}
    at = f"/functions/{run.id}"
    page = client.get(f"{at}/run").text
    assert "Stir &lt;it&gt;" in page and "Now, in Mash" in page and "in 45 min" in page and "To do" in page
    [task] = [one for one in re.findall(r'name="option.task" value="([^"]+)"', page)]
    form = {"csrf": token(client.get(at)), "shown.task": "1", "option.task": task}
    answer = client.post(f"{at}/run/done", data=form, headers=HTMX)
    assert answer.status_code == 200 and "Brew" in answer.text and "<html" not in answer.text
    assert daemon.asked_for[-1][:4] == ("command", run.id, "done", {"task": task})
    # Without the page's script it leads back
    assert client.post(f"{at}/run/done", data=form).headers["location"] == at
    daemon.refuse = DaemonRefused('There\'s no "x" to do now')
    assert "There&#39;s no" in client.post(f"{at}/run/done", data=form, headers=HTMX).text
    # A value for the step it's in. The command itself, whose fields are in the stored unit, isn't there too
    page = client.get(at).text
    assert "Set a value" in page and "/commands/stop" in page and "/commands/set_value" not in page
    values = {"csrf": form["csrf"], "set": "number:", "number.": "70", "symbol.": "°C", "step": "1", "round": "1"}
    assert client.post(f"{at}/run/set", data=values, headers=HTMX).status_code == 200
    assert daemon.asked_for[-1][2:4] == (
        "set_value",
        {"value": "", "how": "number", "number": 70.0, "step": 1, "round": 1},
    )
    assert client.post(f"{at}/run/else", data=values).status_code == 404
    # Only a run has it, and only for who may run devices
    other = devices.add("function", "lamp", name="Lamp")
    assert client.post(f"/functions/{other.id}/run/done", data=form).status_code == 404
    assert client.post(f"{at}/run/done", data=form | {"csrf": "x"}).status_code == 403
    # A program with nothing to do in it says nothing of it
    methods.set_rows(made.id, [{"name": "Mash", "length": 3600, "value": 66}])
    assert "To do" not in client.get(f"{at}/run").text
