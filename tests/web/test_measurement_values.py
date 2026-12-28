# The fixtures of test_devices.py are used by name
# ruff: noqa: F811
"""Values of a measurement on the pages: typed in the unit that's shown, stored in the one its values are in, and an
option that can change while its page is open."""

import json
import re

import pytest
from starlette.datastructures import FormData

from mycodo.units import Units
from mycodo.units.shown import in_unit
from mycodo.web import forms

from .test_devices import GAUGE, REGULATOR, as_role, client, daemon  # noqa: F401

UNITS = Units()
OPTIONS = [
    # Before the measurement it's of: that's found all the same
    {"id": "setpoint", "type": "measurement_value", "of": "air", "label": "Setpoint", "live": True},
    {"id": "air", "type": "measurement", "label": "Air"},
    {"id": "band", "type": "measurement_value", "of": "air", "difference": True, "label": "Band", "default": 0},
    {"id": "gain", "type": "measurement_value", "of": "air", "per": True, "unit": "% per {unit}", "label": "Gain"},
    {"id": "period", "type": "duration", "label": "Period", "live": True},
]
# By its ID: the unit it's stored in, and the one it's shown in
MEASURED = {"c": ("celsius", "celsius"), "f": ("celsius", "fahrenheit"), "in_f": ("fahrenheit", "fahrenheit")}
SAVED = {"air": {"measurement": "f"}, "setpoint": 23.456789, "band": 1.0, "gain": 18.0, "period": 30.0}


def shown(values, saved=None, measured=MEASURED, options=OPTIONS, **more):
    picks = forms.Picks(measurements=[forms.Pick(one, one) for one in measured], measured=measured)
    return {one.id: one for one in forms.fields(options, values, units=UNITS, picks=picks, saved=saved, **more)}


def sent(fields, **typed):
    """What a browser sends for these fields, with some typed over."""
    form = {}
    for one in fields.values():
        if not one.editable:
            continue
        form[f"shown.{one.id}"] = "1"
        if one.was is not None:
            form[f"was.{one.id}"] = one.was
        if one.in_unit is not None:
            form[f"unit.{one.id}"] = one.in_unit.unit
        value = one.value.get(one.type) if isinstance(one.value, dict) else one.value
        form[f"option.{one.id}"] = one.text if one.in_unit is not None else str("" if value is None else value)
    return FormData(form | {f"option.{name}": text for name, text in typed.items()})


def read(form, current, measured=MEASURED, options=OPTIONS, **more):
    return forms.read(options, form, current, units=UNITS, measured=measured, **more)


def test_its_shown_in_the_unit_the_measurement_is():
    fields = shown(SAVED)
    texts = {name: (fields[name].text, fields[name].in_unit.said) for name in ("setpoint", "band", "gain")}
    # A difference has no offset, and what's per degree goes the other way round
    assert texts["band"] == ("1.8", "°F") and texts["gain"] == ("10", "% per °F")
    assert texts["setpoint"][1] == "°F" and float(texts["setpoint"][0]) == pytest.approx(74.2222202)
    assert fields["air"].controls


def test_what_isnt_typed_keeps_every_digit_and_what_is_is_converted():
    fields = shown(SAVED)
    assert read(sent(fields), SAVED) == SAVED
    typed = read(sent(fields, setpoint="75.2", band="3.6", gain="5"), SAVED)
    assert (typed["setpoint"], typed["band"], typed["gain"]) == pytest.approx((24, 2, 9))
    assert read(sent(fields, setpoint=""), SAVED)["setpoint"] is None
    assert read(sent(fields, setpoint="warm"), SAVED)["setpoint"] == "warm"
    # As it's shown again after it was refused, or drawn again for another option
    again = shown(typed | {"gain": "x"}, SAVED)
    assert (again["setpoint"].text, again["band"].text, again["gain"].text) == ("75.2", "3.6", "x")


def test_one_thats_changed_while_the_page_is_open_stays_changed():
    fields = shown(SAVED)
    now = SAVED | {"setpoint": 25.0, "period": 60.0}
    # Someone changes the gain on a page that has the older setpoint and period
    typed = read(sent(fields, gain="5"), now)
    assert (typed["setpoint"], typed["period"]) == (25, 60) and typed["gain"] == pytest.approx(9)
    # What they change themselves counts, also when the page was drawn again in between
    typed = read(sent(fields, setpoint="68", period="10"), now)
    assert typed["setpoint"] == pytest.approx(20) and typed["period"] == 10
    typed = read(sent(shown(typed, now)), now)
    assert typed["setpoint"] == pytest.approx(20) and typed["period"] == 10


