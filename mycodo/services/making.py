"""Making a Blueprint from what there is: the text of its file, and what isn't in it.

It's for giving to others, so what's somebody's own stays out: passwords and keys, Python code, pins, buses and
addresses, and where they live. What's connected to something can be asked for in its place, so whoever uses
the file picks what they have. Every text that a user typed and that is in the file is named, to be looked at before
it's given away.
"""

import json
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from mycodo import __version__
from mycodo.db import DeviceKind
from mycodo.registry import InvalidOptions, LoadedModule, Registry
from mycodo.registry import options as option_tools
from mycodo.registry.blueprints import ADDRESS, EQUIPMENT, METHOD, ROWS_OF
from mycodo.registry.check import MODULE_ID
from mycodo.services.dashboards import DashboardInfo, DashboardService, WidgetInfo
from mycodo.services.devices import (
    CHANNEL_DEFAULTS,
    INTERLOCKS,
    LISTED_FROM,
    ChannelInfo,
    DeviceInfo,
    DeviceService,
    MeasurementInfo,
    NotFound,
    ServiceError,
    measured_on,
    sends_again,
    state_of,
)
from mycodo.services.methods import MethodInfo, MethodService, set_of, set_of_row
from mycodo.widgets import COLUMNS, WIDGETS

# Options that say where on this computer something is connected
CONNECTED = {"gpio_pin", "i2c", "spi", "uart", "bluetooth"}
# Those whose value is of one computer, or nobody else's business
OWN = {"secret", "code"} | CONNECTED
# And options that are, by their ID
PLACE = {"latitude", "longitude"}
TEXTS = {"text", "multiline_text"}
EMPTY: tuple[Any, ...] = (None, "", [])
# What a line of the file can have before it's written over several
WIDTH = 116


@dataclass
class Made:
    """A Blueprint made from what there is."""

    text: str
    # What isn't in it, in words, and the texts of the user's that are
    left_out: list[str] = field(default_factory=list)
    typed: list[str] = field(default_factory=list)
    # Whether it asks for something
    asks: bool = False


def asked_for(module: LoadedModule | None, kind: str) -> bool:
    """Whether a device is asked for unless someone says otherwise: what's connected to something. What the computer
    knows by itself is the same everywhere."""
    if kind not in EQUIPMENT.values() or module is None:
        return False
    connected = any(one["type"] in CONNECTED for one in module.options)
    return connected or bool(set(module.declaration.get("interfaces", ())) - {"none"}) or kind == DeviceKind.OUTPUT


class BlueprintMaker:
    def __init__(
        self, registry: Registry, devices: DeviceService, dashboards: DashboardService, methods: MethodService
    ) -> None:
        self._registry, self._devices, self._dashboards, self._methods = registry, devices, dashboards, methods

    def dashboards(self) -> list[DashboardInfo]:
        """Those that can be in a Blueprint."""
        return self._dashboards.all()

    def showing(self, devices: Collection[str]) -> set[str]:
        """The dashboards that show something of these devices."""
        widgets = {
            use.owner_id for one in devices for use in self._devices.used_by(one) if use.owner_kind not in ("device",)
        }
        boards = [self._dashboards.get(one.id) for one in self._dashboards.all()]
        return {board.id for board in boards if any(one.id in widgets for one in board.widgets)}

    def make(
        self,
        *,
        name: str,
        description: str,
        author: str = "",
        devices: Sequence[str] = (),
        asked: Sequence[str] | None = None,
        dashboards: Sequence[str] = (),
    ) -> Made:
        """
        :param devices: those that are in it, by their IDs. Their Actions come along
        :param asked: those of them that are asked for: it's only said what's needed of them. None: those that are
            connected to something
        :param dashboards: the first is the Blueprint's. Each of several is a part
        """
        every = self._devices.all()
        boards = [self._dashboards.get(one) for one in dict.fromkeys(dashboards)]
        if not boards and not devices:
            raise ServiceError("Choose what's to be in it")
        if not name.strip() or not description.strip():
            raise ServiceError("It needs a name, and a description of what it's for")
        if unknown := set(devices) - {one.id for one in every}:
            raise NotFound(f"There's no device {min(unknown)}")
        if asked is None:
            asked = [one.id for one in every if asked_for(self._registry.find(one.kind, one.module), one.kind)]
        return _Making(self._registry, every, set(devices), set(asked), boards, self._methods.all()).made(
            name.strip(), description.strip(), author.strip()
        )


class _NotThere(Exception):
    """A value that can't be in the file."""


