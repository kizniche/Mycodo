"""A module's options as a form: what to show for each option, and what a posted form says.

A module declares its options once (see mycodo.module.declaration). The pages draw a field
for each from that declaration, so a module needs no page of its own. Options of a type the
pages can't edit yet are shown as they are and keep their saved value.
"""

import copy
import json
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from markupsafe import Markup
from starlette.datastructures import FormData

from mycodo.hardware.i2c import SYS, buses, identity, what
from mycodo.hardware.uart import ports
from mycodo.registry import options as option_tools
from mycodo.units import UnitError
from mycodo.units.shown import InUnit, in_unit

# The option types a page has a field for. The rest (several measurements) come with the Functions that have them.
EDITABLE = {
    "text", "multiline_text", "secret", "integer", "number", "duration", "boolean", "select", "multi_select",
    "time_of_day", "date", "gpio_pin", "i2c", "spi", "uart", "bluetooth", "code", "group_list", "kind", "unit",
    "channel", "device", "measurement", "measurement_value", "method", "color",
}  # fmt: skip
# The types that choose something of another device, which a page needs the others for (Picks)
CHOSEN = {"channel", "device", "measurement", "method"}
# A list's item: its ID, and that it's to be removed
ITEM_ID, REMOVE = option_tools.ITEM_ID, "remove"
# What the button of a list sends to have one more empty box, before the list's ID
ADD = "add."
PREFIX = "option."
# A field that's on the form says so, so a checkbox that isn't ticked can be told from one that isn't there
SHOWN = "shown."
# What a field was filled in with, for one whose option can change while its page is open, and the unit it's in
WAS, IN_UNIT = "was.", "unit."
# What's never sent to a page a second time, or has parts that are looked at one by one
_NOT_KEPT = ("secret", "code", "group_list")
CHOOSE_FIRST = "Choose the measurement first."
_LABELS = {"i2c": "I2C bus and address", "spi": "SPI bus", "uart": "Serial port", "bluetooth": "Bluetooth address"}
_HEX = re.compile(r"(?:0x)?([0-9a-f]{1,2})")
# The limit in what pydantic says about a number: "Input should be greater than or equal to 60"
_LIMIT = re.compile(r"equal to (\d+(?:\.\d+)?)")
# What the bus picker sends for "the bus this was set up on", when that bus isn't on the system
KEPT = "kept"


@dataclass
class Choice:
    value: str
    label: str
    selected: bool = False
    group: str = ""


@dataclass(frozen=True)
class Pick:
    """Something that an option can choose: another device, one of its channels or measurements, or a method."""

    id: str
    label: str
    # A channel's type. A device's kind, what a measurement measures, or schedule or program.
    type: str = ""
    kind: str = ""
    # A device's module, and for a measurement the kind of the device it's of
    module: str = ""
    device_kind: str = ""
    # What to say under the option that has chosen it
    note: str = ""
    # What it's listed under, for those that aren't there yet
    group: str = ""
    # The IDs of the options it's for. None: every one it fits
    only_for: frozenset[str] | None = None


@dataclass(frozen=True)
class Picks:
    """What the options of a device can choose from, as the page that shows them found it."""

    devices: Sequence[Pick] = ()
    channels: Sequence[Pick] = ()
    measurements: Sequence[Pick] = ()
    # By device ID: its commands, each as its ID and what it's called
    commands: Mapping[str, Sequence[tuple[str, str]]] = field(default_factory=dict)
    # By channel ID: what to say under a channel that another Function uses too
    shared: Mapping[str, str] = field(default_factory=dict)
    # And under one that's kept off by what's filled in
    without: Mapping[str, str] = field(default_factory=dict)
    methods: Sequence[Pick] = ()
    # By method ID: the values a program has beside its own
    values: Mapping[str, Sequence[Pick]] = field(default_factory=dict)
    # By the ID of a Run a Program Function: the IDs of the programs it has, its own first
    runs: Mapping[str, Sequence[str]] = field(default_factory=dict)
    # Whether one can be added from the form that chooses it
    adds_runs: bool = False
    # Draws a method, by its ID, for under the option that has chosen it
    draw: Callable[[str], Markup] | None = None
    # By measurement ID: the unit its values are stored in, and the one it's shown in
    measured: Mapping[str, tuple[str, str]] = field(default_factory=dict)


