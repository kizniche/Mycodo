"""The pages for methods: the lists, adding one, its table and settings, and where one is picked."""

import dataclasses
import html
import re

import pytest
from sqlalchemy import text as sql

from mycodo.expressions import ExpressionError
from mycodo.services import MethodService
from mycodo.web import methods as pages
from tests.web.test_devices import client, daemon, log_in, token  # noqa: F401

HTMX = {"HX-Request": "true"}


@pytest.fixture
def methods(client, database):  # noqa: F811
    return MethodService(database, client.registry)


@pytest.fixture
def day(methods):
    """20 from 08:00, 15 from 20:00."""
    made = methods.add("schedule", "Day and night", {"kind": "temperature"})
    return methods.set_rows(made.id, [{"time": "08:00", "value": 20}, {"time": "20:00", "value": 15}])


@pytest.fixture
def grow(methods, day):
    made = methods.add("program", "Grow", {"kind": "temperature"})
    steps = [
        {"name": "Seedling", "length": 14, "counted": "days", "value": 24},
        {"name": "Vegetative", "length": 28, "counted": "days", "does": "follow", "schedule": day.id},
    ]
    return methods.set_rows(made.id, steps)


def fields(text, form):
    """What a browser would send of one of a page's forms, without its buttons."""
    begin = text.index(form)
    part = text[begin : text.index("</form>", begin)]
    found = {}
    for tag in re.finditer(r"<input\b[^>]*>|<select\b.*?</select>", part, re.S):
        name = re.search(r'\bname="([^"]*)"', tag[0])
        if name is None or ("checkbox" in tag[0] or "radio" in tag[0]) and " checked" not in tag[0]:
            continue
        if tag[0].startswith("<select"):
            options = re.findall(r'<option value="([^"]*)"( selected)?', tag[0])
            value = next((one for one, chosen in options if chosen), options[0][0] if options else "")
        else:
            value = (re.search(r'\bvalue="([^"]*)"', tag[0]) or ["", ""])[1]
        found[html.unescape(name[1])] = html.unescape(value)
    return found


def table(client, method):  # noqa: F811
    return fields(client.get(f"/methods/{method.id}").text, 'id="rows-form"')


def settings(client, method):  # noqa: F811
    return fields(client.get(f"/methods/{method.id}").text, 'action="/methods/' + method.id + '" id="settings"')


def said(response):
    return html.unescape(re.sub(r"<[^>]+>", " ", response.text))


def test_the_methods_are_listed_with_what_their_values_are_and_what_uses_them(client, methods, day, grow):  # noqa: F811
    methods.add("schedule", "Lamp", {"on_off": True, "cycle": "week"})
    page = client.get("/methods")
    assert page.status_code == 200
    text = said(page)
    assert text.index("Schedules") < text.index("Day and night") < text.index("Programs") < text.index("Grow")
    assert "Every day, 2 points" in text and "2 steps, 42 days" in text and "On and off" in text
    # Each that can be is drawn
    assert page.text.count('class="drawing small"') == 2
    # Methods are in the menu
    assert 'href="/methods"' in client.get("/inputs").text


def test_a_schedule_is_added_with_its_cycle_and_a_program_without(client, methods):  # noqa: F811
    form = fields(client.get("/methods/add?type=schedule").text, 'action="/methods/add"')
    assert form["type"] == "schedule"
    form |= {"name": "Moon", "values": "plain", "cycle": "every", "length": "29.53", "length_unit": "days"}
    added = client.post("/methods/add", data=form)
    assert added.status_code == 303
    moon = methods.all()[0]
    assert added.headers["location"] == f"/methods/{moon.id}?added=1"
    assert (moon.settings["cycle"], moon.settings["length"], moon.settings["kind"]) == ("every", 29.53 * 86400, "")
    assert "Fill in its points" in said(client.get(added.headers["location"]))

    form = {"csrf": form["csrf"], "type": "program", "name": "Mash", "values": "temperature|fahrenheit"}
    assert client.post("/methods/add", data=form).status_code == 303
    mash = methods.all()[1]
    assert (mash.type, mash.settings["kind"], mash.settings["unit"]) == ("program", "temperature", "fahrenheit")

    # What was typed is still there when it can't be added
    refused = client.post("/methods/add", data=form | {"name": ""})
    assert refused.status_code == 400 and "Not added." in said(refused)
    refused = client.post("/methods/add", data=form | {"type": ""})
    assert refused.status_code == 400 and "Choose one of the two" in said(refused) and 'value="Mash"' in refused.text
    refused = client.post("/methods/add", data=form | {"type": "schedule", "cycle": "every", "length": "long"})
    assert refused.status_code == 400 and "It needs a length of time" in said(refused)
    assert len(methods.all()) == 2


def test_the_points_are_saved_in_the_order_of_the_clock(client, methods, day, daemon):  # noqa: F811
    form = table(client, day)
    assert (form["row.0.time"], form["row.0.value"], form["row.1.does"]) == ("08:00", "20", "stay")
    form |= {"row.0.value": "21.5", "row.0.does": "line"}
    # Two more: one that's earlier than the rest, and one nothing was typed in
    form |= {"row.2.id": "", "row.2.time": "06:00", "row.2.does": "stay", "row.2.value": "18"}
    form |= {"row.3.id": "", "row.3.time": "", "row.3.does": "stay", "row.3.value": ""}
    saved = client.post(f"/methods/{day.id}/rows", data=form)
    assert (saved.status_code, saved.headers["location"]) == (303, f"/methods/{day.id}?saved=1")
    rows = methods.get(day.id).rows
    assert [(row.options["time"], row.options["value"], row.options["then"]) for row in rows] == [
        ("06:00:00", 18, "stay"),
        ("08:00:00", 21.5, "line"),
        ("20:00:00", 15, "stay"),
    ]
    # The ones that were there are still those
    assert [row.id for row in rows][1:] == [row.id for row in day.rows]
    # What follows it is told
    assert daemon.reloaded == [("method", day.id)]


def test_a_row_that_cant_be_saved_is_named_by_its_number_on_the_page(client, methods, day):  # noqa: F811
    form = table(client, day)
    # The first is empty, so what's wrong is with the page's third
    form = {"row.0.id": "", "row.0.time": "", "row.0.value": "", "row.0.does": "stay"} | {
        re.sub(r"^row\.(\d)", lambda at: f"row.{int(at[1]) + 1}", name): value for name, value in form.items()
    }
    refused = client.post(f"/methods/{day.id}/rows", data=form | {"row.2.value": "warm"})
    assert refused.status_code == 400
    assert "Not saved. Point 3: a number is needed" in said(refused)
    assert refused.text.count('<tr class="wrong">') == 1 and 'value="warm"' in refused.text
    refused = client.post(f"/methods/{day.id}/rows", data=form | {"row.2.time": ""})
    assert "Point 3: it needs a time of day" in said(refused)
    assert methods.get(day.id) == day

    # Also what only shows once they're in order: two at one time are a jump, and three aren't anything
    form = table(client, day) | {"row.0.time": "20:00"}
    form |= {"row.2.id": "", "row.2.time": "20:00", "row.2.value": "9", "row.2.does": "stay"}
    drawn = client.post(f"/methods/{day.id}/rows", data=form | {"do": "draw"}, headers=HTMX)
    if "Point" in said(drawn):
        assert re.search(r"Point [123]\b", said(drawn))
    assert drawn.status_code == 200