def test_another_measurement_leaves_the_number_and_changes_its_unit():
    saved = SAVED | {"setpoint": 24.0, "air": {"measurement": "c"}}
    drawn = read(sent(shown(saved), air="f"), saved)
    fields = shown(drawn, saved)
    assert (fields["setpoint"].text, fields["setpoint"].in_unit.said) == ("24", "°F")
    assert read(sent(fields), saved)["setpoint"] == pytest.approx((24 - 32) / 1.8)
    # Also one that's stored in another unit
    fields = shown(read(sent(shown(saved), air="in_f"), saved), saved)
    assert fields["setpoint"].text == "24" and read(sent(fields), saved)["setpoint"] == 24
    # Saved before the page was drawn again: what was typed beside °C isn't taken for °F
    wrong = {}
    read(sent(shown(saved), air="f"), saved, wrong=wrong)
    assert set(wrong) == {"setpoint", "band", "gain"} and "°F now" in wrong["setpoint"]


def test_a_page_that_has_another_unit_than_the_measurement_has_now():
    fields, now = shown(SAVED), MEASURED | {"f": ("celsius", "celsius")}
    wrong = {}
    assert read(sent(fields), SAVED, now, wrong=wrong) == SAVED and not wrong
    read(sent(fields, setpoint="75"), SAVED, now, wrong=wrong)
    assert list(wrong) == ["setpoint"] and "in °C now" in wrong["setpoint"]


def test_without_a_measurement_it_says_so_and_is_kept():
    fields = shown(SAVED | {"air": None})
    assert not fields["setpoint"].editable and fields["setpoint"].note == forms.CHOOSE_FIRST
    assert read(sent(fields), SAVED | {"air": None})["setpoint"] == SAVED["setpoint"]
    # A new one, whose first gain is for a degree of the unit it's stored in
    new = {"air": None, "setpoint": None, "band": 0, "gain": 18.0, "period": 30}
    fields = shown(read(sent(shown(new), air="f"), new), new)
    assert fields["gain"].text == "10" and fields["setpoint"].text == ""
    assert read(sent(fields, setpoint="77"), new)["gain"] == 18


@pytest.mark.parametrize("value", [22.5, 1013.25, 1 / 3, 0.00012345, 123456789.5, -40, 0, 1e-9])
@pytest.mark.parametrize("option", [{}, {"difference": True}, {"per": True}])
def test_a_typed_number_is_shown_as_it_was_typed(value, option):
    how = in_unit(option, UNITS, "celsius", "fahrenheit")
    text = f"{value:.10g}"
    assert float(how.shown(how.typed(text))) == pytest.approx(float(text), rel=1e-9, abs=1e-12)


def test_a_unit_thats_no_line_is_shown_as_stored_for_a_difference():
    units = Units.with_own(
        {"kinds": [], "units": [["odd", "Odd", "od"]], "conversions": [["celsius", "odd", "2 ** (x / 10)"]]}
    )
    assert in_unit({"difference": True}, units, "celsius", "odd").unit == "celsius"
    assert in_unit({}, units, "celsius", "gone").unit == "celsius"


def test_in_a_list_and_for_a_command():
    options = [
        {
            "id": "steps",
            "type": "group_list",
            "options": [
                {"id": "air", "type": "measurement"},
                {"id": "at", "type": "measurement_value", "of": "air", "label": "At"},
            ],
        }
    ]
    item = {"id": "0" * 32, "air": {"measurement": "f"}, "at": 20.0}
    field = shown({"steps": [item]}, options=options)["steps"]
    inner = {one.id: one for one in field.items[0].fields}
    assert inner["steps.0.at"].text == "68"
    form = {"shown.steps": "1", "option.steps.0.id": item["id"], **dict(sent(inner, **{"steps.0.at": "77"}))}
    assert read(FormData(form), {"steps": [item]}, options=options)["steps"][0]["at"] == pytest.approx(25)

    # A command's field is of the measurement the device has chosen
    asked = [{"id": "by", "type": "measurement_value", "of": "air", "difference": True, "label": "By"}]
    fields = shown({"by": None}, options=asked, around=SAVED)
    assert fields["by"].in_unit.said == "°F"
    assert read(sent(fields, by="1.8"), {}, options=asked, around=SAVED) == {"by": pytest.approx(1)}


# The pages

HOLDER = """
from mycodo.module import Function

MODULE = {
    "kind": "function", "id": "holder", "name": "Holder", "period": 30,
    "options": [
        {"id": "air", "type": "measurement", "label": "Air", "required": True},
        {"id": "setpoint", "type": "measurement_value", "of": "air", "label": "Setpoint", "live": True, "max": 50},
        {"id": "gain", "type": "measurement_value", "of": "air", "per": True, "unit": "% per {unit}",
         "label": "Gain", "default": 18, "live": True},
        {"id": "key", "type": "secret", "label": "Key", "live": True},
    ],
    "commands": [{"id": "set_it", "label": "Set it", "fields": [
        {"id": "to", "type": "measurement_value", "of": "air", "label": "To", "required": True}]}],
}


class Holder(Function):
    def run(self):
        pass

    def set_it(self, to):
        self.save_options(setpoint=to)
"""


