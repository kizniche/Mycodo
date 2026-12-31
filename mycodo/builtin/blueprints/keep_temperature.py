"""Keeps something at a temperature, with whatever measures it and whatever heats or cools it. This file is read as
data, and never run."""

BLUEPRINT = {
    "id": "keep_temperature",
    "name": "Keep a Temperature",
    "version": "1.0",
    "author": "Mycodo",
    "requires_mycodo": "9.0",
    "description": "Holds something at the temperature you want by switching a heater, a cooler, or both: a "
    "terrarium, a fermenter, a germination mat, a fridge. It works with any temperature sensor and any output.",
    "needs": "Something that measures the temperature, and an output for what heats or cools: a relay or a smart plug, "
    "for example. Both can be ones you have in Mycodo already, or be added with it.",
    "guide": [
        "Does it cool with a compressor, such as a fridge? Those don't like to be switched on again right after they "
        "went off. Open the page of that Output once it's added, and set the shortest time off to a few minutes.",
        "The setpoint can be changed at any time on the dashboard. To have it change by itself, make a schedule or a "
        "program under Methods, and choose it on the page of the Function.",
    ],
    "questions": [
        {
            "id": "probe",
            "type": "measurement",
            "label": "What measures the temperature",
            "kinds": ["temperature"],
            "device_kinds": ["input"],
            "required": True,
        },
        {
            "id": "target",
            "type": "measurement_value",
            "of": "probe",
            "label": "Keep it at",
            "default": 21,
            "required": True,
        },
        {
            "id": "direction",
            "type": "select",
            "label": "What it takes",
            "choices": [
                {"value": "raise", "label": "It has to be heated"},
                {"value": "lower", "label": "It has to be cooled"},
                {"value": "both", "label": "Both, at different times"},
            ],
            "default": "raise",
            "required": True,
        },
        {
            "id": "heater",
            "type": "channel",
            "label": "What heats it",
            "types": ["on_off", "pwm"],
            "required": True,
            "show_if": {"option": "direction", "in": ["raise", "both"]},
        },
        {
            "id": "cooler",
            "type": "channel",
            "label": "What cools it",
            "types": ["on_off", "pwm"],
            "required": True,
            "show_if": {"option": "direction", "in": ["lower", "both"]},
        },
        {
            "id": "how",
            "type": "select",
            "label": "How closely",
            "choices": [
                {"value": "thermostat", "label": "Like a thermostat (Bang-Bang Control)"},
                {"value": "pid", "label": "As closely as it can (PID)"},
            ],
            "default": "thermostat",
            "required": True,
            "help": "A thermostat switches on when it's too far off, and off again on the other side. It needs no "
            "tuning, and suits anything that shouldn't be switched often, such as a fridge. A PID works out how much "
            "is needed. It gets closer, but it has to be tuned first.",
        },
        {
            "id": "apart",
            "type": "measurement_value",
            "of": "probe",
            "difference": True,
            "label": "How far off it may be",
            "min": 0,
            "default": 0.5,
            "required": True,
            "show_if": {"option": "how", "equals": "thermostat"},
            "help": "To either side. With 21 and 0.5, a heater goes on below 20.5 and off above 21.5.",
        },
    ],
    "add": [
        {
            "as": "thermostat",
            "function": "bang_bang",
            "name": "Thermostat",
            "about": "Switches what heats or cools it.",
            "optional": False,
            "if": {"answer": "how", "equals": "thermostat"},
            "options": {
                "measurement": {"answer": "probe"},
                "setpoint": {"answer": "target"},
                "direction": {"answer": "direction"},
                "raise_output": {"answer": "heater"},
                "lower_output": {"answer": "cooler"},
                "below": {"answer": "apart"},
                "above": {"answer": "apart"},
            },
        },
        {
            "as": "pid",
            "function": "pid",
            "name": "Temperature PID",
            "about": "Works out how much of what heats or cools it is needed. Tune its gains on its page.",
            "optional": False,
            "if": {"answer": "how", "equals": "pid"},
            "options": {
                "measurement": {"answer": "probe"},
                "setpoint": {"answer": "target"},
                "direction": {"answer": "direction"},
                "raise_output": {"answer": "heater"},
                "lower_output": {"answer": "cooler"},
            },
        },
    ],
    "dashboard": {
        "rows": [
            {
                "height": 10,
                "widgets": [
                    {
                        "kind": "gauge",
                        "name": "Temperature",
                        "width": 2,
                        "options": {"measurement": {"answer": "probe"}},
                    },
                    {"kind": "pid", "name": "Setpoint", "width": 3, "options": {"device": {"device": "thermostat"}}},
                    {"kind": "pid", "name": "Setpoint", "width": 3, "options": {"device": {"device": "pid"}}},
                    {"kind": "output", "name": "Heating", "width": 2, "options": {"channel": {"answer": "heater"}}},
                    {"kind": "output", "name": "Cooling", "width": 2, "options": {"channel": {"answer": "cooler"}}},
                ],
            },
            {
                "height": 13,
                "widgets": [
                    {
                        "kind": "graph",
                        "name": "Temperature and setpoint",
                        "options": {
                            "lines": [
                                {"measurement": {"answer": "probe"}, "name": "Temperature"},
                                {"measurement": {"measurement": "thermostat.0"}, "name": "Setpoint"},
                                {"measurement": {"measurement": "pid.0"}, "name": "Setpoint"},
                                {"measurement": {"state": "heater"}, "name": "Heating", "color": "orange"},
                                {"measurement": {"state": "cooler"}, "name": "Cooling", "color": "blue"},
                            ],
                        },
                    },
                ],
            },
        ],
    },
}