def test_what_is_changed_is_drawn_and_nothing_is_saved(client, methods, day, daemon):  # noqa: F811
    form = table(client, day)

    def ask(do, **more):
        return client.post(f"/methods/{day.id}/rows", data=form | {"do": do} | more, headers=HTMX)

    part = ask("draw", **{"row.0.value": "30"})
    assert part.status_code == 200 and "<html" not in part.text and "rows-form" in part.text
    assert "from 15 °C to 30 °C" in part.text and "Not saved yet." in part.text
    # With a button the table comes back too, as it was typed
    part = ask("add.0", **{"row.0.value": "30"})
    again = fields(part.text, 'id="rows-form"')
    assert (again["row.0.value"], again["row.1.value"], again["row.2.value"]) == ("30", "", "15")
    assert again["mark"] == form["mark"]
    again = fields(ask("remove.0").text, 'id="rows-form"')
    assert again["row.0.time"] == "20:00" and "row.1.time" not in again
    # One that isn't there, or isn't one, does nothing
    for odd in ("remove.7", "remove.x", "up.0", "what", "add.99999999999"):
        assert ask(odd).status_code == 200, odd
    # Enter in a field sends the form with its first button: that's one that saves, also once a part of the
    # page was swapped, where what's for browsers without a script is a button like any other
    for text in (client.get(f"/methods/{day.id}").text, ask("draw").text + ask("add").text):
        first = re.search(r"<button\b[^>]*>", text[text.index('id="rows-form"') :])[0]
        assert 'class="unseen"' in first and "name=" not in first
        assert not [one for one in re.findall(r"<button\b[^>]*>", text) if 'form="rows-form"' in one]
    # Without a script it's a page
    page = client.post(f"/methods/{day.id}/rows", data=form | {"do": "add"})
    assert page.status_code == 200 and "<html" in page.text and 'name="row.2.time"' in page.text
    assert fields(page.text, 'id="rows-form"')["mark"] == form["mark"]
    assert methods.get(day.id) == day and daemon.reloaded == []


def test_a_day_of_a_week_is_copied_to_others(client, methods):  # noqa: F811
    week = methods.add("schedule", "Office", {"kind": "temperature", "cycle": "week"})
    rows = [{"weekday": 0, "time": "07:00", "value": 21}, {"weekday": 0, "time": "18:00", "value": 16}]
    week = methods.set_rows(week.id, [*rows, {"weekday": 5, "time": "09:00", "value": 19}])
    form = table(client, week) | {"do": "copy", "copy_from": "0"}
    part = client.post(f"/methods/{week.id}/rows", data=form | {"copy_to": ["1", "5"]}, headers=HTMX)
    again = fields(part.text, 'id="rows-form"')
    days = [(again[f"row.{at}.weekday"], again[f"row.{at}.time"], bool(again[f"row.{at}.id"])) for at in range(6)]
    # Saturday's own are replaced. The copies are new points.
    assert days == [
        ("0", "07:00", True),
        ("0", "18:00", True),
        ("1", "07:00", False),
        ("1", "18:00", False),
        ("5", "07:00", False),
        ("5", "18:00", False),
    ]
    assert client.post(f"/methods/{week.id}/rows", data=_saved(again)).status_code == 303
    assert len(methods.get(week.id).rows) == 6
    part = client.post(f"/methods/{week.id}/rows", data=form | {"copy_from": "3", "copy_to": "1"}, headers=HTMX)
    assert "The day to copy has no points." in said(part)
    assert "Choose the days to copy it to." in said(client.post(f"/methods/{week.id}/rows", data=form, headers=HTMX))


def _saved(form):
    return {name: value for name, value in form.items() if name not in ("do", "copy_from")}


def test_a_table_that_was_changed_elsewhere_is_refused_once(client, methods, day):  # noqa: F811
    form = table(client, day) | {"row.0.value": "25"}
    methods.set_rows(day.id, [{"time": "12:00", "value": 1}])
    refused = client.post(f"/methods/{day.id}/rows", data=form)
    assert refused.status_code == 409 and "changed elsewhere" in said(refused)
    # What was typed is still there, and saving it again puts it in their place
    again = fields(refused.text, 'id="rows-form"')
    assert again["row.0.value"] == "25" and again["row.0.id"] == ""
    assert client.post(f"/methods/{day.id}/rows", data=again).status_code == 303
    assert [row.options["value"] for row in methods.get(day.id).rows] == [25, 15]


def test_numbers_of_a_page_in_another_unit_arent_taken(client, methods, day):  # noqa: F811
    form, own = table(client, day) | {"row.0.value": "25"}, settings(client, day) | {"lowest": "5"}
    methods.change(day.id, settings={"unit": "fahrenheit"})
    for sent in (client.post(f"/methods/{day.id}/rows", data=form), client.post(f"/methods/{day.id}", data=own)):
        assert sent.status_code == 409 and "settings were changed elsewhere" in said(sent)
        # The page is as it's saved now, in its new unit
        assert fields(sent.text, 'id="rows-form"')["row.0.value"] == "68"
    part = client.post(f"/methods/{day.id}/rows", data=form | {"do": "draw"}, headers=HTMX)
    assert "Load it again." in said(part)
    assert [row.options["value"] for row in methods.get(day.id).rows] == [20, 15]


def test_values_are_typed_in_the_methods_unit_and_keep_every_digit(client, methods, day):  # noqa: F811
    methods.set_rows(day.id, [{"time": "08:00:00.250000", "value": 21.123456789012345}])
    saved = client.post(f"/methods/{day.id}", data=settings(client, day) | {"values": "temperature|fahrenheit"})
    assert saved.status_code == 303
    form = table(client, day)
    assert form["row.0.value"].startswith("70.02222")
    # What's sent back as it was shown stays as it's stored
    assert client.post(f"/methods/{day.id}/rows", data=form).status_code == 303
    options = methods.get(day.id).rows[0].options
    assert (options["value"], options["time"]) == (21.123456789012345, "08:00:00.250000")
    client.post(f"/methods/{day.id}/rows", data=table(client, day) | {"row.0.value": "77"})
    assert methods.get(day.id).rows[0].options["value"] == 25
    # A difference has no offset: 9 °F more is 5 °C more
    shift = methods.add("schedule", "Seasons", {"kind": "temperature", "difference": True, "unit": "fahrenheit"})
    new = {"row.0.id": "", "row.0.time": "00:00", "row.0.does": "stay", "row.0.value": "9"}
    assert client.post(f"/methods/{shift.id}/rows", data=table(client, shift) | new).status_code == 303
    assert methods.get(shift.id).rows[0].options["value"] == 5


def test_a_programs_steps(client, methods, grow, day):  # noqa: F811
    text = said(client.get(f"/methods/{grow.id}"))
    assert "day 1 to 14" in text and "day 15 to 42" in text
    form = table(client, grow)
    assert (form["row.0.length"], form["row.0.length_unit"], form["row.1.schedule"]) == ("14", "days", day.id)
    # Down one, with what was typed
    part = client.post(f"/methods/{grow.id}/rows", data=form | {"do": "down.0", "row.0.length": "10"}, headers=HTMX)
    again = fields(part.text, 'id="rows-form"')
    assert (again["row.0.name"], again["row.1.name"], again["row.1.length"]) == ("Vegetative", "Seedling", "10")
    again |= {"row.1.length": "90", "row.1.length_unit": "minutes", "row.1.ends": "user"}
    sent = client.post(f"/methods/{grow.id}/rows", data=again)
    assert sent.status_code == 303, said(sent)
    first, second = methods.get(grow.id).rows
    assert [first.id, second.id] == [row.id for row in reversed(grow.rows)]
    assert (second.options["length"], second.options["counted"], second.options["ends"]) == (5400, "time", "user")
    assert table(client, grow)["row.1.length_unit"] == "minutes"
    refused = client.post(f"/methods/{grow.id}/rows", data=table(client, grow) | {"row.0.schedule": ""})
    assert refused.status_code == 400 and "Step 1 follows a schedule, and none is picked" in said(refused)


