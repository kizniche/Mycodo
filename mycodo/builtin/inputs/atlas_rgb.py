"""Atlas Scientific EZO RGB: a color sensor."""

from typing import Any

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_rgb",
    "name": "Atlas Color",
    "manufacturer": "Atlas Scientific",
    "description": "The color of an object in front of the sensor, and the light that falls on it.",
    "guide": [
        _atlas.GUIDE,
        "Mount the sensor where it will be used before you calibrate it: in your hand, it gives poor results. Set the "
        "LEDs to the brightness you want, hold something white in front of the object, such as a sheet of paper, and "
        "press Calibrate.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/EZO_RGB_Datasheet.pdf",
        "manufacturer": "https://www.atlas-scientific.com/ezo-rgb/",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "color_red", "unit": "eight_bit_color", "range": [0, 255]},
        {"channel": 1, "kind": "color_green", "unit": "eight_bit_color", "range": [0, 255]},
        {"channel": 2, "kind": "color_blue", "unit": "eight_bit_color", "range": [0, 255]},
        {"channel": 3, "kind": "color_x", "unit": "cie"},
        {"channel": 4, "kind": "color_y", "unit": "cie"},
        {"channel": 5, "kind": "color_luminance", "unit": "cie"},
        {"channel": 6, "kind": "light", "unit": "lux", "range": [0, 65535]},
    ],
    "options": [
        *_atlas.connection("0x70"),
        {
            "id": "led_only_while_reading",
            "type": "boolean",
            "label": "LED Only For Measure",
            "default": True,
            "help": "The LEDs are only on while it measures. Otherwise, they're on all the time.",
        },
        {
            "id": "led_percentage",
            "type": "integer",
            "label": "LED Percentage",
            "unit": "%",
            "min": 0,
            "max": 100,
            "default": 30,
            "required": True,
            "help": "How bright the LEDs are.",
        },
        {
            "id": "gamma_correction",
            "type": "number",
            "label": "Gamma Correction",
            "min": 0.01,
            "max": 4.99,
            "default": 1.0,
            "required": True,
            "help": "Adjusts the color that the sensor sees. 1 is no correction.",
        },
    ],
    "commands": [
        {
            "id": "calibrate",
            "label": "Calibrate",
            "help": "With something white in front of the sensor, at the brightness it will be used with.",
        },
        _atlas.set_address("0x70"),
    ],
}

# What's turned on together, and its channels. In an answer, the colors come first and without a name, and the others
# after a name
TOGETHER: dict[str, tuple[int, ...]] = {"RGB": (0, 1, 2), "LUX": (6,), "CIE": (3, 4, 5)}
NAMES = {"LUX": "LUX", "XYY": "CIE"}


class AtlasColor(_atlas.AtlasInput):
    kind = "RGB"

    def setup(self) -> None:
        super().setup()
        self.turn_on({name: any(one in self.measurements for one in its) for name, its in TOGETHER.items()})
        self.board.ask(f"L,{self.options.led_percentage}{',T' if self.options.led_only_while_reading else ''}")
        self.board.ask(f"G,{self.options.gamma_correction:.2f}")

    def measure(self) -> dict[int, float]:
        if not self.measurements:
            return {}
        answer = self.board.ask("R")
        found: dict[str, list[float]] = {"RGB": []}
        name = "RGB"
        try:
            for part in (part.strip() for part in answer.split(",")):
                if part.upper() in NAMES:
                    name = NAMES[part.upper()]
                    found[name] = []
                else:
                    found[name].append(float(part))
            values = {
                channel: value
                for name, its in found.items()
                if its
                for channel, value in zip(TOGETHER[name], its, strict=True)
            }
        except ValueError:
            raise ModuleError(f"The RGB board answered {answer!r}, which isn't a color") from None
        return {channel: value for channel, value in values.items() if channel in self.measurements}

    def calibrate(self, command: Any = "Cal") -> str:
        self.board.ask("Cal")
        return "Calibrated"
