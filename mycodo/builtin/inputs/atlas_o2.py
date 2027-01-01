"""Atlas Scientific EZO O2: a sensor for oxygen in air."""

from typing import ClassVar

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_o2",
    "name": "Atlas O2 (Oxygen Gas)",
    "manufacturer": "Atlas Scientific",
    "description": "The oxygen in air, up to 42 %.",
    "guide": [
        _atlas.GUIDE,
        "It comes calibrated. To calibrate it again, leave it in the gas until the value stays the same, and press "
        "Calibrate (High). Calibrate (Zero) is for a second point, in a gas without oxygen.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/EZO_O2_datasheet.pdf",
        "manufacturer": "https://atlas-scientific.com/probes/oxygen-sensor/",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [{"channel": 0, "kind": "o2", "unit": "ppt", "range": [0, 420]}],
    "options": [
        *_atlas.connection("0x6c"),
        *_atlas.compensation("air", "the one below"),
        {
            "id": "temp_comp_c",
            "type": "number",
            "label": "Temperature Compensation: Manual",
            "unit": "°C",
            "min": -20,
            "max": 50,
            "default": 20,
            "required": True,
            "help": "The temperature of the air, used while there's no measurement of it.",
        },
        _atlas.LED,
    ],
    "commands": [
        _atlas.point(
            "calibrate_high",
            "Calibrate (High)",
            "Outdoor air has 20.95 %.",
            {"id": "o2_high", "label": "High Point O2", "unit": "%", "min": 1, "max": 42, "default": 20.95},
        ),
        {
            "id": "calibrate_zero",
            "label": "Calibrate (Zero)",
            "help": "With the sensor in a gas without oxygen, such as nitrogen.",
        },
        _atlas.CLEAR,
        _atlas.set_address("0x6c"),
    ],
}


class AtlasO2(_atlas.AtlasInput):
    kind = "O2"
    # In parts per thousand, which is the finer of the two
    gives: ClassVar = {"%": None, "PPT": 0}

    def setup(self) -> None:
        super().setup()
        self.board.ask(f"T,{self.options.temp_comp_c:.2f}")

    def calibrate_high(self, o2_high: float) -> str:
        return self.calibrate(f"Cal,{o2_high:.2f}")

    def calibrate_zero(self) -> str:
        return self.calibrate("Cal,0")
