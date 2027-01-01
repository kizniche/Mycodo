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
# Those that say how something is: the ranges of a gauge, and a light. What they mean is always written beside them.
SIGNALS = ("green", "yellow", "orange", "red", "blue", "gray")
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


def _color(by_itself: str = "Automatic", of: str = "", label: str = "Color", **more: Any) -> list[dict[str, Any]]:
    """The two options of a color: one of the names, which looks well on light and on dark, or any.

    :param of: what the options' IDs begin with, for a widget with several colors
    """
    names = [{"value": name, "label": name.capitalize()} for name in COLORS]
    return [
        {
            "id": f"{of}color",
            "type": "select",
            "label": label,
            "choices": [{"value": "auto", "label": by_itself}, *names, {"value": "own", "label": "One of your own"}],
            "default": "auto",
            "required": True,
        }
        | more,
        {
            "id": f"{of}own_color",
            "type": "color",
            "label": "Your color",
            "help": "The same on a light and on a dark page.",
            "default": "#257de0",
            "show_if": {"option": f"{of}color", "equals": "own"},
        }
        | more,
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

_NAME: dict[str, Any] = {
    "id": "name",
    "type": "text",
    "label": "Name",
    "max_length": 100,
    "help": "Shown in place of the device's and the measurement's.",
    "advanced": True,
}
_DECIMALS: dict[str, Any] = {
    "id": "decimals",
    "type": "integer",
    "label": "Decimal Places",
    "min": 0,
    "max": 10,
    "help": "Empty: automatic, more of them the smaller the value is.",
    "advanced": True,
}
_MAX_AGE: dict[str, Any] = {
    "id": "max_age",
    "type": "duration",
    "label": "Max Age",
    "min": 1,
    "help": "A value older than this is shown as old. Empty: automatic, once its device has missed a measurement.",
    "advanced": True,
}
# What's said of a value beside it
_NAMED: list[dict[str, Any]] = [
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
            _NAME,
            _DECIMALS,
            _MAX_AGE,
        ],
    },
    *_NAMED,
    {"id": "show_time", "type": "boolean", "label": "Show Timestamp", "help": "When it was measured.", "default": True},
    {
        "id": "fit_value",
        "type": "boolean",
        "label": "Fit the value to the widget",
        "help": "The values are as large as there's room for.",
        "default": True,
    },
    _SIZE
    | {
        "id": "value_size",
        "label": "Value Font Size",
        "default": 1.7,
        "show_if": {"option": "fit_value", "equals": False},
    },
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


def _signal(id: str, label: str, default: str, **more: Any) -> dict[str, Any]:
    choices = [{"value": name, "label": name.capitalize()} for name in SIGNALS]
    return {
        "id": id,
        "type": "select",
        "label": label,
        "choices": choices,
        "default": default,
        "required": True,
    } | more


