"""A module's options as a form: the fields, and what a posted form says."""

import sys

import pytest
from starlette.datastructures import FormData

from mycodo.registry import options as option_tools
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
    {"id": "plan", "type": "method"},
    {"id": "target", "type": "measurement_value", "of": "source"},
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
        source="2f0e7b0c-5d1c-4f0e-9f43-0a3c1c6f7b11",
        plan="a-method",
        settle="5",
    )
    values = forms.read(OPTIONS, typed, {"target": 21.5}, may_edit_code=True)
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
        # What's chosen of another device, and a method, is kept by its ID
        "source": {"measurement": "2f0e7b0c-5d1c-4f0e-9f43-0a3c1c6f7b11"},
        "plan": {"method": "a-method"},
        # An option the pages can't edit keeps what it had
        "target": 21.5,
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


def test_what_comes_up_in_an_item_begins_at_its_default():
    inner = [
        {"id": "at", "type": "select", "choices": ["time", "sunset"], "default": "time"},
        {"id": "place", "type": "number", "show_if": {"option": "at", "equals": "sunset"}},
        {"id": "minutes", "type": "integer", "default": 0, "show_if": {"option": "at", "equals": "sunset"}},
        {
            "id": "zenith",
            "type": "select",
            "choices": ["normal", "own"],
            "default": "normal",
            "show_if": {"option": "at", "equals": "sunset"},
        },
        {"id": "angle", "type": "number", "default": 94, "show_if": {"option": "zenith", "equals": "own"}},
    ]
    options = [{"id": "times", "type": "group_list", "options": inner}]

    def drawn(values):
        """What each item's fields are filled in with, an empty one that was asked for last."""
        (found,) = forms.fields(options, values, form=FormData([("shown.times", "1"), ("add.times", "1")]))
        return [{one.id.rsplit(".", 1)[1]: one.value for one in item.fields} for item in found.items]

    def chosen(**typed):
        """What the form says with these in the empty item."""
        sent = [("shown.times", "1"), ("option.times.0.id", "")]
        for name, value in typed.items():
            sent += [(f"shown.times.0.{name}", "1"), (f"option.times.0.{name}", value)]
        return forms.read(options, FormData(sent), {})

    empty = {"at": None}
    assert drawn({}) == [empty]
    # A sunset is chosen in the empty one: what comes up with it is filled in
    assert drawn(chosen(at="sunset")) == [{"at": "sunset", "place": None, "minutes": 0, "zenith": "normal"}, empty]
    # So is what comes up with that one, and what was emptied stays empty
    own = {"at": "sunset", "place": 51.5, "minutes": None, "zenith": "own", "angle": 94}
    assert drawn(chosen(at="sunset", place="51.5", minutes="", zenith="own")) == [own, empty]


def test_how_many_empty_boxes_a_list_has():
    def boxes(items, form=None, ready=(), **more):
        """How many boxes there are, and whether another can be added."""
        option = {"id": "pumps", "type": "group_list", "options": [{"id": "name", "type": "text"}]} | more
        (found,) = forms.fields([option], {"pumps": items}, form=form, ready=ready)
        return len(found.items), found.can_add

    def sent(*places, **more):
        found = [("shown.pumps", "1"), *((f"option.pumps.{place}.id", "") for place in places)]
        return FormData([*found, *((name.replace("_", "."), "1") for name in more)])

    one = {"id": "a", "name": "Pump"}
    # An empty one only where there's nothing yet and it's needed, or it's the first thing to do
    assert boxes([]) == (0, True) and boxes([], min_items=1) == (1, True) and boxes([], ready=["pumps"]) == (1, True)
    assert boxes([one], min_items=1) == (1, True)
    # Drawn again: those that were there stay, one is added unless there's an empty one, and those taken away are gone
    assert boxes([one], sent(0)) == (1, True) and boxes([one], sent(0, add_pumps=1)) == (2, True)
    assert boxes([one], sent(0, 1)) == (2, True) and boxes([one], sent(0, 1, add_pumps=1)) == (2, True)
    gone = FormData([*sent(0, 1).multi_items(), ("option.pumps.1.remove", "1")])
    assert boxes([one], gone) == (1, True) and boxes([], gone, min_items=1) == (1, True)
    assert boxes([], FormData([*sent(0).multi_items(), ("option.pumps.0.remove", "1")]), min_items=1) == (0, True)
    # Not more than there may be
    assert boxes([one], sent(0, add_pumps=1), max_items=2) == (2, False)
    assert boxes([one, one], sent(0, 1, add_pumps=1), max_items=2) == (2, False)
    # A list that wasn't on the form, since another option hid it
    assert boxes([], FormData([]), min_items=1) == (1, True)
    # What isn't the number of a box is none
    assert boxes([], FormData([("shown.pumps", "1"), ("option.pumps.x.id", "")])) == (0, True)


