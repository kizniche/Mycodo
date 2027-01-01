"""Atlas Scientific EZO pH: the board between a pH probe and the computer."""

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_ph",
    "name": "Atlas pH",
    "manufacturer": "Atlas Scientific",
    "description": "The pH of water, from a probe on an EZO pH board.",
    "guide": [
        "The board comes set to serial (UART), and lights up green then. It has to be switched to I2C first, when it "
        "lights up blue: the datasheet says how.",
        "To calibrate the probe, clear the old calibration, and set the temperature of the solutions if it's far from "
        "25 °C. Then put the probe in the solution of the mid point, wait until the pH stays the same, and press "
        "Calibrate Mid. This one is always the first. Rinse the probe, and do the same with the low and the high "
        "point. One point is enough to measure by, two or three are more accurate.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/pH_EZO_Datasheet.pdf",
        "manufacturer": "https://www.atlas-scientific.com/ph/",
    },
    "interfaces": ["i2c"],
    "period": 15,
    "measurements": [{"channel": 0, "kind": "ion_concentration", "unit": "ph", "range": [0, 14]}],
    "options": [
        _atlas.address("0x63"),
        *_atlas.COMPENSATION,
    ],
    "commands": [
        _atlas.SET_TEMPERATURE,
        _atlas.CLEAR,
        {
            "id": "mid_calibrate",
            "label": "Calibrate Mid",
            "help": "Always the first one. It also clears the other two points.",
            "fields": [
                {
                    "id": "mid_point_ph",
                    "type": "number",
                    "label": "Mid Point pH",
                    "min": 0,
                    "max": 14,
                    "default": 7,
                    "required": True,
                }
            ],
        },
        {
            "id": "low_calibrate",
            "label": "Calibrate Low",
            "help": "The second point, with the probe in the solution of the lower pH.",
            "fields": [
                {
                    "id": "low_point_ph",
                    "type": "number",
                    "label": "Low Point pH",
                    "min": 0,
                    "max": 14,
                    "default": 4,
                    "required": True,
                }
            ],
        },
        {
            "id": "high_calibrate",
            "label": "Calibrate High",
            "help": "The third point, with the probe in the solution of the higher pH.",
            "fields": [
                {
                    "id": "high_point_ph",
                    "type": "number",
                    "label": "High Point pH",
                    "min": 0,
                    "max": 14,
                    "default": 10,
                    "required": True,
                }
            ],
        },
        *_atlas.KEEP_CALIBRATION,
        _atlas.set_address("0x63"),
    ],
}


class AtlasPH(_atlas.AtlasInput):
    kind = "pH"

    def measure(self) -> dict[int, float]:
        self.compensate()
        return {0: self.board.number("R")}

    def mid_calibrate(self, mid_point_ph: float) -> str:
        return self.calibrate(f"Cal,mid,{mid_point_ph:.2f}")

    def low_calibrate(self, low_point_ph: float) -> str:
        return self.calibrate(f"Cal,low,{low_point_ph:.2f}")

    def high_calibrate(self, high_point_ph: float) -> str:
        return self.calibrate(f"Cal,high,{high_point_ph:.2f}")

    def calibration(self) -> str:
        says = super().calibration()
        slope = self.board.setting("Slope")
        if len(slope) < 2:
            return says
        offset = f", zero point off by {slope[2]} mV" if len(slope) > 2 else ""
        return f"{says}. Slope compared to an ideal probe: acid {slope[0]} %, base {slope[1]} %{offset}"
