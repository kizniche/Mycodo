"""Atlas Scientific EZO HUM: a sensor for the humidity and temperature of air."""

from typing import ClassVar

from mycodo.builtin.inputs import _atlas
from mycodo.module import InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "atlas_humidity",
    "name": "Atlas Humidity",
    "manufacturer": "Atlas Scientific",
    "description": "The humidity and temperature of air, and the dew point.",
    "guide": [
        _atlas.GUIDE,
        "It comes calibrated, and can't be calibrated by yourself.",
    ],
    "links": {
        "datasheet": "https://files.atlas-scientific.com/EZO-HUM-Datasheet.pdf",
        "manufacturer": "https://atlas-scientific.com/probes/humidity-sensor/",
    },
    "interfaces": _atlas.INTERFACES,
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "celsius"},
        {"channel": 1, "kind": "humidity", "unit": "percent", "range": [0, 100]},
        {"channel": 2, "kind": "dewpoint", "unit": "celsius"},
    ],
    "options": [*_atlas.connection("0x6f"), _atlas.LED],
    "commands": [_atlas.set_address("0x6f")],
}


class AtlasHumidity(_atlas.AtlasInput):
    kind = "HUM"
    gives: ClassVar = {"HUM": 1, "T": 0, "Dew": 2}
