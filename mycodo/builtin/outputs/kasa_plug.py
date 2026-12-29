"""A TP-Link Kasa smart plug, switched over the network."""

from mycodo.builtin.outputs._kasa import DEPENDENCIES, OPTIONS, KasaOutlets
from mycodo.module import OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "kasa_plug",
    "name": "Kasa plug",
    "manufacturer": "TP-Link",
    "description": "A Kasa smart plug with one outlet, such as the KP115, KP125, EP10, HS103 or HS110, "
    "switched over the network.",
    "links": {"manufacturer": "https://www.kasasmart.com/us/products/smart-plugs"},
    "interfaces": ["network"],
    "dependencies": DEPENDENCIES,
    "channels": [{"channel": 0, "type": "on_off"}],
    "options": OPTIONS,
    "look_every": "status_update",
}


class KasaPlug(KasaOutlets):
    OUTLETS = 1