def test_the_settings_of_a_schedule(client, methods, day, daemon):  # noqa: F811
    form = settings(client, day) | {"name": "Tent", "lowest": "10", "highest": "30"}
    assert client.post(f"/methods/{day.id}", data=form).status_code == 303
    now = methods.get(day.id)
    assert (now.name, now.settings["lowest"], now.settings["highest"]) == ("Tent", 10, 30)
    assert daemon.reloaded == [("method", day.id)]
    refused = client.post(f"/methods/{day.id}", data=settings(client, day) | {"lowest": "cold"})
    assert refused.status_code == 400 and "A number is needed, or nothing" in said(refused)
    assert 'value="cold"' in refused.text
    # Points that don't fit what's set: they're only taken away when that's asked for
    refused = client.post(f"/methods/{day.id}", data=settings(client, day) | {"cycle": "once"})
    assert refused.status_code == 400 and 'name="take_rows"' in refused.text
    assert len(methods.get(day.id).rows) == 2
    asked = settings(client, day) | {"cycle": "once", "take_rows": "1"}
    assert client.post(f"/methods/{day.id}", data=asked).status_code == 303
    assert methods.get(day.id).rows == () and methods.get(day.id).settings["cycle"] == "once"


def test_a_sine_is_said_as_between_two_values_with_a_highest_moment(client, methods):  # noqa: F811
    made = methods.add("schedule", "Warmth", {"kind": "temperature"})
    wave = {"shape": "sine", "sine.lowest": "18", "sine.highest": "26", "sine.waves": "1", "sine.peak": "14:00"}
    assert client.post(f"/methods/{made.id}", data=settings(client, made) | wave).status_code == 303
    shape = methods.get(made.id).settings["shape"]
    assert (shape["amplitude"], shape["shift_y"], shape["frequency"]) == (4, 22, 1)
    page = client.get(f"/methods/{made.id}")
    assert "from 18 °C to 26 °C" in page.text
    shown = settings(client, made)
    assert {name: shown[name] for name in wave} == wave
    # Saved again without a change it's the same to the last digit
    assert client.post(f"/methods/{made.id}", data=shown).status_code == 303
    assert methods.get(made.id).settings["shape"] == shape
    for wrong, why in (
        ({"sine.highest": "2"}, "above"),
        ({"sine.waves": "0"}, "more than 0"),
        ({"sine.peak": "noon"}, "A time of day such as 14:00"),
        # 14 o'clock, or 14 %?
        ({"sine.peak": "14"}, "A time of day such as 14:00"),
        # Which 14:00 of a week?
        ({"cycle": "week"}, "How far through the cycle"),
    ):
        refused = client.post(f"/methods/{made.id}", data=shown | wrong)
        assert refused.status_code == 400 and why in said(refused), wrong


def test_the_highest_of_a_wave_is_read_back_from_any_wave():
    shown = pages.Shown()
    for shape, peak in [
        ({"amplitude": 1, "frequency": 1, "shift_angle": 0, "shift_y": 0}, "06:00"),
        ({"amplitude": -1, "frequency": 1, "shift_angle": 0, "shift_y": 0}, "18:00"),
        ({"amplitude": 1, "frequency": 2, "shift_angle": 0, "shift_y": 0}, "03:00"),
        ({"amplitude": 1, "frequency": 1, "shift_angle": 270, "shift_y": 0}, "00:00"),
        ({"amplitude": 1, "frequency": 1, "shift_angle": 0.1, "shift_y": 0}, "25.0278 %"),
    ]:
        assert pages._shape_typed(shape | {"type": "sine"}, shown, "day")["sine.peak"] == peak, shape


def test_the_settings_of_a_program(client, methods, grow):  # noqa: F811
    form = settings(client, grow) | {"repeat": "for", "lasts": "90", "lasts_unit": "days"}
    assert client.post(f"/methods/{grow.id}", data=form | {"end": "value", "end_value": "12"}).status_code == 303
    now = methods.get(grow.id).settings
    assert (now["repeat"], now["lasts"], now["end"], now["end_value"]) == ("for", 90 * 86400, "value", 12)
    assert "repeated for 90 days" in said(client.get("/methods"))
    for wrong in ({"repeat": "times", "times": "1.5"}, {"end": "value", "end_value": "x"}, {"lasts": ""}):
        assert client.post(f"/methods/{grow.id}", data=settings(client, grow) | wrong).status_code == 400, wrong


def test_while_its_used_only_the_unit_of_its_values_can_change(client, methods, day, grow):  # noqa: F811
    page = client.get(f"/methods/{day.id}")
    assert "only the unit can be changed" in said(page) and "humidity|" not in page.text
    refused = client.post(f"/methods/{day.id}", data=settings(client, day) | {"values": "on_off"})
    assert refused.status_code == 400 and "Not saved." in said(refused)
    # Where it's used is on its page, with a link
    assert f'href="/methods/{grow.id}"' in page.text and "step 2, Vegetative" in said(page)
    refused = client.post(f"/methods/{day.id}/delete", data={"csrf": token(page)})
    assert refused.status_code == 409 and "Grow" in said(refused)
    assert methods.get(day.id) == day


def test_another_is_laid_over_it_and_taken_away(client, methods, day):  # noqa: F811
    moon = methods.add("schedule", "Moon")
    methods.set_rows(moon.id, [{"time": "00:00", "value": 50}])
    page = client.get(f"/methods/{day.id}")
    assert f'value="times|{moon.id}"' in page.text and f'value="plus|{moon.id}"' not in page.text
    csrf = token(page)
    saved = client.post(f"/methods/{day.id}/laid", data={"csrf": csrf, "laid": f"times|{moon.id}"})
    assert saved.status_code == 303
    entry = methods.get(day.id).laid[0]
    assert "from 7.5 °C to 10 °C" in client.get(f"/methods/{day.id}").text
    link = f"/methods/{day.id}/laid/{entry.id}"
    assert client.post(link, data={"csrf": csrf, "finished": "finished"}).status_code == 303
    assert methods.get(day.id).laid[0].finished == "finished"
    assert client.post(link, data={"csrf": csrf, "remove": "1"}).status_code == 303
    assert methods.get(day.id).laid == ()
    refused = client.post(f"/methods/{day.id}/laid", data={"csrf": csrf, "laid": ""})
    assert refused.status_code == 400 and "Choose a method" in said(refused)


def test_a_method_is_copied_and_deleted(client, methods, day, daemon):  # noqa: F811
    csrf = token(client.get(f"/methods/{day.id}"))
    copied = client.post(f"/methods/{day.id}/copy", data={"csrf": csrf})
    made = methods.all()[1]
    assert copied.headers["location"] == f"/methods/{made.id}?copied=1"
    assert "Day and night" in said(client.get(f"/methods/{day.id}/delete"))
    assert client.post(f"/methods/{day.id}/delete", data={"csrf": csrf}).status_code == 303
    assert [one.id for one in methods.all()] == [made.id] and daemon.reloaded == [("method", day.id)]
    for gone in (f"/methods/{day.id}", f"/methods/{day.id}/delete"):
        assert client.get(gone).status_code == 404
    assert client.post(f"/methods/{day.id}/rows", data={"csrf": csrf}).status_code == 404