@dataclass
class Item:
    """One item of a list: its own fields. A new one has no ID yet: filled in, it's added."""

    id: str | None
    fields: list["Field"]


@dataclass
class Field:
    id: str
    type: str
    label: str
    help: str
    value: Any
    error: str | None
    required: bool
    advanced: bool
    section: str
    # False for a type the pages can't edit yet, and for code when the user's role may not set it
    editable: bool
    declared: Mapping[str, Any]
    choices: list[Choice] = field(default_factory=list)
    # A password or key that has a saved value, which is never sent to a page
    saved: bool = False
    # Another option is shown or hidden by this one: the form is drawn again when it changes
    controls: bool = False
    # For an I2C option: the system's buses, each with what it is
    buses: list[Choice] = field(default_factory=list)
    # For a serial port: the names of those this computer has
    ports: list[str] = field(default_factory=list)
    # A password or key was typed and the page is shown again without it: it has to be typed again
    retype: bool = False
    # For a pin: something to say under the list (the board, or that who has each pin isn't known)
    note: str = ""
    # For a list: its items, with the empty boxes at the end to add others, and what one of them is called
    items: list[Item] = field(default_factory=list)
    item_label: str = ""
    # Whether there's room for another
    can_add: bool = False
    #: An empty item to fill in where "Add" does nothing
    spare: Item | None = None
    # For a method: the one that's chosen, drawn
    drawing: Markup = Markup("")
    # For a Run a Program Function to go by, where one can be added: the programs that it can have
    runs: list[Choice] | None = None
    # For a value of a measurement: as it's shown, and in which unit. None: no measurement is chosen
    in_unit: InUnit | None = None
    # What the saved value is on this form, sent back with it. None: nothing to send
    was: str | None = None

    @property
    def text(self) -> str:
        """A number as it's shown."""
        return self.in_unit.shown(self.value) if self.in_unit is not None else str(self.value or "")

    @property
    def name(self) -> str:
        return PREFIX + self.id


