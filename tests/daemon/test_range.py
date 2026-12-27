"""A value the sensor can't have measured is a failed read: said, counted, and not stored."""

import pytest

from ..helpers import eventually
from .test_daemon import FAR_AHEAD, LONG_AGO

pytestmark = pytest.mark.anyio

WEATHER = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "weather",
    "name": "Weather",
    "period": 0.05,
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "fahrenheit", "name": "Air", "range": [-40, 257]},
        {"channel": 1, "kind": "humidity", "unit": "percent", "range": [0, None]},
    ],
}


class Weather(Input):
    calls = []
    values = {0: 212.0, 1: 40.0}

    def setup(self):
        Weather.calls.append("setup")

    def measure(self):
        return dict(Weather.values)
"""

# The same, by itself as values come
STATION = (
    WEATHER.replace('"period": 0.05,', '"listens": True,')
    .replace('"weather"', '"station"')
    .replace("Weather", "Station")
    .replace(
        "    def measure(self):\n        return dict(Station.values)\n",
        "    def listen(self):\n        while not self.stopping:\n            self.store(dict(Station.values))\n"
        "            self.sleep(0.02)\n",
    )
)


async def stored(daemon, device, channel):
    await daemon.writer.flush()
    return {point.value for point in await daemon.store.range(device.measurements[channel].id, LONG_AGO, FAR_AHEAD)}


async def test_a_value_out_of_range_is_a_failed_read(daemon, devices, registry, write_module):
    weather = registry.add_file(write_module(WEATHER, "weather.py"), "builtin").cls
    device = devices.update(devices.add("input", "weather").id, enabled=True)
    assert [one.range for one in device.measurements] == [(-40, 257), (0, None)]
    await daemon.start()
    await eventually(lambda: daemon.status_of(device.id) and daemon.status_of(device.id).state == "running")
    # In the unit the sensor reports, whatever it's stored in; the other value is right and is stored
    weather.values = {0: 1880.6, 1: 41.0}
    await eventually(lambda: daemon.status_of(device.id).state == "error")
    said = "Air: 1880.6 °F isn't a value it can have (-40 to 257 °F), so it isn't stored"
    assert daemon.status_of(device.id).message.startswith(said)
    assert daemon.status_of(device.id).last_values == {1: 41.0}
    # It counts as failing: after a few in a row the sensor is set up again
    await eventually(lambda: weather.calls.count("setup") >= 2)
    weather.values = {0: 32.0, 1: -3.0}
    await eventually(
        lambda: "Humidity: -3 % isn't a value it can have (0 % at least)" in daemon.status_of(device.id).message
    )
    # The ends of the range are in it
    weather.values = {0: 257.0, 1: 0.0}
    await eventually(lambda: daemon.status_of(device.id).state == "running")
    await eventually(lambda: daemon.status_of(device.id).last_values == {0: 257.0, 1: 0.0})
    assert await stored(daemon, device, 0) == {100.0, 0.0, 125.0}
    assert await stored(daemon, device, 1) == {40.0, 41.0, 0.0}


async def test_a_listening_input_goes_on_after_a_value_out_of_range(daemon, devices, registry, write_module):
    station = registry.add_file(write_module(STATION, "station.py"), "builtin").cls
    device = devices.update(devices.add("input", "station").id, enabled=True)
    await daemon.start()
    await eventually(lambda: daemon.status_of(device.id) and daemon.status_of(device.id).state == "running")
    station.values = {0: 1880.6, 1: 41.0}
    await eventually(lambda: daemon.status_of(device.id).state == "error")
    assert daemon.status_of(device.id).message.startswith("Air: 1880.6 °F isn't a value it can have")
    # The other channel's values don't say this one is right again: its own does
    station.values = {1: 42.0}
    await eventually(lambda: daemon.writer.latest(device.measurements[1].id).value == 42.0)
    assert daemon.status_of(device.id).state == "error"
    station.values = {0: 212.0}
    await eventually(lambda: daemon.status_of(device.id).state == "running")
    # It was never started again for it
    assert station.calls == ["setup"]
    assert await stored(daemon, device, 0) == {100.0}