@pytest.fixture
def holder(client, write_module):
    client.registry.add_file(write_module(HOLDER, "holder.py"))
    assert client.registry.problems == {}
    probe = client.devices.add("input", "gauge", name="Probe", options={"label": "Air"})
    air = next(one for one in probe.measurements if one.kind == "temperature")
    client.devices.update_measurement(air.id, display_unit="fahrenheit")
    options = {"air": {"measurement": air.id}, "setpoint": 20.123456789, "key": "a-password"}
    client.air = air.id
    return client.devices.add("function", "holder", name="Tent", options=options)


def form_of(page, at="options"):
    """The fields of the options' form on a page, as a browser sends them."""
    part = page.text.split(f'id="{at}"', 1)[1].split("</form>" if at == "options" else "</section>", 1)[0]
    found = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', part))
    found |= dict(re.findall(r'<input name="([^"]+)" value="([^"]*)"', part))
    selects = re.findall(r'<select name="([^"]+)".*?</select>', part, re.S)
    for name in selects:
        chosen = re.search(rf'<select name="{re.escape(name)}".*?<option value="([^"]*)" selected', part, re.S)
        found[name] = chosen.group(1) if chosen else ""
    return {name: value.replace("&#34;", '"') for name, value in found.items()}


def test_on_the_page(client, daemon, holder):
    page = client.get(f"/functions/{holder.id}")
    form = form_of(page)
    assert form["option.gain"] == "10" and form["unit.setpoint"] == "fahrenheit"
    assert "% per °F" in page.text and json.loads(form.get("was.air", "null")) is None
    assert "a-password" not in page.text and "was.key" not in page.text

    # Set by a command meanwhile, and the gain on the page
    client.devices.change_options(holder.id, {"setpoint": 25.0})
    more = {"csrf": client.csrf, "name": "Tent", "period": "30", "log_level": "info"}
    assert client.post(f"/functions/{holder.id}", data=more | form | {"option.gain": "5"}).status_code == 303
    saved = client.devices.get(holder.id, secrets=True).options
    assert saved["setpoint"] == 25 and saved["gain"] == pytest.approx(9) and saved["key"] == "a-password"

    # Drawn again with what's typed
    form = form_of(client.get(f"/functions/{holder.id}")) | {"option.setpoint": "68.5"}
    drawn = client.post(f"/functions/{holder.id}/form", data=more | form)
    assert 'name="option.setpoint" value="68.5"' in drawn.text
    # Too high: said beside it, with what was typed
    refused = client.post(f"/functions/{holder.id}", data=more | form | {"option.setpoint": "500"})
    assert refused.status_code == 400 and 'value="500"' in refused.text

    # The measurement is shown in another unit since: typed in the old one, it isn't taken
    client.devices.update_measurement(client.air, display_unit="celsius")
    refused = client.post(f"/functions/{holder.id}", data=more | form)
    assert refused.status_code == 400 and "typed in another unit" in refused.text
    assert client.devices.get(holder.id).options["setpoint"] == 25


def test_a_commands_field(client, daemon, holder):
    client.devices.update(holder.id, enabled=True)
    page = client.get(f"/functions/{holder.id}")
    form = form_of(page, "commands")
    assert form["unit.to"] == "fahrenheit"
    at = f"/functions/{holder.id}/commands/set_it"
    more = {"csrf": client.csrf} | form | {"option.to": "77"}
    assert client.post(at, data=more).status_code == 200
    assert daemon.asked_for[-1][2:4] == ("set_it", {"to": pytest.approx(25)})
    client.devices.update_measurement(client.air, display_unit="celsius")
    assert "Not run" in client.post(at, data=more).text and len(daemon.asked_for) == 1


def test_the_daemon_is_told_of_the_unit(client, daemon, holder):
    probe = next(one for one in client.devices.all("input"))
    form = {"csrf": client.csrf}
    for one in probe.measurements:
        form |= {f"name.{one.id}": one.name, f"enabled.{one.id}": "1", f"unit.{one.id}": one.display_unit or ""}
    form[f"unit.{client.air}"] = "celsius"
    daemon.reloaded.clear()
    assert client.post(f"/inputs/{probe.id}/measurements", data=form).status_code == 303
    assert daemon.reloaded == [("units of", probe.id)]