def fields(
    options: Sequence[Mapping[str, Any]],
    values: Mapping[str, Any],
    errors: Mapping[str, str] | None = None,
    saved_secrets: Sequence[str] = (),
    may_edit_code: bool = False,
    sys: Path = SYS,
    typed_again: bool = False,
    pins: Mapping[str, Any] | None = None,
    device_id: str | None = None,
    units: Any = None,
    path: str = "",
    picks: Picks | None = None,
    around: Mapping[str, Any] | None = None,
    saved: Mapping[str, Any] | None = None,
    form: FormData | None = None,
    ready: Collection[str] = (),
) -> list[Field]:
    """A field for each option that's shown for these values.

    :param around: for a command's fields: the device's own options, one of which such a value belongs to
    :param saved: the values that are saved, when ``values`` aren't those but what was typed
    :param form: what was sent when the form is only drawn again: a list keeps its empty boxes, and has one more when
        that was asked for
    :param ready: lists that have an empty box to fill in while they have no item, besides those that need one

    :param typed_again: the whole page is shown again after a save that was refused. What was typed
        into a password or key field isn't sent back, so such a field says to type it again.
    :param pins: the system's board and pins as the daemon gives them, for options of type gpio_pin.
        Without them a pin is typed.
    :param device_id: the device the form is for: a pin it has itself isn't one that's taken
    :param units: Mycodo's units, for options of type kind and unit
    :param path: for the options of a list's item: where they are (``values.0.``)
    :param picks: the other devices with their channels and measurements, for the options that choose one.
        Without them such an option is shown and can't be changed.
    """
    errors, around, saved = errors or {}, around or {}, values if saved is None else saved
    measured = picks.measured if picks is not None else {}
    if picks is not None:
        values = copy.deepcopy(dict(values))
        option_tools.fill_programs(options, values, lambda run: picks.runs.get(run, ()))
    shown = option_tools.shown_options(options, values)
    if picks is not None:
        types = {pick.id: pick.type for pick in picks.channels}
        shown -= {option["id"] for option in options if _for_another_type(option, values, types)}
        shown -= {option["id"] for option in options if _without_other_values(option, options, values, around, picks)}
        # Which of a run's programs is only asked where there are several
        for option in options:
            if option.get("by") and option["id"] in shown and len(_of_its_run(option, values, picks)) < 2:
                shown.discard(option["id"])
                # What's wrong with it is said where something can be done about it: its value, or the run
                which = (other["id"] for other in options if other.get("value_of") == option["id"])
                if wrong := errors.get(path + option["id"]):
                    at = next((id for id in which if id in shown), option["by"])
                    if at == option["by"] and values.get(at) and not _of_its_run(option, values, picks):
                        wrong = "This has no program yet: choose one on its page"
                    errors = {path + at: wrong, **errors}
    controlling = {option["show_if"]["option"] for option in options if option.get("show_if")}
    # The units offered depend on the kind chosen: the form is drawn again when it changes
    controlling |= {option["id"] for option in options if option["type"] == "kind"}
    # So do the commands, on the device. And what's said under a channel is about the one that's chosen.
    controlling |= {option["command_of"] for option in options if option.get("command_of")}
    controlling |= {option["id"] for option in options if option["type"] in ("channel", "method")}
    controlling |= {option["by"] for option in options if option.get("by")}
    # And the unit of a value, on the measurement
    controlling |= {option["of"] for option in options if option["type"] == "measurement_value"}
    found = []
    for option in options:
        if option["id"] not in shown:
            continue
        kind, value = option["type"], values.get(option["id"])
        one = Field(
            id=path + option["id"],
            type=kind,
            label=str(option.get("label") or _LABELS.get(kind) or option["id"].replace("_", " ").capitalize()),
            help=str(option.get("help", "")),
            value=value,
            error=None if kind == "group_list" else _error_for(path + option["id"], errors),
            required=bool(option.get("required")),
            advanced=bool(option.get("advanced")),
            section=str(option.get("section", "")),
            editable=kind in EDITABLE
            and (kind != "code" or may_edit_code)
            and (kind not in CHOSEN or picks is not None),
            declared=option,
            saved=not path and option["id"] in saved_secrets,
            controls=option["id"] in controlling,
            retype=typed_again and kind == "secret" and bool(value),
        )
        if one.editable and option.get("live") and not path and kind not in _NOT_KEPT:
            one.was = json.dumps(saved.get(option["id"]))
        if kind == "measurement_value":
            one.in_unit = _unit_of(option, values, around, units, measured) if units is not None else None
            one.editable = one.in_unit is not None
            one.note = "" if one.editable else CHOOSE_FIRST
            one.was = one.in_unit.shown(saved.get(option["id"])) if one.in_unit is not None else None
        if kind == "duration" and option.get("typed_in"):
            one.value, one.error = _in_its_unit(option, value), _said_in_its_unit(option, one.error)
        if kind in ("select", "multi_select"):
            chosen = value if isinstance(value, list) else [value]
            one.choices = [
                Choice(str(choice_value), label, choice_value in chosen) for choice_value, label in _choices(option)
            ]
        elif kind in CHOSEN and picks is not None:
            chosen_id = str(value.get(kind, "")) if isinstance(value, Mapping) else ""
            one.choices = [
                Choice(pick.id, pick.label, pick.id == chosen_id, pick.group)
                for pick in _offered(option, picks, device_id)
            ]
            if chosen_id and not any(choice.selected for choice in one.choices):
                # Saved before the module asked for another type or kind: kept until another is chosen
                every = (*picks.devices, *picks.channels, *picks.measurements, *picks.methods)
                label = next((pick.label for pick in every if pick.id == chosen_id), chosen_id)
                one.choices.insert(0, Choice(chosen_id, label, True))
            if picks.adds_runs and any(other.get("by") == option["id"] for other in options):
                one.runs = [Choice(pick.id, pick.label, False) for pick in picks.methods if pick.kind == "program"]
            if option.get("by"):
                there = _of_its_run(option, values, picks)
                one.choices = [choice for choice in one.choices if choice.value in there]
            if kind == "channel":
                part = option_tools.part_of(options, values, option["id"])
                said = {option_tools.ASKS: picks.shared, option_tools.KEEPS_OFF: picks.without}.get(part, {})
                one.note = said.get(chosen_id, "")
            elif kind == "method":
                chosen_method = next((pick for pick in picks.methods if pick.id == chosen_id), None)
                if chosen_method is not None:
                    one.note = chosen_method.note
                    one.drawing = picks.draw(chosen_id) if picks.draw is not None else Markup("")
        elif kind == "text" and option.get("value_of") and picks is not None:
            listed_values = _values_offered(option, options, _method_of(option, values, around), picks, units)
            one.choices = [Choice(pick.id, pick.label, pick.id == value) for pick in listed_values]
            if value and not any(choice.selected for choice in one.choices):
                one.choices.insert(0, Choice(str(value), f"{value} · not a value of this program", True))
        elif kind == "text" and option.get("command_of") and picks is not None:
            of = values.get(option["command_of"])
            device = str(of.get("device", "")) if isinstance(of, Mapping) else ""
            commands = picks.commands.get(device, ())
            one.choices = [Choice(command, label, command == value) for command, label in commands]
            if value and not any(choice.selected for choice in one.choices):
                one.choices.insert(0, Choice(str(value), f"{value} · not a command of this device", True))
            if not device:
                one.note = "Choose the device first."
            elif not commands:
                one.note = "This device has no commands."
        elif kind == "kind" and units is not None:
            listed = sorted(units.kinds.values(), key=lambda one: one.name.lower())
            one.choices = [Choice(found.key, found.name, found.key == value) for found in listed]
        elif kind == "unit" and units is not None:
            measures = next((values.get(other["id"]) for other in options if other["type"] == "kind"), None)
            try:
                offered = units.reported_in(str(measures)) if measures else ()
            except UnitError:
                offered = ()
            one.choices = [Choice(key, _unit_label(units, key), key == value) for key in offered]
            if not measures:
                one.note = "Choose what it measures first."
        elif kind == "group_list":
            items = [item for item in value or [] if isinstance(item, Mapping)]
            before = {item.get(ITEM_ID): item for item in saved.get(option["id"]) or [] if isinstance(item, Mapping)}
            # One that has only come up now, since another was chosen, begins at its default. One that was emptied
            # stays empty, and so does all of the item at the end that nothing was typed in yet.
            start = {inner["id"]: inner["default"] for inner in option.get("options", []) if "default" in inner}
            # One that's there to choose something begins as it will be: only the choice makes it an item
            begins = start if _chooses(option) else {}
            one.item_label = str(option.get("item_label") or "")
            empty = _empty_boxes(option, path, form, len(items), option["id"] in ready)
            one.can_add = len(items) + empty < option.get("max_items", len(items) + empty + 1)
            # One more after those, for a browser without scripts: it can't ask for another
            for index, item in enumerate([*items, *([{}] * (empty + one.can_add))]):
                inner = fields(
                    option.get("options", []),
                    start | dict(item) if item else begins,
                    errors,
                    may_edit_code=may_edit_code,
                    sys=sys,
                    units=units,
                    path=f"{path}{option['id']}.{index}.",
                    picks=picks,
                    device_id=device_id,
                    around=values,
                    saved=before.get(item.get(ITEM_ID), item or begins),
                )
                if index < len(items) + empty:
                    one.items.append(Item(item.get(ITEM_ID), inner))
                else:
                    one.spare = Item(None, inner)
            # What's wrong with the list as a whole: what's wrong with an item is at its fields
            one.error = errors.get(path + option["id"])
        elif kind == "i2c":
            current = value if isinstance(value, Mapping) else {}
            one.buses = _buses(current.get("bus"), current.get("path"), sys)
            one.choices = [
                Choice(address, address, address == current.get("address")) for address in option.get("addresses", [])
            ]
        elif kind == "uart":
            one.ports = ports()
        elif kind == "gpio_pin" and pins:
            try:
                one.choices = _pins(option, value, pins, device_id)
                board = pins.get("board") or {}
                board.get("id")
            except (AttributeError, KeyError, TypeError, ValueError):
                # Not the list it should be: the pin is typed, as when the daemon isn't running
                one.choices, board = [], {}
            if board.get("id") == "generic":
                one.note = "Mycodo has no description of this board: these are the lines as the system names them."
            elif not board.get("tested", True):
                one.note = (
                    f"{board.get('name', 'This board')}: written from its documentation, and not tried on one yet."
                )
        found.append(one)
    return found


