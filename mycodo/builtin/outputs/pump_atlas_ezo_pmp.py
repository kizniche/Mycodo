"""Atlas Scientific EZO-PMP: a peristaltic pump that gives a volume."""

import math

from mycodo.builtin.inputs import _atlas
from mycodo.module import ModuleError, Output, OutputModule

# What the pump can do, in mL and mL per minute
LEAST, FASTEST = 0.5, 105

MODULE: OutputModule = {
    "kind": "output",
    "id": "pump_atlas_ezo_pmp",
    "name": "Peristaltic Pump: Atlas Scientific",
    "manufacturer": "Atlas Scientific",
    "description": "Gives a volume of a liquid in mL, such as a dose of nutrients or acid. It can also be turned on "
    "for a time.",
    "guide": [
        _atlas.GUIDE,
        "The amount is in mL, from 0.5 up. With a negative amount, the pump turns the other way.",
        "For exact volumes, calibrate it. Pump until there's no air in the tube, clear the old calibration, and press "
        "Dispense Amount. Measure what came out, enter it in Actual Volume Dispensed, and press Calibrate to Dispensed "
        "Amount.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/EZO_PMP_Datasheet.pdf",
        "manufacturer": "https://atlas-scientific.com/peristaltic/",
    },
    "interfaces": _atlas.INTERFACES,
    "channels": [{"channel": 0, "type": "amount", "name": "Volume"}],
    "options": [
        *_atlas.connection("0x67"),
        {
            "id": "flow_mode",
            "type": "select",
            "label": "Flow Rate Method",
            "choices": [
                {"value": "fastest_flow_rate", "label": "Fastest Flow Rate"},
                {"value": "specify_flow_rate", "label": "Specify Flow Rate"},
            ],
            "default": "fastest_flow_rate",
            "required": True,
            "help": "How fast it gives a volume. When it's turned on without a volume, it always runs at its fastest.",
        },
        {
            "id": "flow_rate",
            "type": "number",
            "label": "Desired Flow Rate",
            "unit": "mL/min",
            "min": LEAST,
            "max": FASTEST,
            "default": 10,
            "required": True,
            "show_if": {"option": "flow_mode", "equals": "specify_flow_rate"},
        },
    ],
    "commands": [
        _atlas.CLEAR | {"help": "The pump forgets its calibration. Do this before a new one."},
        _atlas.point(
            "dispense_ml",
            "Dispense Amount",
            "Gives a volume, to measure what really comes out.",
            {"id": "dispense_volume_ml", "label": "Volume to Dispense", "unit": "mL", "min": LEAST, "default": 10},
        ),
        _atlas.point(
            "calibrate_ml",
            "Calibrate to Dispensed Amount",
            "After Dispense Amount, with what you measured.",
            {"id": "calibrate_volume_ml", "label": "Actual Volume Dispensed", "unit": "mL", "min": 0.01, "default": 10},
        ),
        _atlas.set_address("0x67"),
    ],
}

CALIBRATED = {"1": "Calibrated for a volume", "2": "Calibrated for a volume over a time", "3": "Calibrated for both"}


class AtlasPump(_atlas.AtlasDevice, Output):
    kind = "PMP"

    def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        if state == "off" or amount == 0:
            self.board.ask(_atlas.STOP)
        elif amount is None:
            # Until Mycodo turns it off, when its time is over
            self.board.ask("D,*")
        else:
            self._give(amount)

    def get(self, channel: int) -> float | bool | None:
        # ?D,10.00,1: what it was given last, and whether it's still at it
        says = self.board.setting("D")
        if len(says) < 2:
            return None
        if says[-1] != "1":
            return False
        try:
            volume = float(says[0])
        except ValueError:
            # ?D,*,1: it runs without an end
            return True
        return volume if math.isfinite(volume) else True

    def _give(self, volume: float) -> None:
        if abs(volume) < LEAST:
            raise ModuleError(f"The pump can't give less than {LEAST} mL, and was asked for {volume:g}")
        over = ""
        if self.options.flow_mode == "specify_flow_rate":
            # In minutes
            over = f",{max(abs(volume) / self.options.flow_rate, 0.01):.2f}"
        self.board.ask(f"D,{volume:.2f}{over}")

    def dispense_ml(self, dispense_volume_ml: float) -> str:
        self._give(dispense_volume_ml)
        return f"It gives {dispense_volume_ml:g} mL. Measure it, and enter the volume below"

    def calibrate_ml(self, calibrate_volume_ml: float) -> str:
        return self.calibrate(f"Cal,{calibrate_volume_ml:.2f}")

    def calibration(self) -> str:
        points = self.board.setting("Cal")
        return CALIBRATED.get(points[0] if points else "", "Not calibrated")