class _Making:
    def __init__(
        self,
        registry: Registry,
        every: Sequence[DeviceInfo],
        chosen: set[str],
        asked: set[str],
        boards: Sequence[DashboardInfo],
        methods: Sequence[MethodInfo],
    ) -> None:
        self._registry, self._boards = registry, boards
        self._methods = {one.id: one for one in methods}
        # Those that something in the file goes by, each as it's written there
        self._with: dict[str, dict[str, Any]] = {}
        self._devices = {one.id: one for one in every}
        asked = {one.id for one in every if one.id in asked and one.kind in EQUIPMENT.values()}
        chosen |= {one.id for one in every if one.parent_id in chosen}
        self._kept = [one for one in every if one.id in chosen and one.id not in asked]
        # An Action of something that's asked for has nothing to be added to
        self._kept = [one for one in self._kept if one.parent_id is None or one.parent_id not in asked]
        self._lost = [one for one in every if one.parent_id in asked and one.id in chosen]
        self._of: dict[str, tuple[DeviceInfo, ChannelInfo | MeasurementInfo]] = {}
        for one in every:
            self._of |= {channel.id: (one, channel) for channel in one.channels}
            self._of |= {measurement.id: (one, measurement) for measurement in one.measurements}
        self._names: dict[str, str] = {}
        self._used: set[str] = set()
        for one in self._kept:
            self._names[one.id] = self._called(one.name)
        self._questions: dict[str, dict[str, Any]] = {}
        self._out: dict[str, None] = {}
        self._typed: dict[str, None] = {}

    def made(self, name: str, description: str, author: str) -> Made:
        found: dict[str, Any] = {"id": self._called(name, own=False), "name": name, "version": "1.0"}
        if author:
            found["author"] = author
        found |= {"requires_mycodo": ".".join(re.findall(r"\d+", __version__)[:2]), "description": description}
        add = [self._item(one) for one in self._in_order()]
        shown = [self._dashboard(board) for board in self._boards]
        if len(shown) > 1:
            self._typed |= dict.fromkeys(board.name for board in self._boards)
        shown = [one for one in shown if one["widgets" if "widgets" in one else "rows"]]
        if self._questions:
            found["questions"] = list(self._questions.values())
        add += self._with.values()
        if add:
            found["add"] = add
        if len(shown) == 1:
            found["dashboard"] = {key: one for key, one in shown[0].items() if key != "name"}
        elif shown:
            taken: set[str] = set()
            found["parts"] = []
            for board in shown:
                id = _slug(board["name"], taken, "part")
                found["parts"].append({"id": id, "name": board["name"], "dashboard": board})
        if not add and not shown:
            raise ServiceError("Nothing is left of what you chose that can be in a file. " + " ".join(self._out))
        for one in self._lost:
            self._say(f"{one.name}, an Action of {self._name_of(one.parent_id)}: that one is asked for")
        text = f'"""Made with Mycodo {__version__}. This file is read as data, and never run."""\n\nBLUEPRINT = '
        return Made(text + _written(found) + "\n", list(self._out), list(self._typed), bool(self._questions))

    # What things are called in the file

    def _called(self, name: str, own: bool = True) -> str:
        return _slug(name, self._used if own else set(), "thing" if own else "blueprint")

    def _name_of(self, device_id: str | None) -> str:
        found = self._devices.get(device_id or "")
        return found.name if found is not None else "?"

    def _say(self, what: str) -> None:
        self._out[what] = None

    # The devices

    def _in_order(self) -> list[DeviceInfo]:
        order = (DeviceKind.INPUT, DeviceKind.OUTPUT, DeviceKind.FUNCTION, DeviceKind.ACTION)
        return sorted(self._kept, key=lambda one: order.index(DeviceKind(one.kind)))

    def _item(self, device: DeviceInfo) -> dict[str, Any]:
        module = self._registry.find(device.kind, device.module)
        found: dict[str, Any] = {"as": self._names[device.id], str(device.kind): device.module}
        found["name"] = self._own_text(device.name)
        if device.parent_id is not None:
            found["in"] = self._names[device.parent_id]
            if device.action_list:
                found["list"] = device.action_list
            if device.no_wait:
                self._say(f"That {device.name} lets the next Action begin without waiting for it")
        if module is None:
            self._say(f"The settings of {device.name}: its module {device.module} isn't installed")
            return found
        if device.period is not None and device.period != module.declaration.get("period"):
            found["period"] = _whole(device.period)
        if device.start_offset is not None:
            self._say(f"When {device.name} begins to measure")
        if device.actions_again != "skip":
            self._say(f"What {device.name} does when its Actions are asked for while they still run")
        if not device.options_valid:
            self._say(f"The settings of {device.name}: they have to be saved on its page first")
            return found
        for option in module.options:
            if option["id"] in device.saved_secrets:
                self._say(f"{device.name}: {option.get('label', option['id'])}")
        if options := self._options(module.options, device.options, _defaults(module), device.name):
            found["options"] = options
        if device.kind != DeviceKind.ACTION:
            channels = {one.number: given for one in device.channels if (given := self._channel(device, module, one))}
            if channels:
                found["channels"] = channels
            measured = self._measurements(device, module)
            if measured:
                found["measurements"] = measured
        return found

    def _channel(self, device: DeviceInfo, module: LoadedModule, channel: ChannelInfo) -> dict[str, Any]:
        found: dict[str, Any] = {}
        if channel.name:
            found["name"] = self._own_text(channel.name)
        declared = module.declaration.get("channel_options", ())
        begins = {str(one["id"]): one.get("default") for one in declared}
        if options := self._options(declared, channel.options, begins, device.name):
            found["options"] = options
        settings = dict(channel.settings or {})
        if settings.pop(INTERLOCKS, None):
            self._say(f"What {device.name} is never on together with")
        if settings.pop("order", None):
            self._say(f"In which order Functions that share {device.name} count")
        defaults = {**CHANNEL_DEFAULTS, "force": sends_again(module)}
        if changed := {key: value for key, value in settings.items() if value != defaults.get(key)}:
            found["settings"] = {key: _whole(one) if isinstance(one, float) else one for key, one in changed.items()}
        return found

    def _measurements(self, device: DeviceInfo, module: LoadedModule) -> dict[int, dict[str, Any]]:
        found: dict[int, dict[str, Any]] = {}
        declared = {one["channel"]: one for one in module.declaration.get("measurements", ())}
        for one in device.measurements:
            if one.display_unit is not None:
                named = one.name or self._registry.units.kind(one.kind).name
                self._say(f"The unit that {named} of {device.name} is shown in")
            if one.transform:
                self._say(f"How {device.name} is rescaled: that's of your sensor")
            if one.channel is None or one.channel not in declared or measured_on(device, one.channel) != one:
                # Of a list among its options, which has its name
                continue
            given: dict[str, Any] = {}
            if one.name and one.name != declared[one.channel].get("name", ""):
                given["name"] = self._own_text(one.name)
            if one.enabled != declared[one.channel].get("enabled", True):
                given["enabled"] = one.enabled
            if given:
                found[one.channel] = given
        return found

    def _own_text(self, text: str) -> str:
        self._typed[text] = None
        return text

    # Options, of a device, of an item in a list, and of a widget

    def _options(
        self,
        options: Sequence[Mapping[str, Any]],
        values: Mapping[str, Any],
        defaults: Mapping[str, Any],
        of: str,
    ) -> dict[str, Any]:
        """Those that are set, without what's somebody's own."""
        found: dict[str, Any] = {}
        shown = option_tools.shown_options(options, values)
        for option in options:
            id, kind, value = str(option["id"]), option["type"], values.get(option["id"])
            if id not in shown or value == defaults.get(id):
                continue
            own = kind in OWN or id in PLACE or option.get("private", False)
            if value in EMPTY:
                if defaults.get(id) not in EMPTY and not own:
                    # Someone emptied it
                    found[id] = value
                continue
            label = f"{of}: {option.get('label', id)}"
            if own:
                self._say(label)
                continue
            try:
                found[id] = self._value(option, value, of)
            except _NotThere:
                self._say(label)
        return found

    def _value(self, option: Mapping[str, Any], value: Any, of: str) -> Any:
        kind = option["type"]
        if kind == "group_list":
            inner = option["options"]
            defaults = {str(one["id"]): one.get("default") for one in inner}
            found = []
            for item in value:
                given = self._options(inner, item, defaults, of)
                chooses = [one for one in inner if one["type"] in option_tools.REFERENCES and item.get(one["id"])]
                if given and (not chooses or any(one["id"] in given for one in chooses)):
                    found.append(given)
            if not found:
                raise _NotThere
            return found
        if kind == "measurements":
            listed = [self._refer("measurement", str(one["measurement"]), option) for one in value]
            return listed
        if kind in option_tools.REFERENCES:
            return self._refer(kind, str(value[kind]), option)
        if kind in TEXTS:
            if ADDRESS.search(value):
                raise _NotThere
            return self._own_text(value)
        return _whole(value) if isinstance(value, float) else value

    def _refer(self, target: str, id: str, option: Mapping[str, Any]) -> dict[str, str]:
        """What names another device in the file: that one, or a question for it."""
        if target == METHOD:
            return {METHOD: self._method(id)}
        if target == "device":
            if id not in self._names:
                raise _NotThere
            return {"device": self._names[id]}
        if id not in self._of:
            raise _NotThere
        device, part = self._of[id]
        if device.id in self._names:
            number = self._number(device, part)
            if number is None:
                raise _NotThere
            return {target: f"{self._names[device.id]}.{number}"}
        if target == "measurement" and device.kind == DeviceKind.OUTPUT:
            states = {one.id: channel for channel in device.channels if (one := state_of(device, channel))}
            channel = states.get(id)
            if channel is None:
                raise _NotThere
            return {"state": self._ask("channel", device, channel)}
        if EQUIPMENT.get(target) != device.kind or device.parent_id is not None:
            # What a Function works out can't be asked for: it's of that one only
            raise _NotThere
        return {"answer": self._ask(target, device, part)}

    def _method(self, id: str) -> str:
        """What a method is called in the file, which has it from then on."""
        method = self._methods.get(id)
        if method is None or method.fault:
            raise _NotThere
        if id not in self._with:
            self._names[id] = self._called(method.name)
            # Before the one it holds: that's found by this
            found = self._with[id] = {"as": self._names[id], METHOD: method.type, "name": self._own_text(method.name)}
            if options := set_of(method.type, method.settings):
                found["options"] = options
                for other in options.get("others", ()):
                    self._own_text(other["name"])
            found[ROWS_OF[method.type]] = [self._row(method, row.options) for row in method.rows]
            if method.laid:
                self._say(f"What's laid over {method.name}")
        return self._names[id]

    def _row(self, method: MethodInfo, options: Mapping[str, Any]) -> dict[str, Any]:
        found = set_of_row(method.type, options)
        if found.get("schedule"):
            found["schedule"] = {METHOD: self._method(str(found["schedule"]))}
        if found.get("name"):
            self._own_text(found["name"])
        kept = []
        for task in found.get("tasks", ()):
            if ADDRESS.search(task.get("text", "")):
                self._say(f"Something to do in {method.name}: there's an address in it")
            else:
                self._own_text(task.get("text", ""))
                kept.append(task)
        if "tasks" in found:
            found["tasks"] = kept
        return {name: _whole(one) if isinstance(one, float) else one for name, one in found.items()}

    def _number(self, device: DeviceInfo, part: ChannelInfo | MeasurementInfo) -> int | None:
        if isinstance(part, ChannelInfo):
            return part.number
        if part.channel is None:
            return None
        module = self._registry.find(device.kind, device.module)
        listed = module.declaration.get("measurements_from") if module is not None else None
        items = [one.get(option_tools.ITEM_ID) for one in device.options.get(listed, ())] if listed else []
        if part.id in items:
            # Numbered anew when they're added
            always = [one["channel"] for one in module.declaration["measurements"]] if module else []
            return int(max([LISTED_FROM - 1, *always])) + 1 + items.index(part.id)
        first = next(one for one in device.measurements if one.channel == part.channel)
        # A channel is named, and the first it measures is meant
        return part.channel if first.id == part.id else None

    def _ask(self, target: str, device: DeviceInfo, part: ChannelInfo | MeasurementInfo) -> str:
        if part.id in self._questions:
            return str(self._questions[part.id]["id"])
        found: dict[str, Any] = {"type": target, "label": device.name, "required": True}
        if isinstance(part, ChannelInfo):
            if len(device.channels) > 1:
                found["label"] = f"{device.name}, {part.name or f'channel {part.number}'}"
            if part.type:
                found["types"] = [part.type]
        else:
            if len(device.measurements) > 1:
                named = part.name or self._registry.units.kind(part.kind).name
                found["label"] = f"{device.name}, {named}"
            found["kinds"] = [part.kind]
        self._questions[part.id] = {"id": self._called(found["label"])} | found
        self._own_text(found["label"])
        return str(self._questions[part.id]["id"])

    # The dashboards

    def _dashboard(self, board: DashboardInfo) -> dict[str, Any]:
        widgets = []
        for widget in sorted(board.widgets, key=lambda one: (one.y, one.x)):
            if (made := self._widget(board, widget)) is not None:
                widgets.append(((widget.x, widget.y, widget.width, widget.height), made))
        rows = _rows(widgets)
        if rows is not None:
            return {"name": board.name, "rows": rows}
        return {"name": board.name, "widgets": [one | {"place": list(place)} for place, one in widgets]}

    def _widget(self, board: DashboardInfo, widget: WidgetInfo) -> dict[str, Any] | None:
        kind = WIDGETS.get(widget.kind)
        called = f"{widget.name or (kind.name if kind else widget.kind)} on {board.name}"
        if kind is None:
            self._say(called)
            return None
        found: dict[str, Any] = {"kind": widget.kind}
        if widget.name:
            found["name"] = self._own_text(widget.name)
        defaults = option_tools.to_stored(option_tools.validate(kind.model, {}))
        options = self._options(kind.options, widget.options, defaults, called)
        shows = [one for one in kind.options if _chooses(one) and widget.options.get(one["id"])]
        if shows and not any(one["id"] in options for one in shows):
            # Nothing of what it shows is in the file
            self._say(called)
            return None
        if options:
            found["options"] = options
        position = None if widget.phone_position is None else widget.phone_position + 1
        phone = {"position": position, "height": widget.phone_height, "hidden": widget.phone_hidden or None}
        if any(phone.values()):
            found["phone"] = {name: one for name, one in phone.items() if one}
        return found