def test_the_empty_item_isnt_added_for_a_box_that_isnt_ticked():
    inner = [{"id": "name", "type": "text"}, {"id": "counts", "type": "boolean", "default": True}]
    options = [{"id": "pumps", "type": "group_list", "options": inner}]
    sent = [("shown.pumps", "1"), ("option.pumps.0.id", "")]
    sent += [("shown.pumps.0.name", "1"), ("option.pumps.0.name", ""), ("shown.pumps.0.counts", "1")]
    # A new item's box begins unticked, also one that's on by default
    assert forms.read(options, FormData(sent), {}) == {"pumps": []}
    ticked = forms.read(options, FormData([*sent, ("option.pumps.0.counts", "1")]), {})
    assert ticked["pumps"][0]["counts"] is True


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
    # Code only for a role that may set it. What's chosen of another device needs the others to choose
    # from, and so does a method. A value of a measurement needs the measurement.
    assert not by_id["formula"].editable and not by_id["source"].editable and by_id["label"].editable
    assert not by_id["plan"].editable and not by_id["target"].editable
    assert {one.id: one for one in forms.fields(OPTIONS, values, may_edit_code=True, sys=tmp_path)}["formula"].editable


def test_a_serial_port_is_chosen_from_those_there_are(monkeypatch):
    monkeypatch.setattr(forms, "ports", lambda: ["/dev/serial0", "/dev/ttyUSB0"])
    (found,) = forms.fields([{"id": "uart", "type": "uart"}], {"uart": {"device": "/dev/ttyUSB0", "baud": 9600}})
    assert found.ports == ["/dev/serial0", "/dev/ttyUSB0"] and found.value["device"] == "/dev/ttyUSB0"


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


PINS = {
    "board": {"id": "raspberry_pi_cm4", "name": "Raspberry Pi Compute Module 4", "tested": True},
    "pins": [
        {"name": "GPIO0", "header": 27, "also": "ID EEPROM of a HAT", "reserved": True, "holder": "the system (i2c)"},
        {"name": "GPIO2", "header": 3, "also": "I2C1 SDA", "holder": "the system (i2c-gpio)", "device_id": None},
        {"name": "GPIO17", "header": 11, "also": "", "holder": "Heater", "device_id": "id-heater"},
        {"name": "GPIO18", "header": 12, "also": "I2S clock", "holder": "", "pwm": "hardware"},
        {"name": "GPIO26", "header": 37, "also": "", "holder": "", "pwm": "software"},
        {"name": "GPIO27", "header": 13, "also": "", "holder": "", "pwm": None},
    ],
}