def test_who_may_only_look_changes_nothing(client, methods, day, grow):  # noqa: F811
    csrf = token(client.get(f"/methods/{day.id}"))
    # Without the form's token nothing is taken from anyone
    assert client.post(f"/methods/{day.id}/rows", data={"csrf": "x"}).status_code == 403
    monitor = next(role for role in client.users.roles() if role.key == "monitor")
    client.users.add("maria", "correct horse", monitor.id)
    log_in(client, "maria", "correct horse")
    # The monitor role sees the settings, and can choose the stretch that's drawn
    page = client.get(f"/methods/{day.id}?span=week")
    assert page.status_code == 200 and '<option value="week" selected>' in page.text
    assert "Save the points" not in page.text and "Delete this method" not in page.text
    csrf = token(page)
    for link in ("", "/rows", "/laid", "/copy", "/delete"):
        assert client.post(f"/methods/{day.id}{link}", data={"csrf": csrf}).status_code == 403, link
    assert client.get("/methods/add").status_code == 403
    client.cookies.clear()
    assert client.get("/methods").status_code in (302, 303)
    assert methods.get(day.id) == day


def test_one_that_cant_be_used_says_why(client, methods, day, database):  # noqa: F811
    with database.write() as session:
        session.execute(sql("UPDATE method SET options = json_set(options, '$.cycle', 'fortnight')"))
    listed = client.get("/methods")
    assert listed.status_code == 200 and "Can't be used as it is" in said(listed)
    page = client.get(f"/methods/{day.id}")
    assert page.status_code == 200 and "It can't be used as it is" in said(page)


def test_a_method_is_picked_on_a_devices_page(client, methods, day, grow):  # noqa: F811
    device = client.devices.add("input", "gauge", name="Tank")
    page = client.get(f"/inputs/{device.id}")
    assert f'<option value="{day.id}">Day and night · schedule · Temperature, °C</option>' in page.text
    form = {"csrf": token(page), "shown.plan": "1", "option.plan": grow.id}
    part = client.post(f"/inputs/{device.id}/form", data=form)
    # The one that's chosen is drawn, with a link to it, and says from when it counts
    assert f'href="/methods/{grow.id}"' in part.text and 'class="drawing small"' in part.text
    assert "It begins when this is activated" in said(part)
    part = client.post(f"/inputs/{device.id}/form", data=form | {"option.plan": day.id})
    assert f'href="/methods/{day.id}"' in part.text and "It begins when" not in said(part)
    client.devices.update(device.id, options={"plan": {"method": day.id}})
    assert "Follows" in said(client.get(f"/methods/{day.id}")) and "Tank" in said(client.get(f"/methods/{day.id}"))


def test_the_longest_program_is_sent_drawn_and_saved(client, methods):  # noqa: F811
    made = methods.add("program", "Long", {"kind": "temperature"})
    form = table(client, made)
    row = {"id": "", "name": "x", "length": "1", "length_unit": "hours", "does": "stay", "schedule": "", "ends": "time"}
    for at in range(1000):
        form |= {f"row.{at}.{name}": value for name, value in row.items()} | {f"row.{at}.value": str(at % 7)}
    drawn = client.post(f"/methods/{made.id}/rows", data=form | {"do": "draw"}, headers=HTMX)
    assert drawn.status_code == 200 and "<svg" in drawn.text
    assert client.post(f"/methods/{made.id}/rows", data=form).status_code == 303
    assert len(methods.get(made.id).rows) == 1000
    assert client.get(f"/methods/{made.id}").status_code == 200


@pytest.mark.parametrize("odd", ["inf", "nan", "-inf", "1e999", "1e308", "٣", "1_000", " ", "0x10"])
def test_an_odd_number_is_no_number_or_one_that_can_be_shown(client, methods, day, odd):  # noqa: F811
    methods.change(day.id, settings={"unit": "fahrenheit"})
    form = table(client, day)
    assert client.post(f"/methods/{day.id}/rows", data=form | {"row.0.value": odd, "do": "draw"}).status_code == 200
    sent = client.post(f"/methods/{day.id}/rows", data=form | {"row.0.value": odd})
    assert sent.status_code in (303, 400)
    assert client.get(f"/methods/{day.id}").status_code == 200
    for name in ("lowest", "highest"):
        assert client.post(f"/methods/{day.id}", data=settings(client, day) | {name: odd}).status_code in (303, 400)
    assert client.get(f"/methods/{day.id}").status_code == 200


def test_a_length_is_shown_as_it_was_typed():
    for typed in (("90", "minutes"), ("36", "hours"), ("29.53", "days"), ("1.5", "seconds"), ("14", "days")):
        assert pages.length_typed(pages.length_stored(*typed)) == typed
    assert pages.length_typed(86400, days=False) == ("24", "hours")


def test_what_cannot_be_counted_is_refused_and_the_list_opens_whatever_is_stored(client, methods, database):  # noqa: F811
    once = methods.add("schedule", "Once", {"cycle": "once"})
    form = table(client, once) | {"row.0.at": "0026-05-01T10:00", "row.0.does": "stay", "row.0.value": "1"}
    form |= {"row.1.id": "", "row.1.at": "2026-05-02T10:00", "row.1.does": "stay", "row.1.value": "2"}
    refused = client.post(f"/methods/{once.id}/rows", data=form)
    assert refused.status_code == 400 and "Point 1 is in the year 26" in said(refused)
    every = methods.add("schedule", "Every", {"cycle": "every", "length": 60})
    long = settings(client, every) | {"length": "4000000", "length_unit": "days"}
    refused = client.post(f"/methods/{every.id}", data=long)
    assert refused.status_code == 400 and "It can last 100 years at most" in said(refused)
    steps = methods.add("program", "Steps")
    typed = {"row.0.length": "1" + "0" * 306, "row.0.length_unit": "minutes", "row.0.does": "stay", "row.0.value": "1"}
    refused = client.post(f"/methods/{steps.id}/rows", data=table(client, steps) | typed)
    assert refused.status_code == 400 and "it can last 100 years at most" in said(refused)

    # As a restored database can have them: each page opens, and it can be put right there
    with database.write() as session:
        for method, options in ((every, '{"cycle": "every", "length": 1e300}'), (steps, "{}")):
            session.execute(
                sql("UPDATE method SET options = :options WHERE id = :id"), {"options": options, "id": method.id}
            )
        for number, method, options in (
            (0, once, '{"at": "0001-01-01T00:00:00", "value": 1}'),
            (1, once, '{"at": "9999-12-31T00:00:00", "value": 2}'),
            (0, every, '{"after": 0, "value": 1}'),
            (0, steps, '{"length": 1e308, "value": 1}'),
            (1, steps, '{"length": 1e308, "value": 1}'),
        ):
            session.execute(
                sql("INSERT INTO method_step (id, method_id, position, options) VALUES (:row, :id, :at, :options)"),
                {"row": f"{method.id}{number}", "id": method.id, "at": number, "options": options},
            )
    listed = client.get("/methods")
    assert listed.status_code == 200 and said(listed).count("Can't be used") == 3
    for method in (once, every, steps):
        assert client.get(f"/methods/{method.id}").status_code == 200, method.name
    assert client.post(f"/methods/{every.id}", data=settings(client, every) | {"length": "2"}).status_code == 303


def test_a_week_that_begins_on_another_day_keeps_its_points(client, methods):  # noqa: F811
    week = methods.add("schedule", "Week", {"cycle": "week"})
    points = [{"weekday": 0, "time": "08:00", "value": 1}, {"weekday": 6, "time": "08:00", "value": 2}]
    ids = [row.id for row in methods.set_rows(week.id, points).rows]
    saved = client.post(f"/methods/{week.id}", data=settings(client, week) | {"week_begins": "6"})
    assert saved.status_code == 303
    now = methods.get(week.id)
    assert (now.settings["week_begins"], [row.id for row in now.rows], now.fault) == (6, ids[::-1], "")