def _chooses(option: Mapping[str, Any]) -> bool:
    return option["type"] in option_tools.REFERENCES or any(_chooses(one) for one in option.get("options", ()))


def _defaults(module: LoadedModule) -> dict[str, Any]:
    try:
        return option_tools.to_stored(module.validate({}))
    except InvalidOptions:
        return {}


def _whole(value: float) -> float | int:
    return int(value) if value == int(value) else value


def _slug(name: str, taken: set[str], otherwise: str) -> str:
    """What a name is as an id: Kettle probe is kettle_probe."""
    found = re.sub(r"[^a-z0-9]+", "_", name.casefold()).strip("_")[:40].strip("_")
    base = found if MODULE_ID.fullmatch(found) else otherwise
    called, number = base, 1
    while called in taken:
        number += 1
        called = f"{base}_{number}"
    taken.add(called)
    return called


def _rows(widgets: Sequence[tuple[Sequence[int], dict[str, Any]]]) -> list[dict[str, Any]] | None:
    """The widgets as rows that are filled from side to side, or None when they aren't placed like that."""
    rows: dict[tuple[int, int], list[tuple[Sequence[int], dict[str, Any]]]] = {}
    for place, one in widgets:
        rows.setdefault((place[1], place[3]), []).append((place, one))
    found, ends = [], 0
    for (y, high), listed in sorted(rows.items(), key=lambda row: row[0]):
        x = 0
        for place, _ in listed:
            if place[0] != x:
                return None
            x += place[2]
        if x != COLUMNS or y < ends:
            return None
        ends = y + high
        same = len({place[2] for place, _ in listed}) == 1
        made = [one if same else one | {"width": place[2]} for place, one in listed]
        found.append({"height": high, "widgets": made})
    return found