def test_a_pin_is_chosen_from_the_boards_with_who_has_each():
    options = [{"id": "pin", "type": "gpio_pin", "label": "Pin"}, {"id": "fan", "type": "gpio_pin", "can": "pwm"}]
    pin, fan = forms.fields(options, {"pin": "gpio27"}, pins=PINS, device_id="id-fan")
    # The pins a HAT's ID chip is on aren't offered. The rest say where they are and who has them.
    assert [(choice.value, choice.label, choice.selected) for choice in pin.choices] == [
        ("GPIO2", "GPIO2 · pin 3 · I2C1 SDA · used by the system (i2c-gpio)", False),
        ("GPIO17", "GPIO17 · pin 11 · used by Heater", False),
        # Set up for PWM, a pin is used with PWM only
        ("GPIO18", "GPIO18 · pin 12 · I2S clock · set up for hardware PWM", False),
        ("GPIO26", "GPIO26 · pin 37 · set up for software PWM", False),
        ("GPIO27", "GPIO27 · pin 13", True),
    ]
    assert pin.note == ""
    # An option that wants PWM says which pins have it now
    assert [choice.label for choice in fan.choices][2:] == [
        "GPIO18 · pin 12 · I2S clock · hardware PWM",
        "GPIO26 · pin 37 · software PWM",
        "GPIO27 · pin 13 · PWM not set up",
    ]
    assert not any(choice.selected for choice in fan.choices)
    # The pin the device itself has isn't one that's taken
    (own,) = forms.fields(options[:1], {"pin": "GPIO17"}, pins=PINS, device_id="id-heater")
    assert [(choice.label, choice.selected) for choice in own.choices][1] == ("GPIO17 · pin 11", True)
    # A pin saved for another board stays until another is chosen
    (other,) = forms.fields(options[:1], {"pin": "PA7"}, pins=PINS)
    assert (other.choices[0].value, other.choices[0].label, other.choices[0].selected) == (
        "PA7",
        "PA7 · not a pin of this board",
        True,
    )
    # Without the daemon's list a pin is typed, as before
    (typed,) = forms.fields(options[:1], {"pin": "GPIO17"})
    assert typed.choices == [] and typed.value == "GPIO17"
    assert forms.fields(options[:1], {}, pins={"board": {}, "pins": []})[0].choices == []
    # An answer that isn't the list it should be is a typed pin too, not an error page
    for odd in (
        {"board": None, "pins": [{"name": "GPIO17"}]},
        {"board": {}, "pins": "GPIO17"},
        {"board": {}, "pins": [{"header": 11}]},
        {"board": {}, "pins": [17]},
        {"pins": None},
        {"board": "cm4", "pins": [{"name": "GPIO17"}]},
        {"board": ["cm4"], "pins": [{"name": "GPIO17"}]},
    ):
        (field,) = forms.fields(options[:1], {"pin": "GPIO17"}, pins=odd)
        assert field.value == "GPIO17" and field.note == "", odd
        assert field.choices == [] or field.choices[0].value == "GPIO17", odd


def test_a_board_mycodo_wasnt_run_on_or_doesnt_know_says_so():
    options = [{"id": "pin", "type": "gpio_pin"}]
    untried = PINS | {"board": {"id": "raspberry_pi_5", "name": "Raspberry Pi 5", "tested": False}}
    assert forms.fields(options, {}, pins=untried)[0].note == (
        "Raspberry Pi 5: written from its documentation, and not tried on one yet."
    )
    unknown = {
        "board": {"id": "generic", "name": "This system", "tested": False},
        "pins": [{"name": "gpio-a:3", "header": None, "also": "", "holder": ""}],
    }
    (pin,) = forms.fields(options, {}, pins=unknown)
    assert [choice.label for choice in pin.choices] == ["gpio-a:3"]
    assert pin.note == "Mycodo has no description of this board: these are the lines as the system names them."


