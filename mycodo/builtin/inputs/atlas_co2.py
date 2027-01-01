"""Atlas Scientific EZO CO2: a sensor for carbon dioxide in air."""

import time

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_co2",
    "name": "Atlas CO2 (Carbon Dioxide Gas)",
    "manufacturer": "Atlas Scientific",
    "description": "The carbon dioxide in air, up to 10,000 ppm.",
    "guide": [
        _atlas.GUIDE,
        "It comes calibrated. A calibration of your own is used instead, until you clear it.",
        "It gives values 10 seconds after it got power, and accurate ones after about 5 minutes.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/EZO_CO2_Datasheet.pdf",
        "manufacturer": "https://atlas-scientific.com/co2/",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [{"channel": 0, "kind": "co2", "unit": "ppm", "range": [0, 10000]}],
    "options": _atlas.connection("0x69"),
    "commands": [
        _atlas.point(
            "calibrate_high",
            "Calibrate (High)",
            "With the sensor in a gas with 3,000 to 5,000 ppm, once the value stays the same.",
            {"id": "co2_high", "label": "High Point CO2", "unit": "ppm", "min": 3000, "max": 5000, "default": 3000},
        ),
        {
            "id": "calibrate_zero",
            "label": "Calibrate (Zero)",
            "help": "With the sensor in a gas without CO2, such as nitrogen, once the value stays the same.",
        },
        _atlas.CLEAR | {"help": "The factory's calibration is used again."},
        _atlas.set_address("0x69"),
    ],
}

# Seconds after it got power in which it has no value
WARM_UP = 10


class AtlasCO2(_atlas.AtlasInput):
    kind = "CO2"

    def setup(self) -> None:
        super().setup()
        # The temperature inside the sensor, which would come as a second value
        self.board.ask("O,t,0")

    def values(self, count: int) -> list[float]:
        if self.board.ask("R").lower() == _atlas.WARMING_UP:
            time.sleep(WARM_UP)
        return super().values(count)

    def calibrate_high(self, co2_high: float) -> str:
        return self.calibrate(f"Cal,{co2_high:.0f}")

    def calibrate_zero(self) -> str:
        return self.calibrate("Cal,0")

    def calibration(self) -> str:
        return _atlas.factory_or_own(self.board.setting("Cal"))
