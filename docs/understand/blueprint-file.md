# Writing a Blueprint

A Blueprint is a single Python file that contains one thing, a dictionary called `BLUEPRINT`. Mycodo reads it as data and never runs it, so there's no code in it, no import, and no calculation. This is what makes it safe to open one that a stranger wrote, and it means you don't have to be a programmer to write one.

The easiest way to begin is with a file that already works. Set something up by hand, turn it into a Blueprint with [Save as a Blueprint](blueprints.md#saving-your-own-setup), and change what you'd like to be different. Every Blueprint that comes with Mycodo also shows its file at the bottom of its page.

## An example

This one keeps the air of a room, a tent, or a box from getting too dry:

```python
"""Keeps the air from getting too dry."""

BLUEPRINT = {
    "id": "keep_humid",
    "name": "Keep It Humid",
    "version": "1.0",
    "requires_mycodo": "9.0",
    "description": "Switches a humidifier on when the air gets too dry.",
    "needs": "A sensor that measures humidity, and an output for the humidifier.",
    "questions": [
        {
            "id": "probe",
            "type": "measurement",
            "label": "What measures the humidity",
            "kinds": ["humidity"],
            "required": True,
        },
        {
            "id": "humidifier",
            "type": "channel",
            "label": "What switches the humidifier",
            "types": ["on_off"],
            "required": True,
        },
        {
            "id": "target",
            "type": "measurement_value",
            "of": "probe",
            "label": "Keep it at",
            "default": 60,
            "required": True,
        },
    ],
    "add": [
        {
            "as": "humidistat",
            "function": "bang_bang",
            "name": "Humidistat",
            "about": "Switches the humidifier.",
            "options": {
                "measurement": {"answer": "probe"},
                "setpoint": {"answer": "target"},
                "direction": "raise",
                "raise_output": {"answer": "humidifier"},
                "below": 3,
                "above": 3,
            },
        },
    ],
    "dashboard": {
        "rows": [
            {
                "height": 9,
                "widgets": [
                    {"kind": "gauge", "options": {"measurement": {"answer": "probe"}}},
                    {"kind": "output", "options": {"channel": {"answer": "humidifier"}}},
                ],
            },
            {
                "height": 12,
                "widgets": [
                    {
                        "kind": "graph",
                        "name": "Humidity",
                        "options": {
                            "lines": [
                                {"measurement": {"answer": "probe"}},
                                {"measurement": {"measurement": "humidistat.0"}, "name": "Setpoint"},
                                {"measurement": {"state": "humidifier"}, "name": "Humidifier"},
                            ],
                        },
                    },
                ],
            },
        ],
    },
}
```

Copy it, open **Blueprints**, press **Import a file**, and paste it. If something isn't right, you're told what and where, and nothing is saved until it is.

## About the Blueprint

| Field | What it is |
| --- | --- |
| `id` | Lowercase letters, digits, and `_`. This is what tells one Blueprint from another, so importing a file with the same `id` replaces the one you have, after asking. |
| `name`, `version`, `description` | Needed. The description is shown in the list. |
| `requires_mycodo` | The oldest version of Mycodo it works with. |
| `needs` | What someone should have at hand, in words. |
| `guide` | A list of paragraphs, shown above the questions. |
| `author`, `link` | Who made it, and a web address with more about it. |

## Questions

A question is written just like an option of a module, with an `id`, a `type`, and a `label`, and if you like a `help`, a `default`, and `required`. A question with `show_if` is only asked if another was answered a certain way: `"show_if": {"option": "how", "equals": "pid"}`.

The types that ask for equipment are what makes a Blueprint work with whatever someone owns:

- `measurement` asks what measures something. `kinds` says what it has to measure, such as `["temperature"]`. The list shows what's there already, followed by every Input that could be added for it.
- `channel` asks for a channel of an Output. `types` says what it has to be able to do: `on_off`, `pwm`, or `amount`.
- `measurement_value` asks for a value of the measurement chosen in the question named by `of`. It's typed in the unit the person uses, while the `default` in the file is in the unit the measurement is stored in. Add `"difference": True` if it's a distance between two values, such as "how far off it may be", since 1 °C apart is 1.8 °F and not 33.8 °F.

The others are `text`, `multiline_text`, `integer`, `number`, `boolean`, `select`, `multi_select`, `duration`, `time_of_day`, `date`, and `color`.

There's no type for a pin, an address, or a password. Those differ on every computer, so they're set on the device itself before it's added, and an address in a file is refused.

## What it adds

Each entry of `add` is a device. `as` is what it's called within the file, and `input`, `output`, `function`, or `action` names its module. The IDs of modules, and of their options, are on the pages of the reference.

| Field | What it is |
| --- | --- |
| `name`, `about` | What the device is called, and a line that explains what it's there for. |
| `period` | How often it measures or runs, in seconds. |
| `options` | What its options are set to. Those you leave out keep their defaults. |
| `channels`, `measurements` | What's set for a single channel, by its number: `{0: {"name": "Pump"}}`. |
| `optional` | `False` if the rest makes no sense without it. Otherwise it can be left out. |
| `try` | `False` for an Input that shouldn't be tried before it's added. |
| `if` | Adds it only after a certain answer: `{"answer": "how", "equals": "pid"}`, or `{"answer": "how", "in": ["pid", "both"]}`. |
| `in`, `list` | For an Action, the device it belongs to, and which of its lists. |

Where an option needs a value that isn't known until someone answers, or that comes from something else in the file, write one of these:

| Write | For |
| --- | --- |
| `{"answer": "probe"}` | The answer to a question |
| `{"device": "humidistat"}` | A device of this file |
| `{"channel": "relays.0"}` | A channel of an Output of this file |
| `{"measurement": "humidistat.0"}` | A measurement of a device of this file |
| `{"state": "humidifier"}` | The recording of what an output did. This is for a graph, and names either a question that asks for a channel, or a channel such as `relays.0`. |

## Dashboards

A dashboard is made of `rows`. Each has a `height`, and its widgets share the width between them. A widget that should be wider than the others gets a `width`, such as 3 next to two others of 1. If a widget has nothing to show, because what it's for was left out, the others close the gap.

If you need every widget in one exact spot, leave out `rows` and give the dashboard a list of `widgets`, each with a `place`: its column, its row, its width, and its height, on a grid of 24 columns. If one of them is left out, a widget of the same width above or below it takes its room, or otherwise one of the same height beside it. Rows that are left empty are closed.

On a phone the widgets are one below the other, from left to right and from top to bottom. Where another order is better there, such as each value right after its own gauge, give the widgets a `phone` with a `position`, counted from 1. Those without one follow after them. It can also have a `height` in pixels, and `hidden` leaves the widget out on a phone.

## Parts

For something larger, replace `add` and `dashboard` with `parts`. Each has an `id`, a `name`, its own `questions`, `add`, and `dashboard`, and can be set up without the others. Questions and devices that several parts need go above the parts, where they're asked and added once. `"chosen": False` leaves a part unticked until someone wants it.

## Giving it to others

The file is all there is, so you can send it to a friend or put it anywhere on the web. Read it once more before you do: names you've given to devices and widgets are in it, and they may say more about your home than you'd like. If you change a file that others already use, raise its `version`. It doesn't change what they've set up, but they can see which one they have.
