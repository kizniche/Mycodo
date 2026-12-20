"""A module's options as a form: the fields, and what a posted form says."""

import sys

import pytest
from starlette.datastructures import FormData

from mycodo.web import forms

linux = pytest.mark.skipif(sys.platform == "win32", reason="The system's buses are links in /sys")

OPTIONS = [
    {"id": "label", "type": "text", "label": "Label"},
    {"id": "notes", "type": "multiline_text"},
    {"id": "key", "type": "secret"},
    {"id": "count", "type": "integer", "min": 1},
    {"id": "gain", "type": "number", "unit": "x"},
    {"id": "wait", "type": "duration"},
    {"id": "heater", "type": "boolean", "default": False},
    {"id": "samples", "type": "select", "choices": [1, 2, 4, 8]},
    {"id": "mode", "type": "select", "choices": [{"value": "fast", "label": "Fast"}, {"value": "exact"}]},
    {"id": "days", "type": "multi_select", "choices": ["mon", "tue", "wed"]},
    {"id": "at", "type": "time_of_day"},
    {"id": "on", "type": "date"},
    {"id": "pin", "type": "gpio_pin"},
    {"id": "i2c", "type": "i2c", "addresses": ["0x48", "0x49"]},
    {"id": "spi", "type": "spi"},
    {"id": "port", "type": "uart"},
    {"id": "tag", "type": "bluetooth"},
    {"id": "formula", "type": "code"},
    {"id": "source", "type": "measurement"},
    {"id": "settle", "type": "duration", "show_if": {"option": "mode", "equals": "exact"}},
]


def form(**typed):
    """A form with every option on it, and what was typed into some."""
    sent = [(f"shown.{option['id']}", "1") for option in OPTIONS]
    for name, value in typed.items():
        name = name.replace("__", ".")
        for one in value if isinstance(value, list) else [value]:
            sent.append((f"option.{name}", one))
    return FormData(sent)


def test_what_was_typed_becomes_values_of_each_options_type():
    typed = form(
        label=" North ",
        notes="first\nsecond\n",
        key="s3cret",
        count="8",
        gain="1.5",
        wait="30",
        heater="1",
        samples="4",
        mode="exact",
        days=["mon", "wed"],
        at="06:30",
        on="2026-12-24",
        pin="GPIO17",
        i2c__bus="3",
        i2c__address="4A",
        spi__bus="0",
        spi__device="1",
        port__device="/dev/serial0",
        port__baud="115200",
        tag__address="aa:bb:cc:dd:ee:ff",
        formula="value * 2\n",
        settle="5",
    )
    values = forms.read(OPTIONS, typed, {"source": {"measurement": "kept"}}, may_edit_code=True)
    assert values == {
        "label": "North",
        "notes": "first\nsecond\n",
        "key": "s3cret",
        "count": 8,
        "gain": 1.5,
        "wait": 30.0,
        "heater": True,
        # A choice that's a number comes back as one, though a form only has text
        "samples": 4,
        "mode": "exact",
        "days": ["mon", "wed"],
        "at": "06:30",
        "on": "2026-12-24",
        "pin": "GPIO17",
        # An address is written the one way the option knows
        "i2c": {"bus": 3, "address": "0x4a"},
        "spi": {"bus": 0, "device": 1},
        "port": {"device": "/dev/serial0", "baud": 115200},
        "tag": {"address": "AA:BB:CC:DD:EE:FF"},
        "formula": "value * 2\n",
        "settle": 5.0,
        # An option the pages can't edit keeps what it had
        "source": {"measurement": "kept"},
    }


def test_nothing_typed_is_no_value_and_a_box_that_isnt_ticked_is_off():
    values = forms.read(OPTIONS, form(), {"heater": True, "key": "saved", "days": ["mon"]}, may_edit_code=True)
    assert values["heater"] is False and values["days"] == []
    # None for a password or key keeps the saved one, which the page never had
    assert values["key"] is None
    for option in ("label", "notes", "count", "gain", "wait", "samples", "mode", "at", "on", "pin", "i2c", "spi"):
        assert values[option] is None, option
    assert values["port"] is None and values["tag"] is None and values["formula"] is None


def test_what_isnt_a_value_of_the_type_is_passed_on_for_the_check_to_name():
    typed = form(count="many", gain="1,5", samples="16", i2c__bus="one", i2c__address="0x48")
    values = forms.read(OPTIONS, typed, {})
    assert (values["count"], values["gain"], values["samples"]) == ("many", "1,5", "16")
    assert values["i2c"] == {"bus": "one", "address": "0x48"}


def test_an_option_that_wasnt_on_the_form_keeps_its_value():
    current = {"label": "North", "heater": True, "settle": 5.0, "formula": "value * 2"}
    # Only the label was on the form: hidden options, and a box that wasn't there, aren't taken as empty
    typed = FormData([("shown.label", "1"), ("option.label", "South"), ("option.heater", ""), ("option.settle", "9")])
    assert forms.read(OPTIONS, typed, current) == current | {"label": "South"}
    # Code is only taken from a user whose role may set it
    typed = FormData([("shown.formula", "1"), ("option.formula", "import os")])
    assert forms.read(OPTIONS, typed, current)["formula"] == "value * 2"
    assert forms.read(OPTIONS, typed, current, may_edit_code=True)["formula"] == "import os"