def test_another_cycle_asks_before_its_points_go(client, methods, day):  # noqa: F811
    for change in ({"cycle": "week"}, {"cycle": "month"}, {"cycle": "every", "length": "2", "length_unit": "days"}):
        asked = settings(client, day) | change
        refused = client.post(f"/methods/{day.id}", data=asked)
        assert refused.status_code == 400 and 'name="take_rows"' in refused.text, change
        assert "Its points were set for another cycle" in said(refused) and "tick the box below" in said(refused)
        # What was chosen is on the page and not saved: leaving it asks
        assert " data-unsaved" in refused.text
        assert methods.get(day.id).settings["cycle"] == "day" and len(methods.get(day.id).rows) == 2
    assert " data-unsaved" not in client.get(f"/methods/{day.id}").text
    assert client.post(f"/methods/{day.id}", data=asked | {"take_rows": "1"}).status_code == 303
    assert (methods.get(day.id).settings["length"], methods.get(day.id).rows) == (172800, ())


def test_a_wave_goes_when_it_cannot_have_one_any_more(client, methods):  # noqa: F811
    wave = {"type": "sine", "amplitude": 1, "frequency": 1, "shift_angle": 0, "shift_y": 20}
    for name, change in (("A", {"cycle": "once"}), ("B", {"values": "on_off"})):
        made = methods.add("schedule", name, {"shape": wave})
        saved = client.post(f"/methods/{made.id}", data=settings(client, made) | change)
        assert saved.status_code == 303, change
        assert methods.get(made.id).settings["shape"] is None


def test_a_number_that_is_not_typed_again_stays_to_the_last_digit(client, methods):  # noqa: F811
    value = 20.123456789012345
    week = methods.add("schedule", "Week", {"cycle": "week", "kind": "temperature", "unit": "fahrenheit"})
    methods.set_rows(week.id, [{"weekday": 0, "time": "08:00:00.25", "value": value}])
    form = table(client, week)
    # Only what it does is changed
    assert client.post(f"/methods/{week.id}/rows", data=form | {"row.0.does": "line"}).status_code == 303
    row = methods.get(week.id).rows[0].options
    assert (row["then"], row["value"], row["time"]) == ("line", value, "08:00:00.250000")
    # And a copy is of what's stored, also a copy of a copy
    form = table(client, week)
    for copied in ({"copy_from": "0", "copy_to": "2"}, {"copy_from": "2", "copy_to": "4"}):
        page = client.post(f"/methods/{week.id}/rows", data=form | copied | {"do": "copy"}, headers=HTMX)
        form = fields(page.text, 'id="rows-form"')
    assert client.post(f"/methods/{week.id}/rows", data=form).status_code == 303
    rows = [row.options for row in methods.get(week.id).rows]
    assert [(row["weekday"], row["value"], row["time"]) for row in rows] == [
        (day, value, "08:00:00.250000") for day in (0, 2, 4)
    ]


def test_a_value_its_unit_cannot_show_leaves_the_page_open(client, methods, day, monkeypatch):  # noqa: F811
    def of(shown, units, saved, real=pages.Shown.of.__func__):
        found = real(shown, units, saved)
        if saved.get("unit") != "fahrenheit":
            return found

        def out(value):
            if value < 16:
                raise ExpressionError("no logarithm of that")
            return value

        return dataclasses.replace(found, out=out, linear=False)

    monkeypatch.setattr(pages.Shown, "of", classmethod(of))
    methods.change(day.id, settings={"unit": "fahrenheit"})
    page = client.get(f"/methods/{day.id}")
    assert page.status_code == 200 and "from 15 °C to 20 °C" in page.text
    # Its unit can be set back
    assert settings(client, day)["values"] == "temperature|celsius"
    assert client.post(f"/methods/{day.id}", data=settings(client, day)).status_code == 303
    assert methods.get(day.id).settings["unit"] == "celsius"


def test_a_kind_that_is_gone_stays_until_another_is_chosen(client, methods, day, database):  # noqa: F811
    with database.write() as session:
        session.execute(
            sql("UPDATE method SET options = json_set(options, '$.kind', 'grit') WHERE id = :id"), {"id": day.id}
        )
    form = settings(client, day)
    assert form["values"] == "grit|"
    assert client.post(f"/methods/{day.id}", data=form | {"name": "Other"}).status_code == 303
    now = methods.get(day.id)
    assert (now.name, now.settings["kind"], now.settings["on_off"]) == ("Other", "grit", False)


def test_a_note_says_that_what_is_laid_over_it_counts_from_a_start(client, methods, day):  # noqa: F811
    rises = methods.add("program", "Rises")
    methods.set_rows(rises.id, [{"length": 15, "counted": "days", "does": "line", "value": 50}, {"value": 100}])
    alone = pages.note_of(methods.get(day.id), methods.every())
    methods.lay(day.id, "times", rises.id)
    every = methods.every()
    assert alone == ""
    assert pages.note_of(methods.get(day.id), every).startswith("What's laid over it begins when this is activated")
    assert pages.note_of(methods.get(rises.id), every).startswith("It begins when this is activated")
    page = client.get(f"/methods/{day.id}?span=month")
    assert "It gives nothing" not in page.text and "It's drawn as if that were at the beginning" in said(page)
    assert 'name="span"' in page.text
    assert client.get("/methods").text.count('class="drawing small"') == 2


def test_the_points_are_only_offered_to_go_when_they_are_why(client, methods, day):  # noqa: F811
    def refused(method, change):
        answer = client.post(f"/methods/{method.id}", data=settings(client, method) | change)
        assert answer.status_code == 400, change
        return 'name="take_rows"' in answer.text, said(answer)

    offered, words = refused(day, {"name": "   "})
    assert not offered and "needs a name" in words and "tick the box" not in words
    # Also when the points would have to go for something else that's wrong
    assert not refused(day, {"name": " ", "cycle": "week"})[0]
    # What's laid over it is in the way of another kind, not its points
    shift = methods.add("schedule", "Shift", {"kind": "temperature", "difference": True})
    methods.lay(day.id, "plus", shift.id)
    assert not refused(day, {"values": "humidity|percent"})[0]
    # A limit that a point is past, and another cycle: those they are
    assert refused(day, {"highest": "18"})[0]
    assert refused(day, {"cycle": "week"})[0]


def test_the_steps_that_follow_another_kind_can_go(client, methods, grow):  # noqa: F811
    asked = settings(client, grow) | {"values": "humidity|percent"}
    refused = client.post(f"/methods/{grow.id}", data=asked)
    assert refused.status_code == 400 and 'name="take_rows"' in refused.text
    assert client.post(f"/methods/{grow.id}", data=asked | {"take_rows": "1"}).status_code == 303
    assert (methods.get(grow.id).settings["kind"], methods.get(grow.id).rows) == ("humidity", ())


def test_a_length_below_nothing_is_said_and_not_worked_out(client, methods, grow):  # noqa: F811
    typed = table(client, grow) | {"row.0.length": "-1" + "0" * 307, "row.0.length_unit": "minutes", "do": "draw"}
    page = client.post(f"/methods/{grow.id}/rows", data=typed, headers=HTMX)
    assert page.status_code == 200 and "Step 1: it can't last less than nothing" in said(page)


def test_a_page_whose_unit_is_another_one_now_is_not_saved(client, methods, day, monkeypatch):  # noqa: F811
    form = table(client, day)
    # As when the one value that a user's own unit can't show was there, and isn't any more
    real = pages.Shown.of_method.__func__
    other = classmethod(lambda cls, units, info: dataclasses.replace(real(cls, units, info), unit="other"))
    monkeypatch.setattr(pages.Shown, "of_method", other)
    assert client.post(f"/methods/{day.id}/rows", data=form).status_code == 409


def soaks(methods, **options):
    made = methods.add("program", "Mash day", {"kind": "temperature", "unit": "fahrenheit"} | options)
    steps = [{"name": "Mash", "length": 3600, "value": 66}, {"name": "Boil", "length": 3600, "value": 98}]
    return methods.set_rows(made.id, steps)