_BY_VALUE: dict[str, Any] = {"show_if": {"option": "counted", "equals": "value"}}
_PART: dict[str, Any] = {
    "type": "number",
    "min": 0,
    "max": 100,
    "unit": "%",
    "show_if": {"option": "counted", "equals": "part"},
}
_GAUGE: list[dict[str, Any]] = [
    {
        "id": "measurement",
        "type": "measurement",
        "label": "Measurement",
        "help": "Of an Input, a Function or an Output.",
    },
    {
        "id": "style",
        "type": "select",
        "label": "Style",
        "choices": [{"value": "needle", "label": "A needle"}, {"value": "arc", "label": "An arc that fills"}],
        "default": "needle",
        "required": True,
    },
    {
        "id": "minimum",
        "type": "measurement_value",
        "of": "measurement",
        "label": "Minimum",
        "help": "Where the gauge begins. Empty: automatic, from the color ranges or from what's measured.",
    },
    {
        "id": "maximum",
        "type": "measurement_value",
        "of": "measurement",
        "label": "Maximum",
        "help": "Where it ends. Empty: automatic.",
    },
    {
        "id": "maximum_of",
        "type": "measurement",
        "label": "Maximum from a measurement",
        "help": "For an end that's measured as well, such as the size of a disk. It takes the place of Maximum, and "
        "has to measure the same kind of thing.",
        "advanced": True,
    },
    {
        "id": "show_maximum",
        "type": "boolean",
        "label": "Show the maximum beside the value",
        "help": "Such as 24 of 30 GB, or 120 of 200 L. It needs a maximum that's set or measured.",
        "default": False,
    },
    {
        "id": "setpoint_of",
        "type": "device",
        "kinds": ["function"],
        "modules": ["pid", "bang_bang", "run_program"],
        "label": "Show the setpoint of",
        "help": "A Function that holds this measurement, or the program that says what it should be. It's marked on "
        "the scale, and said below. A program has to measure its value with the same measurement.",
    },
    {
        "id": "setpoint",
        "type": "measurement_value",
        "of": "measurement",
        "label": "Or a setpoint of your own",
        "help": "A number to mark, for what isn't held by a Function.",
        "advanced": True,
    },
    {
        "id": "ranges",
        "type": "group_list",
        "label": "Color ranges",
        "item_label": "Color range",
        "help": "Which values are good, and which aren't: 20 to 24 °C in green, and above that in red.",
        "max_items": LINES_MOST,
        "options": [
            {
                "id": "counted",
                "type": "select",
                "label": "Goes by",
                "choices": [
                    {"value": "value", "label": "The value"},
                    {"value": "part", "label": "How full the gauge is, in %"},
                ],
                "default": "value",
                "required": True,
                "help": "In % the range stays right when the maximum changes: from 90 % is nearly full on any disk.",
            },
            {
                "id": "from_value",
                "type": "measurement_value",
                "of": "measurement",
                "label": "From",
                "help": "Empty: from the beginning of the gauge.",
            }
            | _BY_VALUE,
            {
                "id": "to_value",
                "type": "measurement_value",
                "of": "measurement",
                "label": "To",
                "help": "Empty: to its end.",
            }
            | _BY_VALUE,
            _PART | {"id": "from_part", "label": "From", "help": "Empty: from the beginning of the gauge."},
            _PART | {"id": "to_part", "label": "To", "help": "Empty: to its end."},
            _signal("color", "Color", "green"),
            {
                "id": "name",
                "type": "text",
                "label": "Name",
                "max_length": 100,
                "help": 'Such as "Too warm". Shown while the value is in this range.',
            },
        ],
    },
    _DECIMALS,
    _MAX_AGE,
    *_NAMED,
    {
        "id": "show_time",
        "type": "boolean",
        "label": "Show Timestamp",
        "help": "When it was measured.",
        "default": False,
    },
    {
        "id": "show_scale",
        "type": "boolean",
        "label": "Show the scale's numbers",
        "default": True,
        "advanced": True,
    },
    _SIZE | {"id": "value_size", "label": "Value Font Size", "default": 1.0},
    _SIZE
    | {
        "id": "unit_size",
        "label": "Unit Font Size",
        "default": 1.0,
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

_OF_A_VALUE: dict[str, Any] = {"show_if": {"option": "shows", "equals": "value"}}
_INDICATOR: list[dict[str, Any]] = [
    {
        "id": "lights",
        "type": "group_list",
        "label": "Lights",
        "item_label": "Light",
        "max_items": LINES_MOST,
        "options": [
            {
                "id": "shows",
                "type": "select",
                "label": "Goes by",
                "choices": [
                    {"value": "value", "label": "The value of a measurement"},
                    {"value": "device", "label": "Whether a device is running"},
                ],
                "default": "value",
                "required": True,
            },
            {
                "id": "measurement",
                "type": "measurement",
                "label": "Measurement",
                "help": "Of an Input, a Function or an Output. An Output has one that says whether it's on.",
            }
            | _OF_A_VALUE,
            {
                "id": "device",
                "type": "device",
                "label": "Device",
                "help": "An Input, an Output or a Function.",
                "show_if": {"option": "shows", "equals": "device"},
            },
            {
                "id": "on_from",
                "type": "measurement_value",
                "of": "measurement",
                "label": "On from",
                "help": "From which value on the light is on. With this and the next empty it's on for anything but 0.",
            }
            | _OF_A_VALUE,
            {
                "id": "on_to",
                "type": "measurement_value",
                "of": "measurement",
                "label": "On up to",
                "help": "Up to which value. Empty: no end.",
            }
            | _OF_A_VALUE,
            _NAME | {"help": "Shown in place of the device's and the measurement's.", "advanced": False},
            {
                "id": "invert",
                "type": "boolean",
                "label": "Invert Colors",
                "help": "The color for on while it's off, and the one for off while it's on. For something that's "
                "right when it's off, such as a leak sensor.",
                "default": False,
                "advanced": True,
            },
            _DECIMALS | _OF_A_VALUE,
            _MAX_AGE
            | _OF_A_VALUE
            | {
                "help": "A value older than this counts as none, and the light is yellow. Empty: automatic, once its "
                "device has missed a measurement.",
            },
        ],
    },
    _signal("on_color", "Color when on", "green"),
    _signal("off_color", "Color when off", "red", help="Gray is right for what's often off, such as a pump."),
    {
        "id": "show_value",
        "type": "boolean",
        "label": "Show Value",
        "help": "Beside the light: the value, or how the device is doing.",
        "default": True,
    },
    {"id": "show_unit", "type": "boolean", "label": "Show Unit", "default": True, "advanced": True},
    _SIZE | {"id": "light_size", "label": "Light Size", "default": 1.0},
    _SIZE | {"id": "value_size", "label": "Font Size", "default": 1.0},
]


def _shown(id: str, label: str, help: str = "", **more: Any) -> dict[str, Any]:
    return {"id": id, "type": "boolean", "label": label, "default": True} | ({"help": help} if help else {}) | more


_HISTORY: list[dict[str, Any]] = [
    {
        "id": "things",
        "type": "group_list",
        "label": "What's looked at",
        "item_label": "Measurement",
        "max_items": LINES_MOST,
        "options": [
            {
                "id": "measurement",
                "type": "measurement",
                "label": "Measurement",
                "help": "Of an Input, a Function or an Output. An Output has one that says whether it's on.",
            },
            {
                "id": "on_from",
                "type": "measurement_value",
                "of": "measurement",
                "label": "On from",
                "help": "From which value it counts as on: 30, for how long it was 30 °C or more. Without one here "
                "and in the next field, it's on at any value but 0.",
            },
            {
                "id": "on_to",
                "type": "measurement_value",
                "of": "measurement",
                "label": "On up to",
                "help": "Up to which value. Empty: no end.",
            },
            _NAME | {"help": "Shown in place of the device's and the measurement's.", "advanced": False},
            {
                "id": "on_text",
                "type": "text",
                "label": "What on is called",
                "max_length": 50,
                "help": 'Such as "Open" or "Too warm". Empty: On.',
            },
            {
                "id": "off_text",
                "type": "text",
                "label": "What off is called",
                "max_length": 50,
                "help": 'Such as "Closed" or "All right". Empty: Off.',
            },
            _signal("color", "Color when on", "green"),
            _signal(
                "off_color",
                "Color when off",
                "gray",
                help="Of the dot beside it, such as green where on means trouble. In the strip off is always gray.",
            ),
        ],
    },
    {
        "id": "length",
        "type": "number",
        "label": "The last",
        "help": "How much time it looks back, up to now.",
        "default": 7,
        "min": 0.1,
        "required": True,
    },
    {
        "id": "length_unit",
        "type": "select",
        "label": "Counted in",
        "choices": [{"value": one, "label": one.capitalize()} for one in SECONDS],
        "default": "days",
        "required": True,
    },
    _shown("show_now", "Since when", "Whether it's on now, and for how long it has been so."),
    _shown("show_strip", "A strip that shows when"),
    _shown("show_times", "How often it was on"),
    _shown("show_total", "How long it was on in total"),
    _shown("show_part", "Which part of the time that is", default=False),
    _shown("show_longest", "The longest time", default=False),
    _shown("show_last", "When it was on last", "While it's off."),
    _SIZE | {"id": "value_size", "label": "Font Size", "default": 1.0},
]


_ONLY_FOR_SOME = "Only users whose role may switch have them."
_WITH_AN_AMOUNT: dict[str, Any] = {"show_if": {"option": "channel", "types": ["pwm", "amount"]}}
_OUTPUT: list[dict[str, Any]] = [
    {"id": "channel", "type": "channel", "label": "Output"},
    _shown("controls", "Enable Output Controls", f"To switch it from the dashboard. {_ONLY_FOR_SOME}"),
    _shown("slider", "Slider", "To set the duty cycle by dragging.", show_if={"option": "channel", "types": ["pwm"]}),
    _shown("timed", "On for a time", "A field to switch it on for so many seconds.", advanced=True),
    _shown("show_status", "Enable Status", "Whether it's on, and what holds it or keeps it off."),
    _shown("show_value", "Enable Value", "Its duty cycle, or the amount.") | _WITH_AN_AMOUNT,
    _shown("show_unit", "Enable Unit", advanced=True, show_if={"option": "channel", "types": ["pwm"]}),
    _DECIMALS | _WITH_AN_AMOUNT,
    _shown("show_time", "Enable Timestamp", "Since when it's been so, what switched it, and when it goes off."),
    _SIZE | {"id": "value_size", "label": "Value Font Size", "default": 1.3},
    _SIZE | {"id": "time_size", "label": "Timestamp Font Size", "default": 0.9},
]

# The Functions that hold a measurement at a setpoint, and have the same commands
REGULATING = ("pid", "bang_bang")
_PID: list[dict[str, Any]] = [
    {
        "id": "device",
        "type": "device",
        "kinds": ["function"],
        "modules": list(REGULATING),
        "label": "Function",
        "help": "A PID or a Bang-Bang Control Function.",
    },
    _shown("show_status", "Enable Status", "Whether it's running, and what it's doing. An error is always shown."),
    _shown("show_source", "What sets the setpoint", "The method and its step, or the measurement it follows."),
    _shown("show_left", "The time that's left", "Where it holds the setpoint for a set time."),
    _shown(
        "show_trend",
        "The last while",
        "A small drawing of what was measured, with the setpoint and how close to it is close enough.",
    ),
    {
        "id": "trend_minutes",
        "type": "number",
        "label": "How long that is",
        "unit": "minutes",
        "default": 30,
        "min": 1,
        "max": 1440,
        "required": True,
        "show_if": {"option": "show_trend", "equals": True},
    },
    _shown("show_info", "Show PID Info", "How much it asks of its outputs. With P, I and D where these are recorded."),
    _shown("set_setpoint", "Show Set Setpoint", f"A field for another setpoint, where it's a number. {_ONLY_FOR_SOME}"),
    {
        "id": "step",
        "type": "number",
        "label": "What − and + change it by",
        "help": "In the unit the setpoint is shown in. Left empty: 0.5 for a temperature, 0.1 for pH and 1 for a "
        "percentage.",
        "min": 0,
        "show_if": {"option": "set_setpoint", "equals": True},
    },
    _shown("controls", "Enable Controls", f"Activate, Deactivate, Auto, Hold and Pause. {_ONLY_FOR_SOME}"),
    _shown(
        "by_hand",
        "By hand",
        "A button to set the output yourself, whatever is measured, until you press Auto.",
        show_if={"option": "controls", "equals": True},
    ),
    {
        "id": "add_minutes",
        "type": "number",
        "label": "More time at a press",
        "unit": "minutes",
        "help": "What the button for more time adds, where it holds the setpoint for a set time. 0: no such button.",
        "default": 5,
        "min": 0,
        "required": True,
        "show_if": {"option": "controls", "equals": True},
    },
    _shown("show_time", "Enable Timestamp", "When it was measured."),
    _DECIMALS,
    _MAX_AGE,
    _SIZE | {"id": "value_size", "label": "Value Font Size", "default": 1.5},
    _SIZE | {"id": "time_size", "label": "Timestamp Font Size", "default": 0.8},
]

_DEVICE: list[dict[str, Any]] = [
    {"id": "device", "type": "device", "label": "Device", "help": "An Input, an Output or a Function."},
    _shown("controls", "Enable Controls", f"Activate and Deactivate. {_ONLY_FOR_SOME}"),
    _shown("show_doing", "Show what it's doing", "What it says of itself. An error is always shown."),
    _shown("show_values", "Show its values", "The newest value of each of its measurements.", default=False),
    _SIZE | {"id": "value_size", "label": "Value Font Size", "default": 1.0},
]

# The Function that runs a program, whose place its widgets show
RUNS = ("run_program",)
_RUN: dict[str, Any] = {
    "id": "device",
    "type": "device",
    "kinds": ["function"],
    "modules": list(RUNS),
    "label": "Program",
    "help": "A Run a Program Function.",
}
_AROUND: dict[str, Any] = {"show_if": {"option": "shows", "equals": "around"}}
_PROGRAM: list[dict[str, Any]] = [
    _RUN,
    {
        "id": "measurement",
        "type": "measurement",
        "label": "Measurement",
        "help": "What's drawn over the program, such as the temperature of the kettle. Empty: the one that the steps "
        "of the program wait for, if there's one.",
    },
    {
        "id": "shows",
        "type": "select",
        "label": "The drawing shows",
        "choices": [
            {"value": "whole", "label": "All of the program, or one round of it"},
            {"value": "step", "label": "The step it's in"},
            {"value": "around", "label": "Some time before and after now"},
        ],
        "default": "whole",
        "required": True,
    },
    {"id": "before", "type": "number", "label": "Before now", "default": 6, "min": 0, "required": True} | _AROUND,
    {"id": "after", "type": "number", "label": "After now", "default": 6, "min": 0, "required": True} | _AROUND,
    {
        "id": "around_unit",
        "type": "select",
        "label": "Counted in",
        "choices": [{"value": one, "label": one.capitalize()} for one in SECONDS],
        "default": "hours",
        "required": True,
    }
    | _AROUND,
    _shown("show_step", "Show the step", "Which one it's in, what's left of it, and what it waits for."),
    _shown(
        "show_needed",
        "Show when you're needed next",
        'For something to do, for "Next step", or for a step where somebody should be there.',
    ),
    _shown("show_next", "Show what comes next", "The step after this one, and when the program ends."),
    _shown(
        "controls", "Enable Controls", f"Freeze, Stop, Resume, Previous step, Next step and more time. {_ONLY_FOR_SOME}"
    ),
    _shown(
        "set_values",
        "Values can be set",
        "A button to have one of the program's values be something else for the rest of the step, or for some seconds.",
    )
    | {"show_if": {"option": "controls", "equals": True}},
    _shown(
        "pick_program",
        "Another program can be picked",
        "A button that picks one of your programs and begins it. What goes by the run with the same program gets the "
        "new one too.",
    )
    | {"show_if": {"option": "controls", "equals": True}},
    {
        "id": "add_minutes",
        "type": "number",
        "label": "More time at a press",
        "unit": "minutes",
        "help": "What the button for more time gives the step it's in. 0: no such button.",
        "default": 5,
        "min": 0,
        "required": True,
        "show_if": {"option": "controls", "equals": True},
    },
    {
        "id": "ask",
        "type": "boolean",
        "label": "Ask before a step is left",
        "help": 'For "Previous step" and "Next step", so that none is left by a touch on the way past the screen. It '
        "doesn't ask where the program only waits for you to press it.",
        "default": True,
        "advanced": True,
        "show_if": {"option": "controls", "equals": True},
    },
    _shown(
        "others",
        "Draw the other measurements, too",
        "Those of the program's other values, if they're of the same kind, such as the temperatures of other vessels.",
    ),
    *_color(of="plan_", label="Color of the program", advanced=True),
    *_color(of="measured_", label="Color of what's measured", advanced=True),
    {
        "id": "band",
        "type": "boolean",
        "label": "Show the lowest and highest values",
        "help": "As a band around what's measured, where a point of its line stands for several values.",
        "default": True,
        "advanced": True,
    },
    {
        "id": "gaps",
        "type": "boolean",
        "label": "Leave gaps",
        "help": "The lines are broken where there are no values, such as while Mycodo was off.",
        "default": True,
        "advanced": True,
    },
    {
        "id": "buttons",
        "type": "boolean",
        "label": "Enable Header Buttons",
        "help": "To save the drawing as a picture.",
        "default": True,
        "advanced": True,
    },
    {
        "id": "legend",
        "type": "boolean",
        "label": "Enable Graph Legend",
        "help": "The names under the drawing, with the values under the pointer or those of now.",
        "default": True,
        "advanced": True,
    },
    _SIZE | {"id": "value_size", "label": "Value Font Size", "default": 1.3},
    _SIZE | {"id": "axis_size", "label": "Graph Axis Value Font Size", "default": 1.0},
    _SIZE
    | {
        "id": "legend_size",
        "label": "Graph Legend Font Size",
        "default": 1.0,
        "show_if": {"option": "legend", "equals": True},
    },
]
_STEPS: list[dict[str, Any]] = [
    _RUN,
    _shown("show_value", "Show the value of each step"),
    _shown("show_length", "Show how long each step lasts"),
    _shown("show_why", "Show what it waits for", "Of the step it's in. A Program widget beside it says it, too."),
    _shown("show_over", "Show the steps that are over"),
    _SIZE | {"id": "value_size", "label": "Font Size", "default": 1.0},
]
_TO_DO: list[dict[str, Any]] = [
    _RUN,
    _shown("controls", "Enable Controls", f"Done, beside each thing to do. {_ONLY_FOR_SOME}"),
    _shown("show_later", "Show what's to do later", "Of the step it's in and of those to come, with when."),
    _shown("show_missed", "Show what was missed", "What wasn't done in a step that's over, until it's done."),
    _shown("show_done", "Show what's done", "Of the step it's in."),
    _SIZE | {"id": "value_size", "label": "Font Size", "default": 1.0},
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
        _kind("gauge", "Gauge", "One value on a scale, with a needle or an arc, and ranges in color.", (6, 8), _GAUGE),
        _kind(
            "indicator",
            "Indicator",
            "A light for each thing that's on or off, in range or not, running or not.",
            (6, 4),
            _INDICATOR,
        ),
        _kind(
            "history",
            "On/Off History",
            "How often and for how long something was on, such as a pump, a door or a heater, and since when it's as "
            "it is now.",
            (12, 5),
            _HISTORY,
        ),
        _kind("output", "Output", "What an Output is at, with buttons and a slider to switch it.", (6, 8), _OUTPUT),
        _kind(
            "pid",
            "Control",
            "What a PID or a Bang-Bang Control holds: what's measured, the setpoint and the last while. It has buttons "
            "to change the setpoint, and to set the output by hand.",
            (6, 13),
            _PID,
        ),
        _kind(
            "device", "Device", "How an Input, an Output or a Function is doing, and activating it.", (6, 4), _DEVICE
        ),
        _kind(
            "program",
            "Program",
            "A program that runs, drawn with what's measured and a line at now, and buttons to freeze it or go on.",
            (12, 13),
            _PROGRAM,
        ),
        _kind(
            "steps", "Steps", "The steps of a program that runs, with the one it's in and what's left.", (6, 9), _STEPS
        ),
        _kind("to_do", "To Do", "What you have to do in a program that runs, and when.", (6, 8), _TO_DO),
        _kind("text", "Text", "A heading, an explanation, or only some room between other widgets.", (12, 3), _TEXT),
    )
}


def span_of(options: Mapping[str, Any]) -> int:
    """How many seconds a graph or a history shows."""
    seconds = float(options.get("length") or 24) * SECONDS.get(str(options.get("length_unit")), 3600)
    return round(min(SPAN_MOST, max(SPAN_LEAST, seconds)))
