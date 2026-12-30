"""The widgets a dashboard can have: what each is called, the settings it has and how large a new one is.

A widget's settings are declared as a module's options are (see ``mycodo.module.declaration``), so the pages
draw its form from them, they're checked the same way, and what they use of a device is known. Showing one is
the pages' work: nothing of a widget runs in the daemon.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from mycodo.registry.options import build_model

# The grid of a dashboard, which a widget's place and size are counted in
COLUMNS, ROWS_MOST = 24, 1000
# The lines of a graph, in the order they get them. Each is drawn in a step of its own on light and on dark.
COLORS = ("blue", "orange", "teal", "yellow", "pink", "green")
SECONDS = {"minutes": 60, "hours": 3600, "days": 86400, "weeks": 604800}
# What a graph can show at once, in seconds, and how many lines
SPAN_LEAST, SPAN_MOST, LINES_MOST = 60, 10 * 366 * 86400, 30

_SIZE = {"type": "number", "min": 0.3, "max": 10, "unit": "×", "advanced": True, "required": True}
# What every widget has, after its own
COMMON: list[dict[str, Any]] = [
    {"id": "show_title", "type": "boolean", "label": "Show the widget's name", "default": True, "advanced": True},
    _SIZE
    | {
        "id": "title_size",
        "label": "Name Font Size",
        "default": 1.0,
        "show_if": {"option": "show_title", "equals": True},
    },
    {"id": "frame", "type": "boolean", "label": "Frame and background", "default": True, "advanced": True},
]


def _color(own: str = "own_color", by_itself: str = "Automatic") -> list[dict[str, Any]]:
    """The two options of a color: one of the names, which looks well on light and on dark, or any."""
    names = [{"value": name, "label": name.capitalize()} for name in COLORS]
    return [
        {
            "id": "color",
            "type": "select",
            "label": "Color",
            "choices": [{"value": "auto", "label": by_itself}, *names, {"value": "own", "label": "One of your own"}],
            "default": "auto",
            "required": True,
        },
        {
            "id": own,
            "type": "color",
            "label": "Your color",
            "help": "The same on a light and on a dark page.",
            "default": "#257de0",
            "show_if": {"option": "color", "equals": "own"},
        },
    ]


_GRAPH: list[dict[str, Any]] = [
    {
        "id": "length",
        "type": "number",
        "label": "X-Axis Duration",
        "help": "How much time the graph shows, up to now.",
        "default": 24,
        "min": 0.1,
        "required": True,
    },
    {
        "id": "length_unit",
        "type": "select",
        "label": "Counted in",
        "choices": [{"value": one, "label": one.capitalize()} for one in SECONDS],
        "default": "hours",
        "required": True,
    },
    {
        "id": "lines",
        "type": "group_list",
        "label": "Measurements",
        "item_label": "Measurement",
        "max_items": LINES_MOST,
        "options": [
            {
                "id": "measurement",
                "type": "measurement",
                "label": "Measurement",
                "help": "Of an Input, a Function or an Output. Those in the same unit share an axis.",
            },
            {
                "id": "drawn",
                "type": "select",
                "label": "Drawn as",
                "choices": [
                    {"value": "auto", "label": "Automatic"},
                    {"value": "line", "label": "A line"},
                    {"value": "steps", "label": "Steps"},
                    {"value": "columns", "label": "Columns"},
                    {"value": "area", "label": "A filled line"},
                    {"value": "points", "label": "Points"},
                    {"value": "strip", "label": "A strip along the bottom"},
                ],
                "default": "auto",
                "required": True,
                "help": "Automatic: on or off as a strip along the bottom, a duty cycle and other values that are "
                "stored when they change as steps, and the rest as a line.",
            },
            *_color(),
            {"id": "name", "type": "text", "label": "Name", "max_length": 100, "advanced": True},
            {
                "id": "axis_min",
                "type": "measurement_value",
                "of": "measurement",
                "label": "Its axis begins at",
                "help": "Empty: automatic. Of those that share an axis, the lowest that's set here counts.",
                "advanced": True,
            },
            {
                "id": "axis_max",
                "type": "measurement_value",
                "of": "measurement",
                "label": "Its axis ends at",
                "help": "Empty: automatic. Of those that share an axis, the highest that's set here counts.",
                "advanced": True,
            },
            {
                "id": "own_axis",
                "type": "boolean",
                "label": "An axis of its own",
                "help": "Not the one that others in its unit share.",
                "default": False,
                "advanced": True,
            },
            {
                "id": "every_value",
                "type": "boolean",
                "label": "Every value",
                "help": "Each value as it was stored, and no averages. A graph of a long time takes longer to come up "
                "then. With more than 20,000 values it goes by averages all the same.",
                "default": False,
                "advanced": True,
            },
        ],
    },
    {
        "id": "marks",
        "type": "group_list",
        "label": "Marked values",
        "item_label": "Marked value",
        "help": "A line at a value, such as a setpoint, or a range that's shaded, such as from 20 to 24 °C.",
        "max_items": LINES_MOST,
        "options": [
            {
                "id": "measurement",
                "type": "measurement",
                "label": "On the axis of",
                "help": "One of the measurements of this graph.",
            },
            {"id": "from_value", "type": "measurement_value", "of": "measurement", "label": "At, or from"},
            {
                "id": "to_value",
                "type": "measurement_value",
                "of": "measurement",
                "label": "To",
                "help": "Empty: a line at the one value.",
            },
            {"id": "name", "type": "text", "label": "Name", "max_length": 100},
            *_color(by_itself="Gray"),
        ],
    },
    {
        "id": "band",
        "type": "boolean",
        "label": "Show the lowest and highest values",
        "help": "As a band around each line, where a point of it stands for several values. A short peak shows in it "
        "that isn't in the average.",
        "default": True,
        "advanced": True,
    },
    {
        "id": "gaps",
        "type": "boolean",
        "label": "Leave gaps",
        "help": "The line is broken where an Input missed at least three of its measurements. One that waits for its "
        "values has no period to go by, and its line goes on.",
        "default": True,
        "advanced": True,
    },
    {
        "id": "buttons",
        "type": "boolean",
        "label": "Enable Header Buttons",
        "help": "To go back in time and to save the graph as a picture.",
        "default": True,
        "advanced": True,
    },
    {
        "id": "slider",
        "type": "boolean",
        "label": "Slider under the graph",
        "help": "To choose the part of the time that's shown, and move along.",
        "default": False,
        "advanced": True,
    },
    {
        "id": "legend",
        "type": "boolean",
        "label": "Enable Graph Legend",
        "help": "The names under the graph, with the values under the pointer or the newest. Press one to hide its "
        "line.",
        "default": True,
        "advanced": True,
    },
    _SIZE | {"id": "axis_size", "label": "Graph Axis Value Font Size", "default": 1.0},
    {
        "id": "axis_titles",
        "type": "boolean",
        "label": "Axis Titles",
        "help": "What's measured, beside each axis. The unit is there then, and not at each value.",
        "default": False,
        "advanced": True,
    },
    _SIZE
    | {
        "id": "title_font",
        "label": "Graph Axis Title Font Size",
        "default": 1.0,
        "show_if": {"option": "axis_titles", "equals": True},
    },
    _SIZE
    | {
        "id": "legend_size",
        "label": "Graph Legend Font Size",
        "default": 1.0,
        "show_if": {"option": "legend", "equals": True},
    },
]

_MEASUREMENT: list[dict[str, Any]] = [
    {
        "id": "values",
        "type": "group_list",
        "label": "Measurements",
        "item_label": "Measurement",
        "max_items": LINES_MOST,
        "options": [
            {
                "id": "measurement",
                "type": "measurement",
                "label": "Measurement",
                "help": "Of an Input, a Function or an Output.",
            },
            {
                "id": "name",
                "type": "text",
                "label": "Name",
                "max_length": 100,
                "help": "Shown in place of the device's and the measurement's.",
                "advanced": True,
            },
            {
                "id": "decimals",
                "type": "integer",
                "label": "Decimal Places",
                "min": 0,
                "max": 10,
                "help": "Empty: automatic, more of them the smaller the value is.",
                "advanced": True,
            },
            {
                "id": "max_age",
                "type": "duration",
                "label": "Max Age",
                "min": 1,
                "help": "A value older than this is shown as old. Empty: automatic, once its device has missed a "
                "measurement.",
                "advanced": True,
            },
        ],
    },
    {"id": "show_name", "type": "boolean", "label": "Show Name", "help": "The device's.", "default": True},
    {
        "id": "show_measurement",
        "type": "boolean",
        "label": "Show Measurement",
        "help": "What it measures.",
        "default": True,
    },
    {"id": "show_channel", "type": "boolean", "label": "Show Channel", "default": False},
    {"id": "show_unit", "type": "boolean", "label": "Show Unit", "default": True},
    {"id": "show_time", "type": "boolean", "label": "Show Timestamp", "help": "When it was measured.", "default": True},
    _SIZE | {"id": "value_size", "label": "Value Font Size", "default": 1.7},
    _SIZE
    | {
        "id": "unit_size",
        "label": "Unit Font Size",
        "default": 0.9,
        "show_if": {"option": "show_unit", "equals": True},
    },
    _SIZE
    | {
        "id": "time_size",
        "label": "Timestamp Font Size",
        "default": 0.8,
        "show_if": {"option": "show_time", "equals": True},
    },
]

_TEXT: list[dict[str, Any]] = [
    {
        "id": "text",
        "type": "multiline_text",
        "label": "Text",
        "help": "To name or explain a part of the dashboard. Empty: only room between other widgets.",
        "max_length": 10000,
    },
    _SIZE | {"id": "size", "label": "Font Size", "default": 1.0, "advanced": False},
    {
        "id": "align",
        "type": "select",
        "label": "Where it stands",
        "choices": [
            {"value": "left", "label": "At the left"},
            {"value": "center", "label": "In the middle"},
            {"value": "right", "label": "At the right"},
        ],
        "default": "left",
        "required": True,
    },
    {
        "id": "height",
        "type": "select",
        "label": "At what height",
        "choices": [
            {"value": "top", "label": "At the top"},
            {"value": "middle", "label": "In the middle"},
            {"value": "bottom", "label": "At the bottom"},
        ],
        "default": "middle",
        "required": True,
    },
]


@dataclass(frozen=True)
class WidgetKind:
    """One kind of widget."""

    id: str
    name: str
    # What it's for, read where it's added
    description: str
    # The size of a new one on the grid
    width: int
    height: int
    options: Sequence[Mapping[str, Any]]
    model: type[BaseModel] = field(repr=False, compare=False)
    # Raised when the options change, with what converts saved ones
    options_version: int = 1


def _kind(id: str, name: str, description: str, size: tuple[int, int], options: list[dict[str, Any]]) -> WidgetKind:
    every = [*options, *COMMON]
    return WidgetKind(id, name, description, *size, options=every, model=build_model(f"{id}_widget_options", every))


WIDGETS: dict[str, WidgetKind] = {
    one.id: one
    for one in (
        _kind(
            "graph",
            "Graph",
            "Measurements over time, from the last minutes to the last years. Drag across it to look closer.",
            (24, 13),
            _GRAPH,
        ),
        _kind("measurement", "Measurement", "The newest value of one or several measurements.", (6, 5), _MEASUREMENT),
        _kind("text", "Text", "A heading, an explanation, or only some room between other widgets.", (12, 3), _TEXT),
    )
}


def span_of(options: Mapping[str, Any]) -> int:
    """How many seconds a graph shows."""
    seconds = float(options.get("length") or 24) * SECONDS.get(str(options.get("length_unit")), 3600)
    return round(min(SPAN_MOST, max(SPAN_LEAST, seconds)))
