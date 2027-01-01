"""Atlas Scientific EZO PRS: a pressure sensor."""

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_pressure",
    "name": "Atlas Pressure",
    "manufacturer": "Atlas Scientific",
    "description": "The pressure of water or air, from -14.7 to 65 psi. 0 is the pressure of the air at sea level.",
    "guide": [
        _atlas.GUIDE,
        "It comes calibrated.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/EZO-PRS-Datasheet.pdf",
        "manufacturer": "https://www.atlas-scientific.com/pressure/",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [{"channel": 0, "kind": "pressure", "unit": "psi"}],
    "options": [*_atlas.connection("0x6a"), _atlas.LED],
    "commands": [_atlas.set_address("0x6a")],
}


class AtlasPressure(_atlas.AtlasInput):
    kind = "PRS"

    def setup(self) -> None:
        super().setup()
        # It can be set to another unit, and keeps that
        self.board.ask("U,psi")