def _written(value: Any, indent: int = 0, before: int = 12) -> str:
    """A value as the text of a Python file, as a person would lay it out."""
    line = _on_one_line(value)
    if not isinstance(value, dict | list) or not value or (len(line) + indent + before < WIDTH and _short(value)):
        return line
    inner = " " * (indent + 4)
    return "\n".join(_lines(value, inner, indent)) + "\n" + " " * indent + ("}" if isinstance(value, dict) else "]")


def _lines(value: Any, inner: str, indent: int) -> Iterator[str]:
    yield "{" if isinstance(value, dict) else "["
    if isinstance(value, dict):
        for key, one in value.items():
            named = _on_one_line(key)
            yield f"{inner}{named}: {_written(one, indent + 4, len(named) + 3)},"
    else:
        for one in value:
            yield f"{inner}{_written(one, indent + 4, 1)},"


def _short(value: Any) -> bool:
    """Whether something is read well on one line: nothing in it goes deep."""
    inside = value.values() if isinstance(value, dict) else value
    return not any(isinstance(one, dict | list) and any(isinstance(two, dict | list) for two in
                   (one.values() if isinstance(one, dict) else one)) for one in inside)  # fmt: skip


def _on_one_line(value: Any) -> str:
    if isinstance(value, str):
        # What JSON makes of a text is a text of Python too
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_on_one_line(key)}: {_on_one_line(one)}" for key, one in value.items()) + "}"
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_on_one_line(one) for one in value) + "]"
    return repr(value)