def test_a_step_that_waits_for_the_measurement(client, methods, grow, day):  # noqa: F811
    mash = soaks(methods)
    form = table(client, mash)
    assert (form["row.0.counts"], form["row.0.near"], form["row.0.within"]) == ("always", "", "")
    near = {"row.0.counts": "near", "row.0.near": "3.6", "row.0.within": "45", "row.0.within_unit": "minutes"}
    drawn = client.post(f"/methods/{mash.id}/rows", data=form | near | {"do": "draw"}, headers=HTMX)
    assert "1 of its steps waits for the measurement: it's drawn as if that were there at once" in said(drawn)
    sent = client.post(f"/methods/{mash.id}/rows", data=form | near)
    assert sent.status_code == 303, said(sent)
    mashed, boil = methods.get(mash.id).rows
    assert "2 steps, at least 2 h" in said(client.get("/methods"))
    # 3.6 °F apart are 2 °C apart
    assert mashed.options["near"] == pytest.approx(2) and mashed.options["within"] == 2700
    assert (mashed.options["counts"], boil.options["counts"], boil.options["near"]) == ("near", "always", None)
    form = table(client, mash)
    assert (form["row.0.near"], form["row.0.within"], form["row.0.within_unit"]) == ("3.6", "45", "minutes")
    # As it was: to the last digit
    client.post(f"/methods/{mash.id}/rows", data=form)
    assert methods.get(mash.id).rows[0].options == mashed.options
    assert "No other method can be laid over a program with steps that wait" in said(client.get(f"/methods/{mash.id}"))
    # Without a value there's nothing to be at
    client.post(f"/methods/{mash.id}/rows", data=form | {"row.0.does": "nothing"})
    assert methods.get(mash.id).rows[0].options["counts"] == "always"
    whole = {"row.0.does": "stay", "row.0.value": "150"}
    for wrong in ({"row.0.near": "-1"}, {"row.0.near": "x"}, {"row.0.within": "soon"}):
        refused = client.post(f"/methods/{mash.id}/rows", data=table(client, mash) | whole | near | wrong)
        assert refused.status_code == 400 and "Step 1: " in said(refused), wrong
    # Values that nothing measured can be compared with have no such choice
    plain = methods.add("program", "Plain", {})
    assert ".counts" not in client.get(f"/methods/{plain.id}").text
    form = table(client, methods.set_rows(plain.id, [{"length": 60, "value": 5}]))
    refused = client.post(f"/methods/{plain.id}/rows", data=form | {"row.0.counts": "near", "row.0.near": "1"})
    assert refused.status_code == 400


def test_whats_close_enough_is_set_for_the_program(client, methods):  # noqa: F811
    mash = soaks(methods)
    form = settings(client, mash)
    # A degree Celsius, unless another is set
    assert (form["near"], form["away"]) == ("1.8", "wait")
    assert client.post(f"/methods/{mash.id}", data=form | {"near": "3.6", "away": "over"}).status_code == 303
    now = methods.get(mash.id).settings
    assert now["near"] == pytest.approx(2) and now["away"] == "over"
    assert 'placeholder="3.6"' in client.get(f"/methods/{mash.id}").text
    form = settings(client, mash)
    refused = client.post(f"/methods/{mash.id}", data=form | {"near": "0"})
    assert refused.status_code == 400 and "A number above 0 is needed" in said(refused)
    # Another kind of values: that was close enough for a temperature
    assert client.post(f"/methods/{mash.id}", data=form | {"values": "humidity|percent"}).status_code == 303
    assert methods.get(mash.id).settings["near"] is None


def test_whats_to_do_in_a_step(client, methods):  # noqa: F811
    mash = soaks(methods)
    rows = f"/methods/{mash.id}/rows"
    form = table(client, mash)
    added = client.post(rows, data=form | {"do": "task.0"}, headers=HTMX)
    form = fields(added.text, 'id="rows-form"')
    # In the unit of the step's length
    assert form["row.0.task0_after_unit"] == form["row.0.length_unit"] == "hours" and form["row.0.task0_id"]
    grain = {"row.0.task0_text": "Add the grain", "row.0.task0_waits": "wait"}
    form = fields(client.post(rows, data=form | grain | {"do": "task.0"}, headers=HTMX).text, 'id="rows-form"')
    stir = {"row.0.task1_text": "Stir", "row.0.task1_after": "10", "row.0.task1_after_unit": "minutes"}
    form |= stir | {"row.0.task1_of": "end"}
    sent = client.post(rows, data=form)
    assert sent.status_code == 303, said(sent)
    [first, second] = methods.get(mash.id).rows[0].options["tasks"]
    assert (first["text"], first["after"], first["of"], first["waits"]) == ("Add the grain", 0.0, "begin", True)
    assert (second["text"], second["after"], second["of"], second["waits"]) == ("Stir", 600.0, "end", False)
    # Saved again it's the same, with the same IDs. One that's emptied goes, and so does one that's taken away.
    client.post(rows, data=table(client, mash))
    assert methods.get(mash.id).rows[0].options["tasks"] == [first, second]
    refused = client.post(
        rows, data=table(client, mash) | {"row.0.task1_after": "2", "row.0.task1_after_unit": "hours"}
    )
    assert refused.status_code == 400 and 'Step 1, "Stir" would come before the step' in said(refused)
    refused = client.post(rows, data=table(client, mash) | {"row.0.task1_after": "soon"})
    assert refused.status_code == 400 and 'when "Stir" comes needs a length of time' in said(refused)
    client.post(rows, data=table(client, mash) | {"row.0.task0_text": ""})
    assert methods.get(mash.id).rows[0].options["tasks"] == [second]
    form = fields(client.post(rows, data=table(client, mash) | {"do": "untask.0.0"}, headers=HTMX).text, "rows-form")
    client.post(rows, data=form)
    assert methods.get(mash.id).rows[0].options["tasks"] == []


def test_the_reminders_of_something_to_do(client, methods):  # noqa: F811
    mash = soaks(methods)
    rows = f"/methods/{mash.id}/rows"
    form = fields(client.post(rows, data=table(client, mash) | {"do": "task.0"}, headers=HTMX).text, 'id="rows-form"')
    assert form["row.0.task0_heads_up"] == form["row.0.task0_again"] == ""
    form |= {"row.0.task0_text": "Stir", "row.0.task0_heads_up": "5", "row.0.task0_again": "1.5"}
    sent = client.post(rows, data=form)
    assert sent.status_code == 303, said(sent)

    def stored():
        [task] = methods.get(mash.id).rows[0].options["tasks"]
        return task["heads_up"], task["again"]

    assert stored() == (300.0, 90.0)
    shown = table(client, mash)
    assert (shown["row.0.task0_heads_up"], shown["row.0.task0_again"]) == ("5", "1.5")
    client.post(rows, data=shown)
    assert stored() == (300.0, 90.0)
    refused = client.post(rows, data=shown | {"row.0.task0_again": "0.5"})
    assert refused.status_code == 400 and '"Stir" can be told of again after 1 minute at the soonest' in said(refused)
    refused = client.post(rows, data=shown | {"row.0.task0_heads_up": "early"})
    assert refused.status_code == 400 and 'when "Stir" is told of before it comes needs a number' in said(refused)
    client.post(rows, data=shown | {"row.0.task0_again": "", "row.0.task0_heads_up": "0"})
    assert stored() == (0.0, 0.0)


def test_a_row_with_only_something_to_do_is_not_an_empty_one(client, methods):  # noqa: F811
    mash = soaks(methods)
    form = table(client, mash) | {"row.2.task0_text": "Clean up", "row.2.does": "stay"}
    refused = client.post(f"/methods/{mash.id}/rows", data=form)
    assert refused.status_code == 400 and "Step 3: it needs a value" in said(refused)


