"""Atlas Scientific EZO EC: the board between a conductivity probe and the computer."""

from typing import Any, ClassVar

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule


def _point(command: str, label: str, says: str, default: int) -> Any:
    """A command that calibrates to a solution."""
    return {
        "id": f"{command}_calibrate",
        "label": f"Calibrate {label}",
        "help": says,
        "fields": [
            {
                "id": f"{command}_point_ec",
                "type": "number",
                "label": f"{label} EC",
                "unit": "µS/cm",
                "min": 0,
                "default": default,
                "required": True,
            }
        ],
    }


MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_ec",
    "name": "Atlas EC",
    "manufacturer": "Atlas Scientific",
    "description": "The electrical conductivity of water, from a probe on an EZO EC board, and what the board works "
    "out from it: dissolved solids, salinity and specific gravity.",
    "guide": [
        _atlas.GUIDE,
        "To calibrate the probe, clear the old calibration, and press Calibrate Dry with the probe dry and in the air. "
        "Then use one solution with Calibrate Single Point, or two with Calibrate Low Point and Calibrate High Point. "
        "Leave the probe in each for a minute or two, until the value stays the same. If the solutions are more than "
        "2 °C from 25 °C, set their temperature before all of this, and don't change it in between.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/EC_EZO_Datasheet.pdf",
        "manufacturer": "https://www.atlas-scientific.com/conductivity/",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "electrical_conductivity", "unit": "microsiemens_per_centimeter"},
        {"channel": 1, "kind": "total_dissolved_solids", "unit": "ppm"},
        {"channel": 2, "kind": "salinity", "unit": "ppt"},
        {"channel": 3, "kind": "specific_gravity", "unit": "none", "help": "Of sea water only, says the datasheet."},
    ],
    "options": [*_atlas.connection("0x64"), *_atlas.COMPENSATION],
    "commands": [
        _atlas.SET_TEMPERATURE,
        _atlas.CLEAR,
        {
            "id": "dry_calibrate",
            "label": "Calibrate Dry",
            "help": "Always the first one, with the probe dry and in the air.",
        },
        _point("single", "Single Point", "With one solution only: this is the second and last step.", 84),
        _point("low", "Low Point", "With two solutions: the one of the lower conductivity comes first.", 12880),
        _point("high", "High Point", "With two solutions: the one of the higher conductivity comes last.", 80000),
        _atlas.set_address("0x64"),
    ],
}


class AtlasEC(_atlas.AtlasInput):
    kind = "EC"
    gives: ClassVar = {"EC": 0, "TDS": 1, "S": 2, "SG": 3}

    def dry_calibrate(self) -> str:
        return self.calibrate("Cal,dry")

    def single_calibrate(self, single_point_ec: float) -> str:
        return self.calibrate(f"Cal,{single_point_ec:.10g}")

    def low_calibrate(self, low_point_ec: float) -> str:
        return self.calibrate(f"Cal,low,{low_point_ec:.10g}")

    def high_calibrate(self, high_point_ec: float) -> str:
        return self.calibrate(f"Cal,high,{high_point_ec:.10g}")