CHOOSING = [
    {"id": "fan", "type": "channel", "types": ["on_off"]},
    {"id": "any", "type": "channel"},
    {"id": "board", "type": "device", "kinds": ["output"], "modules": ["relays"]},
    {"id": "target", "type": "device"},
    {"id": "reading", "type": "measurement", "kinds": ["temperature"], "device_kinds": ["input"]},
    {"id": "command", "type": "text", "command_of": "target"},
    {"id": "label", "type": "text"},
]
PICKS = forms.Picks(
    devices=[
        forms.Pick("d-relays", "Tent relays · Output", kind="output", module="relays"),
        forms.Pick("d-pump", "Pump · Output", kind="output", module="pump"),
        forms.Pick("d-probe", "Probe · Input", kind="input", module="probe"),
        forms.Pick("d-self", "Itself · Function", kind="function", module="timer"),
    ],
    channels=[
        forms.Pick("c-fan", "Tent relays: Fan", type="on_off"),
        forms.Pick("c-dimmer", "Dimmer", type="pwm"),
    ],
    measurements=[
        forms.Pick("m-air", "Probe: Temperature", kind="temperature", device_kind="input"),
        forms.Pick("m-damp", "Probe: Humidity", kind="humidity", device_kind="input"),
        forms.Pick("m-set", "Regulator: Setpoint", kind="temperature", device_kind="function"),
    ],
    commands={"d-pump": [("prime", "Prime"), ("flush", "Flush it")], "d-probe": [("measure", "Measure now")]},
    shared={"c-fan": "Morning uses this output too."},
)


def chosen(values=None, **more):
    found = forms.fields(CHOOSING, values or {}, picks=PICKS, device_id="d-self", **more)
    return {one.id: one for one in found}


def test_what_is_chosen_of_another_device_is_offered_as_its_module_asks():
    by_id = chosen()

    def offered(name):
        return [one.value for one in by_id[name].choices]

    assert all(by_id[name].editable for name in ("fan", "any", "board", "target", "reading"))
    # A channel of the types it can switch, a device of the kinds and modules it's for, and never itself
    assert offered("fan") == ["c-fan"] and offered("any") == ["c-fan", "c-dimmer"]
    assert offered("board") == ["d-relays"] and offered("target") == ["d-relays", "d-pump", "d-probe"]
    # A measurement of what it measures, from the kind of device it's to come from
    assert offered("reading") == ["m-air"]
    assert by_id["any"].choices[0].label == "Tent relays: Fan" and not by_id["any"].choices[0].selected

    saved = {"fan": {"channel": "c-fan"}, "reading": {"measurement": "m-air"}, "board": {"device": "d-relays"}}
    by_id = chosen(saved)
    assert [one.value for one in by_id["fan"].choices if one.selected] == ["c-fan"]
    assert [one.value for one in by_id["reading"].choices if one.selected] == ["m-air"]
    assert [one.value for one in by_id["board"].choices if one.selected] == ["d-relays"]
    # Under a channel another Function uses too, it says so. Under another, nothing.
    assert by_id["fan"].note == "Morning uses this output too." and by_id["any"].note == ""
    assert chosen({"any": {"channel": "c-dimmer"}})["any"].note == ""
    # A channel is one the form is drawn again for: what's said under it is about the one chosen
    assert by_id["fan"].controls and by_id["target"].controls and not by_id["board"].controls
    assert not by_id["reading"].controls

    # One that's saved and isn't offered any more stays chosen, by its name, so saving doesn't drop it
    kept = chosen({"fan": {"channel": "c-dimmer"}, "board": {"device": "d-pump"}})
    assert [(one.value, one.label, one.selected) for one in kept["fan"].choices] == [
        ("c-dimmer", "Dimmer", True),
        ("c-fan", "Tent relays: Fan", False),
    ]
    assert [(one.value, one.selected) for one in kept["board"].choices] == [("d-pump", True), ("d-relays", False)]

    # Without the others to choose from, it's shown and can't be changed
    alone = {one.id: one for one in forms.fields(CHOOSING, saved)}
    assert not alone["fan"].editable and not alone["board"].editable and alone["label"].editable
    assert alone["command"].choices == [] and alone["command"].editable