def _for_another_type(option: Mapping[str, Any], values: Mapping[str, Any], types: Mapping[str, str]) -> bool:
    """Whether an option is for channels of another type than the one that's chosen."""
    show_if = option.get("show_if") or {}
    chosen = values.get(show_if.get("option", ""))
    if "types" not in show_if or not isinstance(chosen, Mapping):
        return False
    return types.get(str(chosen.get("channel"))) not in show_if["types"]


def _of_its_run(option: Mapping[str, Any], values: Mapping[str, Any], picks: Picks) -> Sequence[str]:
    """The programs of the run that a program is gone by with."""
    run = values.get(option["by"])
    return picks.runs.get(str(run.get("device")), ()) if isinstance(run, Mapping) else ()


def _method_of(option: Mapping[str, Any], values: Mapping[str, Any], around: Mapping[str, Any]) -> str:
    """The method whose value an option names: chosen beside it, or beside the list it's in."""
    named = str(option["value_of"])
    chosen = values.get(named) if named in values else around.get(named)
    return str(chosen.get("method") or "") if isinstance(chosen, Mapping) else ""


def _without_other_values(
    option: Mapping[str, Any],
    options: Sequence[Mapping[str, Any]],
    values: Mapping[str, Any],
    around: Mapping[str, Any],
    picks: Picks,
) -> bool:
    """Whether an option is about a program's other values while the method that's chosen has none: there's nothing to
    choose then. One that has something chosen is there all the same."""
    if values.get(option["id"]):
        return False
    if option.get("value_of"):
        return not picks.values.get(_method_of(option, values, around))
    of = next((one for one in options if one.get("others_by") == option["id"]), None)
    chosen = values.get(of["id"]) if of is not None else None
    return of is not None and not (isinstance(chosen, Mapping) and picks.values.get(str(chosen.get("method"))))


