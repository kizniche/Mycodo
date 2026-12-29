"""A TP-Link Kasa power strip or plug with 2 outlets, each one a channel."""

from mycodo.builtin.outputs._kasa import DEPENDENCIES, OPTIONS, KasaOutlets
from mycodo.module import OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "kasa_strip_2",
    "name": "Kasa strip with 2 outlets",
    "manufacturer": "TP-Link",
    "description": "A Kasa power strip or plug with 2 outlets, such as the KP400, EP40 or HS107, switched over the "
    "network. Each outlet is a channel.",
    "links": {"manufacturer": "https://www.kasasmart.com/us/products/smart-plugs"},
    "interfaces": ["network"],
    "dependencies": DEPENDENCIES,
    "channels": [
        {"channel": 0, "type": "on_off", "name": "Outlet 1"},
        {"channel": 1, "type": "on_off", "name": "Outlet 2"},
    ],
    "options": OPTIONS,
    "look_every": "status_update",
}


class KasaStrip2(KasaOutlets):
    OUTLETS = 2