HOT, KETTLE = (
    {"name": "Hot water", "kind": "temperature", "unit": "fahrenheit"},
    {"name": "Kettle full", "on_off": True},
)


def test_a_program_gets_other_values_in_its_settings(client, methods):  # noqa: F811
    mash = soaks(methods)
    page, form = f"/methods/{mash.id}", settings(client, mash)
    assert form["others"] == "1" and "other.0.name" not in form
    # One more field for each, without anything saved
    added = client.post(f"{page}/others", data=form | {"do": "add"}, headers=HTMX)
    assert 'name="other.0.name"' in added.text and methods.get(mash.id).settings["others"] == []
    hot = {"other.0.name": "Hot water", "other.0.values": "temperature|celsius", "other.0.was": "temperature|celsius"}
    more = hot | {"other.0.near": "2", "other.0.highest": "80", "other.1.name": "Pump", "other.1.values": "on_off"}
    # Another unit: what was typed is shown in it
    other = client.post(
        f"{page}/others", data=form | more | {"other.0.values": "temperature|fahrenheit", "do": "again"}, headers=HTMX
    )
    now = fields(f'<form id="x">{other.text}</form>', 'id="x"')
    assert (now["other.0.near"], now["other.0.highest"], now["other.0.was"]) == ("3.6", "176", "temperature|fahrenheit")
    assert now["other.1.name"] == "Pump" and "other.1.near" not in now
    sent = client.post(page, data=form | now)
    assert sent.status_code == 303, said(sent)
    [water, pump] = methods.get(mash.id).settings["others"]
    assert (water["id"], water["name"], water["kind"], water["unit"]) == (
        "hot_water",
        "Hot water",
        "temperature",
        "fahrenheit",
    )
    assert water["near"] == pytest.approx(2) and water["highest"] == pytest.approx(80)
    assert (pump["id"], pump["on_off"], pump["near"]) == ("pump", True, None)
    # As it was: to the last digit
    client.post(page, data=settings(client, mash))
    assert methods.get(mash.id).settings["others"] == [water, pump]
    assert "2 steps, 2 h, with 2 more values" in said(client.get("/methods"))
    for wrong, why in (
        ({"other.0.name": ""}, "It needs a name"),
        ({"other.0.near": "0"}, "A number above 0 is needed"),
        ({"other.0.highest": "hot"}, "A number is needed"),
        ({"other.1.name": "Hot water"}, 'Two of its values are called "Hot water"'),
    ):
        refused = client.post(page, data=settings(client, mash) | wrong)
        assert refused.status_code == 400 and why in said(refused), wrong
        assert 'name="other.1.name"' in refused.text
    # Without a script the whole page comes back, with what was typed
    whole = client.post(f"{page}/others", data=settings(client, mash) | {"name": "Brew", "do": "remove.0"})
    kept = fields(whole.text, 'id="settings"')
    assert kept["name"] == "Brew" and kept["other.0.name"] == "Pump" and "other.1.name" not in kept
    assert client.post(page, data=kept).status_code == 303
    assert [one["id"] for one in methods.get(mash.id).settings["others"]] == ["pump"]


def test_a_step_has_the_other_values_and_waits_for_one(client, methods):  # noqa: F811
    mash = soaks(methods, others=[HOT, KETTLE, {"name": "Power"}])
    rows, form = f"/methods/{mash.id}/rows", table(client, mash)
    # None of them is in it yet, and each can be added
    assert not [name for name in form if name.startswith("row.0.other")]
    assert client.get(f"/methods/{mash.id}").text.count('value="give.0.') == 3
    # What can be waited for: nothing measures a plain number
    assert client.get(f"/methods/{mash.id}").text.count(">Hot water</option>") == 2
    assert ">Power</option>" not in client.get(f"/methods/{mash.id}").text
    typed = {"row.0.other0": "167", "row.0.other1": "on", "row.0.other2": "75", "row.0.does": "nothing"}
    typed |= {"row.0.counts": "near", "row.0.by": "0", "row.0.side": "above", "row.0.near": "9"}
    typed |= {"row.0.longest": "2", "row.0.longest_unit": "hours", "row.0.attended": "1"}
    again = client.post(rows, data=form | typed | {"do": "again"}, headers=HTMX)
    assert fields(again.text, 'id="rows-form"')["row.0.other0"] == "167"
    sent = client.post(rows, data=form | typed)
    assert sent.status_code == 303, said(sent)
    first = methods.get(mash.id).rows[0].options
    assert first["others"] == {"hot_water": pytest.approx(75), "kettle_full": True, "power": 75.0}
    assert (first["counts"], first["by"], first["side"], first["near"]) == ("near", "hot_water", "above", 5.0)
    assert (first["longest"], first["then"], first["attended"]) == (7200, "stop", True)
    client.post(rows, data=table(client, mash))
    assert methods.get(mash.id).rows[0].options == first
    # A switch has no more and no less, and nothing is close to it
    form = table(client, mash)
    form.pop("row.0.attended")
    sent = client.post(rows, data=form | {"row.0.by": "1", "row.0.longest": "", "row.0.then": "next"})
    assert sent.status_code == 303, said(sent)
    second = methods.get(mash.id).rows[0].options
    assert (second["by"], second["side"], second["longest"]) == ("kettle_full", "near", 0.0)
    assert (second["then"], second["attended"]) == ("next", False)
    for wrong, why in (
        ({"row.0.other1": ""}, 'Step 1 waits for "Kettle full", and says "nothing from here"'),
        ({"row.0.other0": "warm"}, 'Step 1: "Hot water" needs a number, or nothing'),
        ({"row.0.by": ""}, "Step 1: it waits for the program's own value, and has none"),
        ({"row.0.longest": "long"}, "Step 1: it needs a length of time"),
        ({"row.0.longest": "2", "row.0.attended": "1"}, "Step 1: somebody should be there, so after its longest time"),
    ):
        refused = client.post(rows, data=table(client, mash) | wrong)
        assert refused.status_code == 400 and why in said(refused), wrong


def test_a_step_is_over_once_something_is_done(client, methods):  # noqa: F811
    mash = soaks(methods)
    rows = f"/methods/{mash.id}/rows"
    form = fields(client.post(rows, data=table(client, mash) | {"do": "task.0"}, headers=HTMX).text, 'id="rows-form"')
    client.post(rows, data=form | {"row.0.task0_text": "All of it is in", "row.0.task0_waits": "end"})
    [task] = methods.get(mash.id).rows[0].options["tasks"]
    assert (task["waits"], task["ends"]) == (False, True)
    assert table(client, mash)["row.0.task0_waits"] == "end"