def _values_offered(
    option: Mapping[str, Any], options: Sequence[Mapping[str, Any]], method: str, picks: Picks, units: Any
) -> list[Pick]:
    """The other values of a program that an option can name: those that can be in its unit, or that can be measured
    where it goes with a measurement."""
    beside = next((one for one in options if one["id"] == option["value_of"]), {})
    found = []
    for pick in picks.values.get(method, ()):
        if beside.get("values_of") and "values_in" not in option and pick.type == "on_off":
            continue
        if option.get("values_in") and pick.kind and units is not None:
            try:
                if not units.convertible(units.values_in(pick.kind), option["values_in"]):
                    continue
            except UnitError:
                continue
        found.append(pick)
    return found


def _offered(option: Mapping[str, Any], picks: Picks, device_id: str | None) -> list[Pick]:
    """What an option that chooses a channel, a device, a measurement or a method offers: those the module
    asks for."""
    kind = option["type"]
    if kind == "channel":
        types = option.get("types")
        return [pick for pick in picks.channels if (not types or pick.type in types) and _for(option, pick)]
    kinds = option.get("kinds")
    if kind == "method":
        return [pick for pick in picks.methods if not kinds or pick.kind in kinds]
    if kind == "device":
        modules = option.get("modules")
        return [
            pick
            for pick in picks.devices
            # Not the device itself: it's for another one
            if pick.id != device_id and (not kinds or pick.kind in kinds) and (not modules or pick.module in modules)
        ]
    device_kinds = option.get("device_kinds")
    return [
        pick
        for pick in picks.measurements
        if (not kinds or pick.kind in kinds)
        and (not device_kinds or pick.device_kind in device_kinds)
        and _for(option, pick)
    ]


def _for(option: Mapping[str, Any], pick: Pick) -> bool:
    return pick.only_for is None or option["id"] in pick.only_for


def _pins(option: Mapping[str, Any], value: Any, pins: Mapping[str, Any], device_id: str | None) -> list[Choice]:
    """The board's pins to choose from, each with its number on the header and who has it."""
    wants_pwm = option.get("can") == "pwm"
    chosen = str(value).upper() if value else ""
    choices, found = [], False
    for pin in pins["pins"]:
        if pin.get("reserved"):
            continue
        parts = [str(pin["name"])]
        if pin.get("header"):
            parts.append(f"pin {pin['header']}")
        if pin.get("also"):
            parts.append(str(pin["also"]))
        if wants_pwm:
            ready = pin.get("pwm")
            parts.append(f"{ready} PWM" if ready else "PWM not set up")
        elif pin.get("pwm"):
            # Set up for PWM, it's used with PWM only
            parts.append(f"set up for {pin['pwm']} PWM")
        if pin.get("holder") and (pin.get("device_id") is None or pin.get("device_id") != device_id):
            parts.append(f"used by {pin['holder']}")
        selected = str(pin["name"]).upper() == chosen
        found = found or selected
        choices.append(Choice(str(pin["name"]), " · ".join(parts), selected))
    if chosen and not found:
        # Saved for another board, or typed before there was a list: kept until another is chosen
        choices.insert(0, Choice(str(value), f"{value} · not a pin of this board", True))
    return choices


