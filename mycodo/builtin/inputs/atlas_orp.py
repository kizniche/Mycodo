"""Atlas Scientific EZO ORP: the board between an ORP probe and the computer."""

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_orp",
    "name": "Atlas ORP",
    "manufacturer": "Atlas Scientific",
    "description": "The oxidation reduction potential (ORP) of water, from a probe on an EZO ORP board.",
    "guide": [
        _atlas.GUIDE,
        "To calibrate the probe, put it in a solution whose ORP you know, wait until the value stays the same, and "
        "press Calibrate. One point is all it takes.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/ORP_EZO_Datasheet.pdf",
        "manufacturer": "https://www.atlas-scientific.com/orp/",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "oxidation_reduction_potential", "unit": "millivolt", "range": [-2040, 2040]}
    ],
    "options": _atlas.connection("0x62"),
    "commands": [
        _atlas.point(
            "calibrate_mv",
            "Calibrate",
            "With the probe in the solution.",
            {
                "id": "solution_mv",
                "label": "Calibration Solution",
                "unit": "mV",
                "min": -2040,
                "max": 2040,
                "default": 225,
            },
        ),
        _atlas.CLEAR,
        _atlas.set_address("0x62"),
    ],
}


class AtlasORP(_atlas.AtlasInput):
    kind = "ORP"

    def calibrate_mv(self, solution_mv: float) -> str:
        return self.calibrate(f"Cal,{solution_mv:.10g}")

    def calibration(self) -> str:
        return "Calibrated" if self.board.setting("Cal") == ["1"] else "Not calibrated"
