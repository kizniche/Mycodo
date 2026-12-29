"""A TP-Link Kasa power strip or plug with 3 outlets, each one a channel."""

from mycodo.builtin.outputs._kasa import DEPENDENCIES, OPTIONS, KasaOutlets
from mycodo.module import OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "kasa_strip_3",
    "name": "Kasa strip with 3 outlets",
    "manufacturer": "TP-Link",
    "description": "A Kasa power strip or plug with 3 outlets, such as the KP303 or HS303, switched over the "
    "network. Each outlet is a channel.",
    "links": {"manufacturer": "https://www.kasasmart.com/us/products/smart-plugs"},
    "interfaces": ["network"],
    "dependencies": DEPENDENCIES,
    "channels": [
        {"channel": 0, "type": "on_off", "name": "Outlet 1"},
        {"channel": 1, "type": "on_off", "name": "Outlet 2"},
        {"channel": 2, "type": "on_off", "name": "Outlet 3"},
    ],
    "options": OPTIONS,
    "look_every": "status_update",
}


class KasaStrip3(KasaOutlets):
    OUTLETS = 3