def read(
    options: Sequence[Mapping[str, Any]],
    form: FormData,
    current: Mapping[str, Any],
    may_edit_code: bool = False,
    path: str = "",
    units: Any = None,
    measured: Mapping[str, tuple[str, str]] | None = None,
    around: Mapping[str, Any] | None = None,
    wrong: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The options a posted form says, on top of the saved ones.

    An option that can change while its page is open (a setpoint that's set by a command) keeps what's
    saved now when its field is as it was shown. So the page of someone who changes a gain doesn't put
    an older setpoint back.

    :param units: Mycodo's units, for values of a measurement
    :param measured: for those too: by measurement ID, the unit it's stored in and the one it's shown in
    :param around: as for fields()
    :param wrong: gets what's wrong with a value, by option ID: one that was typed in another unit than the
        measurement is shown in now. Without it, as when the form is only drawn again, the number stays.

    An option that wasn't on the form (hidden by another option, or of a type the pages can't
    edit) keeps its value. What was typed is passed on as it is where it isn't a value of the
    option's type, so the check of the options says what's wrong with it, at its field.
    """
    values = dict(current)
    # Values of a measurement last: which one it is can be on the form after them
    for option in sorted(options, key=lambda one: bool(one["type"] == "measurement_value")):
        kind, name = option["type"], PREFIX + path + option["id"]
        if SHOWN + path + option["id"] not in form or kind not in EDITABLE or (kind == "code" and not may_edit_code):
            continue
        if kind == "group_list":
            more = {"units": units, "measured": measured, "around": values, "wrong": wrong}
            values[option["id"]] = _items(option, form, current.get(option["id"]), may_edit_code, path, more)
            continue
        typed = form.get(name)
        text = typed.strip() if isinstance(typed, str) else ""
        value: Any
        if kind == "measurement_value":
            now = _unit_of(option, values, around or {}, units, measured) if units is not None else None
            if now is not None:
                before = _unit_of(option, current, around or {}, units, measured, stored=True)
                same = before is None or before.unit == _stored(option, values, around or {}, measured)
                untouched = same and text == _field(form, WAS + path + option["id"])
                typed_in = _field(form, IN_UNIT + path + option["id"])
                chosen = _chosen_measurement(option, values, around or {})
                if untouched and (typed_in == now.unit or chosen == _chosen_measurement(option, current, around or {})):
                    continue
                values[option["id"]] = now.typed(text)
                if typed_in != now.unit and wrong is not None and text:
                    wrong[path + option["id"]] = f"This is in {now.said} now, and was typed in another unit: look at it"
            continue
        if kind in ("text", "gpio_pin", "time_of_day", "date", "kind", "unit"):
            value = text or None
        elif kind in ("multiline_text", "code"):
            value = typed if isinstance(typed, str) and typed.strip() else None
        elif kind == "secret":
            # Nothing typed keeps the saved one, which the page never had
            value = typed if isinstance(typed, str) and typed else None
        elif kind in CHOSEN:
            value = {kind: text} if text else None
        elif kind == "color":
            # A browser gives it in small letters: one that has no field for colors gives what was typed
            value = text.lower() or None
        elif kind == "integer":
            value = _number(text, int)
        elif kind in ("number", "duration"):
            value = _number(text, float)
            if "typed_in" in option and isinstance(value, float):
                value = round(value * option_tools.TYPED_IN[option["typed_in"]], 2)
        elif kind == "boolean":
            value = name in form
        elif kind == "select":
            value = _chosen(option, text) if text else None
        elif kind == "multi_select":
            value = [_chosen(option, one) for one in form.getlist(name) if isinstance(one, str)]
        elif kind == "i2c":
            bus, address = _part(form, name, "bus"), _part(form, name, "address").lower()
            match = _HEX.fullmatch(address)
            if match:
                address = f"0x{int(match.group(1), 16):02x}"
            value = {"bus": _number(bus, int), "address": address} if bus or address else None
            saved = current.get(option["id"])
            if bus == KEPT and isinstance(saved, Mapping):
                # The bus the device was set up on, which isn't on the system now: sent back as it was
                # saved, so it stays the one that's meant
                value = {"bus": saved.get("bus"), "address": address, "path": saved.get("path")}
        elif kind == "spi":
            bus, device = _part(form, name, "bus"), _part(form, name, "device")
            value = {"bus": _number(bus, int), "device": _number(device, int)} if bus or device else None
        elif kind == "uart":
            device, baud = _part(form, name, "device"), _part(form, name, "baud")
            value = {"device": device, "baud": _number(baud, int)} if device else None
            if value is not None and value["baud"] is None:
                del value["baud"]
        else:
            address, adapter = _part(form, name, "address").upper(), _part(form, name, "adapter")
            value = ({"address": address} | ({"adapter": adapter} if adapter else {})) if address else None
        if WAS + path + option["id"] in form and _same(kind, value, _field(form, WAS + path + option["id"])):
            continue
        values[option["id"]] = value
    return values


def _field(form: FormData, name: str) -> str:
    typed = form.get(name)
    return typed.strip() if isinstance(typed, str) else ""


def _same(kind: str, value: Any, was: str) -> bool:
    """Whether what a form says is what the field was filled in with."""
    try:
        before = json.loads(was)
    except ValueError:
        return False
    if kind == "time_of_day":
        # A field without seconds sends none
        value, before = (f"{one}:00" if isinstance(one, str) and len(one) == 5 else one for one in (value, before))
    return bool(value == before) or (value in (None, "", []) and before in (None, "", []))


def _chosen_measurement(option: Mapping[str, Any], values: Mapping[str, Any], around: Mapping[str, Any]) -> str:
    """The measurement that an option's value is of."""
    chosen = values.get(option["of"]) if option["of"] in values else around.get(option["of"])
    return str(chosen.get("measurement") or "") if isinstance(chosen, Mapping) else ""


def _stored(
    option: Mapping[str, Any], values: Mapping[str, Any], around: Mapping[str, Any], measured: Any
) -> str | None:
    units = (measured or {}).get(_chosen_measurement(option, values, around))
    return units[0] if units is not None else None


def _unit_of(
    option: Mapping[str, Any],
    values: Mapping[str, Any],
    around: Mapping[str, Any],
    units: Any,
    measured: Mapping[str, tuple[str, str]] | None,
    stored: bool = False,
) -> InUnit | None:
    """How a value of a measurement is shown: in the unit that one is shown in. None without one.

    :param stored: as it's stored instead
    """
    known = (measured or {}).get(_chosen_measurement(option, values, around))
    return in_unit(option, units, known[0], known[0] if stored else known[1]) if known is not None else None


def _empty_boxes(option: Mapping[str, Any], path: str, form: FormData | None, items: int, ready: bool) -> int:
    """How many empty boxes a list has after its items. With one there already, "Add" leads to that one."""
    if form is None or SHOWN + path + option["id"] not in form:
        return int(not items and (ready or bool(option.get("min_items"))))
    name = PREFIX + path + option["id"]
    left = [one for one in _places(name, form) if f"{name}.{one}.{REMOVE}" not in form]
    empty = max(len(left) - items, int(ADD + path + option["id"] in form))
    return min(empty, max(0, option.get("max_items", items + empty) - items))


def _places(name: str, form: FormData) -> list[int]:
    """The boxes of a list that are on a form, by their numbers."""
    ends = "." + ITEM_ID
    found = (key[len(name) + 1 : -len(ends)] for key in form if key.startswith(name + ".") and key.endswith(ends))
    return sorted({int(one) for one in found if one.isdecimal()})


def _items(
    option: Mapping[str, Any], form: FormData, saved: Any, may_edit_code: bool, path: str, more: Mapping[str, Any]
) -> list[Any]:
    """A list's items as the form says: each kept item by its ID, in the form's order, less those to
    be removed, and each empty one in which something was filled in."""
    name = PREFIX + path + option["id"]
    before = {item.get(ITEM_ID): item for item in saved or [] if isinstance(item, Mapping)}
    defaults = option_tools.to_stored(
        option_tools.validate(option_tools.build_model("item", option.get("options", []), item=True), {})
    )
    # What an empty item can have without anything having been typed or chosen, besides a box that
    # isn't ticked: the default of what came up with something that's emptied again. The rest begins empty, unless
    # the item is there to choose something: then nothing is an item without that.
    came_up = {one["id"] for one in option.get("options", []) if one.get("show_if") or _chooses(option)}
    found = []
    for place in _places(name, form):
        here = f"{name}.{place}."
        if here + REMOVE in form:
            continue
        typed_id = form.get(here + ITEM_ID)
        item_id = typed_id if isinstance(typed_id, str) and typed_id in before else None
        item = read(
            option.get("options", []),
            form,
            dict(before.get(item_id) or {}),
            may_edit_code,
            f"{path}{option['id']}.{place}.",
            **more,
        )
        if item_id is None and all(
            value in (None, "", []) or value is False or (key in came_up and value == defaults.get(key))
            for key, value in item.items()
        ):
            # An empty one, left empty
            continue
        item[ITEM_ID] = item_id
        found.append(item)
    return found


def _chooses(option: Mapping[str, Any]) -> bool:
    """Whether a list's items each choose something of another device."""
    return any(one["type"] in CHOSEN for one in option.get("options", []))


def _unit_label(units: Any, key: str) -> str:
    try:
        unit = units.unit(key)
    except UnitError:
        return key
    return f"{unit.name} ({unit.symbol})" if unit.symbol else str(unit.name)


def _error_for(option_id: str, errors: Mapping[str, str]) -> str | None:
    """What's wrong with an option, or with a part of it (``i2c.address``)."""
    found = [message for path, message in errors.items() if path == option_id or path.startswith(option_id + ".")]
    return "; ".join(found) or None


def _choices(option: Mapping[str, Any]) -> list[tuple[Any, str]]:
    found = []
    for choice in option.get("choices", []):
        if isinstance(choice, Mapping):
            found.append((choice["value"], str(choice.get("label", choice["value"]))))
        else:
            found.append((choice, str(choice)))
    return found


def _chosen(option: Mapping[str, Any], typed: str) -> Any:
    """The choice a form's text stands for: a choice can be a number, and a form only has text."""
    for value, _ in _choices(option):
        if str(value) == typed:
            return value
    return typed


def _number(text: str, kind: type) -> Any:
    if not text:
        return None
    try:
        return kind(text)
    except ValueError:
        return text


def _in_its_unit(option: Mapping[str, Any], seconds: Any) -> Any:
    """A duration in what it's typed in. What isn't a number is shown as it was typed."""
    if isinstance(seconds, bool) or not isinstance(seconds, int | float):
        return seconds
    return round(seconds / option_tools.TYPED_IN[option["typed_in"]], 6)


def _said_in_its_unit(option: Mapping[str, Any], error: str | None) -> str | None:
    """What's wrong with a duration, with its limit in what it's typed in."""
    return error and _LIMIT.sub(lambda found: f"equal to {_in_its_unit(option, float(found[1])):g}", error)


def _part(form: FormData, name: str, part: str) -> str:
    typed = form.get(f"{name}.{part}")
    return typed.strip() if isinstance(typed, str) else ""


def _buses(chosen: Any, path: Any, sys: Path) -> list[Choice]:
    """The system's buses, with the one a device uses marked.

    A device follows its bus by what the bus is (``path``), which is what the daemon opens. A USB
    adapter that has another number since the device was saved is the one marked, and said to be.
    """
    found = []
    numbers = buses(sys)
    followed = next((number for number in numbers if path and identity(number, sys) == path), None)
    # The bus that was meant is gone (an adapter that's unplugged). Whatever has its number now isn't
    # offered as the device's: it gets an entry of its own, and choosing another bus is the user's doing.
    gone = bool(path) and followed is None
    marked = followed if followed is not None else (None if gone else chosen)
    for number in numbers:
        words = what(number, sys)
        label = f"Bus {number}: {words}" if words else f"Bus {number}"
        if number == followed and number != chosen:
            label += f" (was bus {chosen} when this was saved)"
        found.append(Choice(str(number), label, number == marked))
    if gone and numbers:
        found.append(Choice(KEPT, f"Bus {chosen}: the bus this was set up on isn't on this system now", True))
    elif isinstance(marked, int) and marked not in numbers and numbers:
        found.append(Choice(str(marked), f"Bus {marked}: not on this system now", True))
    return found
