"""Atlas Scientific EZO RTD: the board between a PT1000 probe and the computer."""

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_pt1000",
    "name": "Atlas PT-1000",
    "manufacturer": "Atlas Scientific",
    "description": "Temperature, from a PT1000 or PT100 probe on an EZO RTD board.",
    "guide": [
        "The board comes set to serial (UART), and has to be switched to I2C first: the datasheet says how.",
        "It measures well without a calibration. If you do calibrate it, boiling water is an easy reference, but it "
        "only boils at 100 °C at sea level: about 1 °C less for every 300 m above it.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/EZO_RTD_Datasheet.pdf",
        "manufacturer": "https://www.atlas-scientific.com/temperature/",
    },
    "interfaces": ["i2c"],
    "period": 15,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius", "range": [-126, 1254]}],
    "options": [_atlas.address("0x66")],
    "commands": [
        {
            "id": "calibrate_temp",
            "label": "Calibrate",
            "help": "To one temperature, that the probe has now.",
            "fields": [
                {
                    "id": "calibrate_temp_c",
                    "type": "number",
                    "label": "Temperature",
                    "unit": "°C",
                    "min": -126,
                    "max": 1254,
                    "default": 100,
                    "required": True,
                }
            ],
        },
        _atlas.CLEAR | {"id": "calibrate_temp_clear", "help": "The board goes by the probe's standard values again."},
        _atlas.set_address("0x66"),
    ],
}

# What the board gives without a probe
NO_PROBE = -1023


class AtlasPT1000(_atlas.AtlasInput):
    kind = "RTD"

    def setup(self) -> None:
        super().setup()
        # It can be set to °F or K, and keeps that
        self.board.ask("S,c")

    def measure(self) -> dict[int, float]:
        temperature = self.board.number("R")
        if temperature <= NO_PROBE:
            raise ModuleError("The board finds no probe. Check that it's connected")
        return {0: temperature}

    def calibrate_temp(self, calibrate_temp_c: float) -> str:
        return self.calibrate(f"Cal,{calibrate_temp_c:.2f}")

    def calibrate_temp_clear(self) -> str:
        return self.clear_calibrate()

    def calibration(self) -> str:
        return "Calibrated" if self.board.setting("Cal") == ["1"] else "Not calibrated"