def test_a_command_is_chosen_from_those_of_the_device_thats_chosen():
    by_id = chosen()
    # Nothing to offer before the device is chosen
    assert by_id["command"].choices == [] and by_id["command"].note == "Choose the device first."
    by_id = chosen({"target": {"device": "d-pump"}, "command": "flush"})
    assert [(one.value, one.label, one.selected) for one in by_id["command"].choices] == [
        ("prime", "Prime", False),
        ("flush", "Flush it", True),
    ]
    assert by_id["command"].note == ""
    assert chosen({"target": {"device": "d-relays"}})["command"].note == "This device has no commands."
    # One the device hasn't stays in the field, for the save to say what's wrong with it
    left = chosen({"target": {"device": "d-probe"}, "command": "flush"})["command"]
    assert [(one.value, one.label, one.selected) for one in left.choices] == [
        ("flush", "flush · not a command of this device", True),
        ("measure", "Measure now", False),
    ]
    assert chosen()["label"].choices == []


def test_what_is_chosen_is_read_as_a_reference_to_it():
    typed = FormData(
        [(f"shown.{option['id']}", "1") for option in CHOOSING]
        + [
            ("option.fan", "c-fan"),
            ("option.target", "d-pump"),
            ("option.reading", "m-air"),
            ("option.command", "prime"),
        ]
    )
    assert forms.read(CHOOSING, typed, {"board": {"device": "d-relays"}, "any": {"channel": "c-dimmer"}}) == {
        "fan": {"channel": "c-fan"},
        # On the form and nothing chosen: none
        "any": None,
        "board": None,
        "target": {"device": "d-pump"},
        "reading": {"measurement": "m-air"},
        "command": "prime",
        "label": None,
    }
    # Not on the form, it keeps what it has
    only = FormData([("shown.label", "1"), ("option.label", "North"), ("option.fan", "c-dimmer")])
    assert forms.read(CHOOSING, only, {"fan": {"channel": "c-fan"}}) == {"fan": {"channel": "c-fan"}, "label": "North"}


@pytest.mark.parametrize(
    ("typed_in", "typed", "seconds", "shown"),
    [
        ("min", "60", 3600, 60),
        ("min", "1.5", 90, 1.5),
        ("h", "2", 7200, 2),
        ("min", "0", 0, 0),
        ("min", "", None, None),
    ],
)
def test_a_time_can_be_typed_in_minutes_or_hours_and_is_kept_in_seconds(typed_in, typed, seconds, shown):
    options = [{"id": "wait", "type": "duration", "label": "Wait", "typed_in": typed_in}]
    values = forms.read(options, FormData([("shown.wait", "1"), ("option.wait", typed)]), {})
    assert values == {"wait": seconds}
    assert forms.fields(options, values)[0].value == shown


@pytest.mark.parametrize("typed_in", ["min", "h"])
def test_a_time_that_doesnt_come_out_even_stays_when_the_page_is_saved_again(typed_in):
    options = [{"id": "wait", "type": "duration", "label": "Wait", "typed_in": typed_in}]
    for seconds in (1, 7, 50, 100, 3601, 86399, 0.25):
        shown = forms.fields(options, {"wait": seconds})[0].value
        again = forms.read(options, FormData([("shown.wait", "1"), ("option.wait", str(shown))]), {"wait": seconds})
        assert again == {"wait": seconds}


def test_whats_wrong_with_a_time_is_said_in_what_its_typed_in():
    options = [{"id": "wait", "type": "duration", "label": "Wait", "typed_in": "min", "min": 60}]
    values = forms.read(options, FormData([("shown.wait", "1"), ("option.wait", "0.5")]), {})
    with pytest.raises(option_tools.InvalidOptions) as refused:
        option_tools.validate(option_tools.build_model("options", options), values)
    found = forms.fields(options, values, refused.value.errors)[0]
    assert (found.value, found.error) == (0.5, "Input should be greater than or equal to 1")
    # What isn't a number is shown as it was typed
    values = forms.read(options, FormData([("shown.wait", "1"), ("option.wait", "an hour")]), {})
    assert forms.fields(options, values)[0].value == "an hour"
