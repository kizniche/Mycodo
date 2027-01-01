"""Atlas Scientific EZO D.O.: the board between a probe for dissolved oxygen and the computer."""

from typing import ClassVar

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_do",
    "name": "Atlas DO",
    "manufacturer": "Atlas Scientific",
    "description": "The oxygen dissolved in water, from a galvanic probe on an EZO D.O. board.",
    "guide": [
        _atlas.GUIDE,
        "To calibrate the probe, hold it in the air for 30 seconds or longer, until the value stays the same, and "
        "press Calibrate (Air). Only for an accuracy below 1 mg/L, a second point is needed: the probe in a solution "
        "without oxygen, for 30 to 90 seconds, and Calibrate (0 mg/L).",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/DO_EZO_Datasheet.pdf",
        "manufacturer": "https://www.atlas-scientific.com/dissolved-oxygen.html",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [{"channel": 0, "kind": "dissolved_oxygen", "unit": "milligram_per_liter", "range": [0, 100]}],
    "options": [*_atlas.connection("0x61"), *_atlas.compensation("water", "20 °C")],
    "commands": [
        {
            "id": "calibrate_air",
            "label": "Calibrate (Air)",
            "help": "With the probe in the air.",
        },
        {
            "id": "calibrate_0mg",
            "label": "Calibrate (0 mg/L)",
            "help": "With the probe in a solution without oxygen. Only needed for values below 1 mg/L.",
        },
        _atlas.CLEAR,
        _atlas.set_address("0x61"),
    ],
}


class AtlasDO(_atlas.AtlasInput):
    kind = "D.O."
    # The saturation in percent isn't recorded
    gives: ClassVar = {"%": None, "mg": 0}

    def calibrate_air(self) -> str:
        return self.calibrate("Cal")

    def calibrate_0mg(self) -> str:
        return self.calibrate("Cal,0")