def test_what_ticks_off_something_to_do(client, methods):  # noqa: F811
    mash = soaks(methods, others=[HOT, KETTLE, {"name": "Power"}])
    rows = f"/methods/{mash.id}/rows"

    added = client.post(rows, data=table(client, mash) | {"do": "task.0"}, headers=HTMX)
    form = fields(added.text, 'id="rows-form"')
    # A user does at first. A plain number can't be measured
    assert form["row.0.task0_by"] == "hand" and "row.0.task0_to" not in form
    assert "done once the measurement is" in said(added) and 'done once "Kettle full" is' in said(added)
    assert '"Power" is' not in said(added)
    full = form | {"row.0.task0_text": "Full", "row.0.task0_by": "1"}
    form = fields(client.post(rows, data=full | {"do": "again"}, headers=HTMX).text, 'id="rows-form"')
    assert form["row.0.task0_to"] == "on"
    client.post(rows, data=form)
    [task] = methods.get(mash.id).rows[0].options["tasks"]
    assert (task["by"], task["to"], task["side"]) == ("kettle_full", True, "above")
    # In the unit of the value: 172.4 °F are 78 °C
    hot = {"row.0.task0_by": "0", "row.0.task0_to": "172.4", "row.0.task0_side": "below"}
    sent = client.post(rows, data=table(client, mash) | hot)
    assert sent.status_code == 303, said(sent)
    [task] = methods.get(mash.id).rows[0].options["tasks"]
    assert (task["by"], task["side"]) == ("hot_water", "below") and task["to"] == pytest.approx(78)
    form = table(client, mash)
    assert (form["row.0.task0_by"], form["row.0.task0_to"], form["row.0.task0_side"]) == ("0", "172.4", "below")
    client.post(rows, data=form)
    assert methods.get(mash.id).rows[0].options["tasks"] == [task]
    refused = client.post(rows, data=form | {"row.0.task0_to": "warm"})
    assert refused.status_code == 400 and '"Full" needs the number it\'s done at' in said(refused)
    # The program's own
    client.post(rows, data=form | {"row.0.task0_by": "", "row.0.task0_side": "above"})
    assert methods.get(mash.id).rows[0].options["tasks"][0]["by"] == ""
    client.post(rows, data=table(client, mash) | {"row.0.task0_by": "hand"})
    [task] = methods.get(mash.id).rows[0].options["tasks"]
    assert (task["by"], task["to"], task["side"]) == (None, None, "above")


def test_which_value_of_a_program_is_chosen_on_a_devices_page(client, methods):  # noqa: F811
    mash = soaks(methods, others=[HOT, KETTLE, {"name": "Power"}])
    plain = soaks(methods)
    device = client.devices.add("function", "pid", name="Kettle")
    page = f"/functions/{device.id}"
    csrf = token(client.get(page))

    def shown(method, **more):
        run = client.devices.add("function", "run_program", options={"program": {"method": method.id}})
        typed = {"shown.setpoint_source": "1", "option.setpoint_source": "program", "shown.setpoint_run": "1"}
        typed |= {"option.setpoint_run": run.id, "csrf": csrf} | more
        return client.post(f"{page}/form", data=typed, headers=HTMX).text

    text = shown(mash)
    assert text.count("Hot water · Temperature, °F") == 1 and "The program's own value" in text
    # On and off is no setpoint, and can be a power
    assert text.count("Kettle full · On and off") == 1 and text.count("Power · Numbers") == 2
    assert "option.power_value" in text and "option.setpoint_or_own" not in text
    assert "option.setpoint_or_own" in shown(
        mash, **{"option.setpoint_value": "hot_water", "shown.setpoint_value": "1"}
    )
    # Nothing to choose from: nothing is asked
    assert "option.setpoint_value" not in shown(plain) and "option.power_value" not in shown(plain)
    # One that's chosen is there all the same
    was = shown(plain, **{"option.setpoint_value": "hot_water", "shown.setpoint_value": "1"})
    assert "hot_water · not a value of this program" in was


@pytest.mark.parametrize(
    ("step", "how"),
    [
        ({"length": 600}, "10 min"),
        ({"length": 0, "ends": "user"}, 'until you press "Next step"'),
        ({"length": 0, "tasks": [{"text": "Fill it", "waits": True}]}, "until what's to do is done"),
        ({"length": 0, "counts": "near", "tasks": [{"text": "Be there", "waits": True}]},
         "until 60 °C, then until what's to do is done"),
        ({"length": 600, "tasks": [{"text": "It's full", "ends": True}]}, "10 min, or until one of these is done"),
        ({"length": 0, "ends": "user", "longest": 1200, "tasks": [{"text": "It's full", "ends": True}]},
         "until one of these is done, 20 min at most"),
        ({"length": 600, "counts": "near", "side": "above"}, "10 min at 60 °C or more"),
    ],
)  # fmt: skip
def test_what_a_step_waits_for_is_said_before_its_added(client, methods, step, how):  # noqa: F811
    made = methods.add("program", "Brew", {"kind": "temperature", "unit": "celsius"})
    info = methods.set_rows(made.id, [{"name": "It", "value": 60} | step])
    assert [one.how for one in pages.steps_in_words(client.registry.units, info)] == [how]


def test_a_step_shows_only_the_values_it_has(client, methods):  # noqa: F811
    mash = soaks(methods, others=[HOT, KETTLE, {"name": "Power"}])
    rows = f"/methods/{mash.id}/rows"

    def after(form, do):
        return fields(client.post(rows, data=form | {"do": do}, headers=HTMX).text, 'id="rows-form"')

    form = after(table(client, mash), "give.0.0")
    # Empty at first, and it stays while other buttons are pressed
    assert form["row.0.other0"] == "" and after(form, "add.0")["row.0.other0"] == ""
    form = after(form | {"row.0.other0": "167"}, "give.0.1")
    assert (form["row.0.other0"], form["row.0.other1"]) == ("167", "on")
    # A new step has the same ones to fill in
    new = after(form, "add.0")
    assert (new["row.1.other0"], new["row.1.other1"], "row.1.other2" in new) == ("", "", False)
    # The program's own as well
    form = after(form, "drop.0.own")
    assert form["row.0.does"] == "nothing" and "row.0.value" not in form
    assert client.post(rows, data=form | {"row.0.counts": "always"}).status_code == 303
    first = methods.get(mash.id).rows[0].options
    assert (first["value"], first["others"]) == (None, {"hot_water": pytest.approx(75), "kettle_full": True})
    form = after(after(table(client, mash), "drop.0.0"), "give.0.own")
    assert "row.0.other0" not in form and (form["row.0.does"], form["row.0.value"]) == ("stay", "")
    assert client.post(rows, data=form | {"row.0.value": "150"}).status_code == 303
    assert methods.get(mash.id).rows[0].options["others"] == {"kettle_full": True}


def test_the_rest_of_a_step_is_in_words_and_open_where_it_has_to_be(client, methods):  # noqa: F811
    mash = soaks(methods, others=[HOT, KETTLE])
    page, rows = f"/methods/{mash.id}", f"/methods/{mash.id}/rows"
    shut = '<details class="step-more step-rest">'
    steps = len(methods.get(mash.id).rows)
    assert client.get(page).text.count(shut) == steps
    typed = {"row.0.other0": "167", "row.0.counts": "near", "row.0.by": "0", "row.0.side": "above"}
    typed |= {"row.0.longest": "4", "row.0.longest_unit": "hours", "row.0.within": "45", "row.0.within_unit": "minutes"}
    added = client.post(rows, data=table(client, mash) | typed | {"do": "task.0"}, headers=HTMX)
    assert added.text.count(shut) == steps - 1
    form = fields(added.text, 'id="rows-form"')
    form |= {"row.0.task0_text": "Add the grain", "row.0.task0_waits": "wait", "row.0.attended": "1"}
    says = (
        'Its time counts while "Hot water" is at 167 °F or more, which should take 45 min at most. Waits until it\'s '
        'done: "Add the grain". At most 4 h, then it stops there. Somebody should be there.'
    )
    # As it's typed, too
    assert says in said(client.post(rows, data=form | {"do": "draw"}, headers=HTMX))
    saved = client.post(rows, data=form)
    assert saved.status_code == 303 and saved.headers["location"].endswith("&open=0")
    there = client.get(saved.headers["location"])
    assert says in said(there) and there.text.count(shut) == steps - 1
    # What's wrong in a shut one is seen
    refused = client.post(rows, data=table(client, mash) | {"row.0.open": "", "row.0.longest": "long"})
    assert refused.status_code == 400 and refused.text.count(shut) == steps - 1