def test_the_fields_of_a_form(tmp_path):
    values = {"mode": "fast", "samples": 4, "days": ["tue"], "i2c": {"bus": 1, "address": "0x49"}, "key": None}
    errors = {"count": "Input should be greater than or equal to 1", "i2c.address": "String should match pattern"}
    found = forms.fields(OPTIONS, values, errors, saved_secrets=["key"], sys=tmp_path)
    by_id = {one.id: one for one in found}
    # Hidden by another option until that has the value it waits for
    assert "settle" not in by_id
    assert "settle" in {one.id for one in forms.fields(OPTIONS, values | {"mode": "exact"}, sys=tmp_path)}
    # The option that shows it has the form drawn again when it changes
    assert by_id["mode"].controls and not by_id["samples"].controls
    # A label of its own, or one made from its ID or its type
    assert (by_id["label"].label, by_id["count"].label, by_id["i2c"].label) == ("Label", "Count", "I2C bus and address")
    assert [(one.value, one.label, one.selected) for one in by_id["mode"].choices] == [
        ("fast", "Fast", True),
        ("exact", "exact", False),
    ]
    assert [one.value for one in by_id["samples"].choices if one.selected] == ["4"]
    assert [one.value for one in by_id["days"].choices if one.selected] == ["tue"]
    # What's wrong with an option or a part of it is at its field
    assert by_id["count"].error == "Input should be greater than or equal to 1"
    assert by_id["i2c"].error == "String should match pattern" and by_id["label"].error is None
    assert by_id["key"].saved and by_id["key"].value is None
    assert [one.value for one in by_id["i2c"].choices if one.selected] == ["0x49"]
    # No bus on this system: a number is typed
    assert by_id["i2c"].buses == []
    # Code only for a role that may set it, and a reference isn't edited on these pages yet
    assert not by_id["formula"].editable and not by_id["source"].editable and by_id["label"].editable
    assert {one.id: one for one in forms.fields(OPTIONS, values, may_edit_code=True, sys=tmp_path)}["formula"].editable


@linux
def test_an_i2c_option_lists_the_systems_buses_with_what_each_is(tmp_path):
    from ..hardware.test_i2c import make_system

    make_system(tmp_path)
    option = [{"id": "i2c", "type": "i2c"}]
    (found,) = forms.fields(option, {"i2c": {"bus": 3, "address": "0x40"}}, sys=tmp_path / "sys")
    labels = {one.value: one.label for one in found.buses}
    assert labels["1"] == "Bus 1: pins 3 and 5 of the 40-pin header"
    assert labels["11"] == "Bus 11: a USB adapter"
    assert [one.value for one in found.buses if one.selected] == ["3"]
    # A bus that was chosen and isn't there now is still listed, and said to be gone
    (found,) = forms.fields(option, {"i2c": {"bus": 7, "address": "0x40"}}, sys=tmp_path / "sys")
    assert found.buses[-1].label == "Bus 7: not on this system now" and found.buses[-1].selected


@linux
def test_the_bus_that_is_marked_is_the_one_the_device_follows(tmp_path):
    from ..hardware.test_i2c import make_system

    make_system(tmp_path)
    option = [{"id": "i2c", "type": "i2c"}]
    # Saved on bus 12, the USB adapter in port 1-1.3. Since then the two adapters swapped numbers:
    # the daemon opens that adapter under its new number, and the page marks the same one.
    saved = {"bus": 12, "address": "0x40", "path": "platform/scb/usb1/1-1/1-1.3/1-1.3:1.0"}
    (found,) = forms.fields(option, {"i2c": saved}, sys=tmp_path / "sys")
    (marked,) = [one for one in found.buses if one.selected]
    assert (marked.value, marked.label) == ("11", "Bus 11: a USB adapter (was bus 12 when this was saved)")
    # The same number as saved: nothing to say
    (found,) = forms.fields(option, {"i2c": saved | {"bus": 11}}, sys=tmp_path / "sys")
    assert [one.label for one in found.buses if one.selected] == ["Bus 11: a USB adapter"]
    # The bus that was meant is gone: an entry of its own is marked, not whatever has its number now
    (found,) = forms.fields(option, {"i2c": saved | {"path": "platform/scb/usb9/gone"}}, sys=tmp_path / "sys")
    assert [one.value for one in found.buses if one.selected] == ["kept"]


@linux
def test_a_bus_that_is_gone_isnt_taken_for_whatever_has_its_number_now(tmp_path):
    from ..hardware.test_i2c import make_system

    make_system(tmp_path)
    option = [{"id": "i2c", "type": "i2c"}]
    # Set up on an adapter that has been unplugged since. Another adapter has its number, 12, now.
    saved = {"bus": 12, "address": "0x40", "path": "platform/scb/usb1/1-1/1-1.9/1-1.9:1.0"}
    (found,) = forms.fields(option, {"i2c": saved}, sys=tmp_path / "sys")
    (marked,) = [one for one in found.buses if one.selected]
    # An entry of its own is marked, not the other adapter: choosing that one is the user's own doing
    assert (marked.value, marked.label) == ("kept", "Bus 12: the bus this was set up on isn't on this system now")
    assert [one.label for one in found.buses if one.value == "12"] == ["Bus 12: a USB adapter"]
    # Saved as shown, the device still follows the adapter it was set up on
    sent = FormData([("shown.i2c", "1"), ("option.i2c.bus", "kept"), ("option.i2c.address", "0x41")])
    assert forms.read(option, sent, {"i2c": saved}) == {"i2c": saved | {"address": "0x41"}}
    # Choosing bus 12 is asking for what has that number now
    sent = FormData([("shown.i2c", "1"), ("option.i2c.bus", "12"), ("option.i2c.address", "0x40")])
    assert forms.read(option, sent, {"i2c": saved}) == {"i2c": {"bus": 12, "address": "0x40"}}
