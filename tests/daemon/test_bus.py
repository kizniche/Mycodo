"""A running module's buses: named by its options, followed when a bus changes its number, and given up at the end."""

import asyncio
import errno
import logging
import sys

import httpx
import pytest

from mycodo.daemon.api import create_app
from mycodo.daemon.context import DeviceContext
from mycodo.daemon.runner import InputRunner
from mycodo.hardware.i2c import identity
from mycodo.measurements import MeasurementWriter
from mycodo.module import I2CError, ModuleError
from mycodo.services import DeviceService
from mycodo.web.daemon import DaemonClient

from ..hardware.test_i2c import a_system, make_system
from ..helpers import eventually

pytestmark = pytest.mark.anyio
linux = pytest.mark.skipif(sys.platform == "win32", reason="The system's buses are links in /sys")

ADAPTER_A = "platform/scb/usb1/1-1/1-1.3/1-1.3:1.0"
ADAPTER_B = "platform/scb/usb1/1-1/1-1.4/1-1.4:1.0"
# What the thermometer on each bus says, in 1/256 of a degree. Two adapters with the same
# sensor on each is the usual reason to have two.
SAYS = {ADAPTER_A: b"\x1f\x00", ADAPTER_B: b"\x20\x00"}

# A module with an I2C option in a list, as one for several sensors behind a multiplexer would have
MANY_THERMOMETERS = """
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "thermometers",
    "name": "Thermometers",
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    "options": [
        {"id": "sensors", "type": "group_list", "label": "Sensors", "options": [
            {"id": "i2c", "type": "i2c", "addresses": ["0x48"], "required": True},
        ]},
    ],
}


class Thermometers(Input):
    def measure(self):
        return {}
"""


@pytest.fixture
def start(database, registry, store, tmp_path):
    """Starts a thermometer device on a system whose buses are stand-ins. Returns its runner."""
    system = make_system(tmp_path) if sys.platform != "win32" else a_system(tmp_path)
    service = DeviceService(database, registry, sys=system.sys)
    plain_open = system.open

    def open_bus(number):
        bus = plain_open(number)
        answer = SAYS.get(identity(number, system.sys), b"\x15\x80")
        record = bus.transfer
        bus.transfer = lambda address, write, read: (record(address, write, read), answer[:read])[1]
        return bus

    system.open = open_bus
    runners = []

    def start(device=None, bus=3):
        if device is None:
            device = service.add("input", "thermometer", options={"i2c": {"bus": bus, "address": "0x48"}})
        module = registry.get("input", "thermometer")
        context = DeviceContext(
            service.get(device.id, secrets=True),
            module,
            database,
            MeasurementWriter(store, interval=0.02),
            store,
            registry.units,
            asyncio.get_running_loop(),
            buses=system,
        )
        runner = InputRunner(module, context)
        runner.context, runner.cls, runner.system, runner.service = context, module.cls, system, service
        runners.append(runner)
        return runner

    yield start
    for runner in runners:
        runner.context.stop()
        runner._calls._thread.shutdown(wait=False)


async def test_a_module_reads_its_sensor_through_the_bus_its_option_names(start):
    runner = start(bus=3)
    assert await runner.measure_now() == {0: 21.5}
    (bus,) = runner.system.opened
    assert bus.number == 3 and bus.transfers == [(0x48, b"\x00", 2)]
    assert runner.cls.calls == ["setup on bus 3"]
    # Opened for the transfer and closed again: nothing is held between two measurements
    assert bus.closed
    assert await runner.measure_now() == {0: 21.5} and len(runner.system.opened) == 2
    # Once the device has stopped, a handle its module kept can't be used
    sensor = await asyncio.to_thread(runner.context.bus.i2c)
    await runner.stop()
    with pytest.raises(I2CError, match="The device has stopped"):
        await asyncio.to_thread(sensor.read, 1)


async def test_a_bus_is_for_a_plain_method(start):
    runner = start()
    with pytest.raises(ModuleError, match=r"self.bus.i2c\(\) is for a plain def method"):
        runner.context.bus.i2c()
    # Also with a handle that was taken where it's allowed
    sensor = await asyncio.to_thread(runner.context.bus.i2c)
    with pytest.raises(ModuleError, match="An I2C device is for a plain def method"):
        sensor.read(1)
    assert await asyncio.to_thread(sensor.read, 2) == b"\x15\x80"


def swap(system, one, other):
    """Two buses come back with each other's numbers, as USB adapters can after a restart."""
    links = system.sys / "bus/i2c/devices"
    folders = {}
    for number in (one, other):
        folders[number] = (links / f"i2c-{number}").resolve()
        (links / f"i2c-{number}").unlink()
    for number, new in ((one, other), (other, one)):
        moved = folders[number].rename(folders[number].with_name(f"i2c-{new}.moved"))
        folders[number] = moved
    for number, new in ((one, other), (other, one)):
        final = folders[number].rename(folders[number].with_name(f"i2c-{new}"))
        (links / f"i2c-{new}").symlink_to(final)


@linux
async def test_what_a_bus_is_goes_into_the_option_when_its_saved(start):
    runner = start(bus=11)
    assert runner.service.get(runner.device.id).options["i2c"] == {"bus": 11, "address": "0x48", "path": ADAPTER_A}
    # A bus on the board has its place too, and a bus that isn't there has none
    on_board = runner.service.add("input", "thermometer", options={"i2c": {"bus": 1, "address": "0x48"}})
    assert on_board.options["i2c"]["path"] == "platform/soc/fe804000.i2c"
    missing = runner.service.add("input", "thermometer", options={"i2c": {"bus": 7, "address": "0x48"}})
    assert missing.options["i2c"]["path"] is None


@linux
async def test_a_bus_that_comes_back_with_another_number_is_followed_also_after_a_save(start, caplog):
    runner = start(bus=11)
    assert await runner.measure_now() == {0: 31.0}
    await runner.stop()
    swap(runner.system, 11, 12)
    again = start(runner.device)
    with caplog.at_level(logging.WARNING, logger="mycodo.device"):
        assert await again.measure_now() == {0: 31.0}
    assert again.cls.calls[-1] == "setup on bus 12"
    assert f"I2C bus 11 has the number 12 now ({ADAPTER_A}): using it" in caplog.text
    await again.stop()

    # Saving the device for something else doesn't change which bus it reads: not a new name...
    service = runner.service
    renamed = service.update(runner.device.id, name="Thermometer in the tent")
    assert await start(renamed).measure_now() == {0: 31.0}
    # ...and not its options sent again as they were, with or without what the bus is
    for sent in ({"bus": 11, "address": "0x48"}, {"bus": 11, "address": "0x48", "path": ADAPTER_A}):
        saved = service.update(runner.device.id, options={"i2c": sent})
        assert saved.options["i2c"]["path"] == ADAPTER_A
        assert await start(saved).measure_now() == {0: 31.0}
    # Choosing the other bus is saying so: its number as it is now, or the bus by what it is
    other = service.update(runner.device.id, options={"i2c": {"bus": 11, "address": "0x48", "path": ADAPTER_B}})
    assert await start(other).measure_now() == {0: 32.0}
    by_number = service.update(runner.device.id, options={"i2c": {"bus": 12, "address": "0x48"}})
    assert by_number.options["i2c"]["path"] == ADAPTER_A
    assert await start(by_number).measure_now() == {0: 31.0}


@linux
async def test_adapters_that_swap_while_the_device_runs_dont_swap_its_sensor(start, caplog):
    runner = start(bus=11)
    assert await runner.measure_now() == {0: 31.0}
    # Both adapters go and come back the other way round, with the device running
    swap(runner.system, 11, 12)
    with caplog.at_level(logging.WARNING, logger="mycodo.device"):
        assert await runner.measure_now() == {0: 31.0}
        assert await runner.measure_now() == {0: 31.0}
    assert caplog.text.count(f"I2C bus 11 has the number 12 now ({ADAPTER_A}): using it") == 1
    assert runner.status.state == "running" and runner.status.errors == 0
    # Only the other adapter is left, under the device's old number: that's an error, not a value
    links = runner.system.sys / "bus/i2c/devices"
    (links / "i2c-12").unlink()
    with pytest.raises(I2CError, match="I2C bus 11 isn't the bus this device was set up on any more"):
        await runner.measure_now()
    assert runner.status.state == "error"
    await runner.stop()


@linux
async def test_an_i2c_option_in_a_list_keeps_its_bus_too(start, registry, write_module):
    registry.add_file(write_module(MANY_THERMOMETERS, "thermometers.py"), "builtin")
    runner = start(bus=3)
    service, system = runner.service, runner.system
    sensors = [{"i2c": {"bus": 11, "address": "0x48"}}, {"i2c": {"bus": 12, "address": "0x48"}}]

    def paths(device):
        return [item["i2c"]["path"] for item in device.options["sensors"]]

    # One device for each thing that's done to it below, all set up before the adapters swap
    devices = [service.add("input", "thermometers", options={"sensors": sensors}) for _ in range(6)]
    assert all(paths(device) == [ADAPTER_A, ADAPTER_B] for device in devices)
    with_paths = devices[0].options["sensors"]
    swap(system, 11, 12)

    def saved(device, items):
        return paths(service.update(device.id, options={"sensors": items}))

    # The options sent back as they were, with and without what each bus is: each item keeps its adapter
    assert saved(devices[0], with_paths) == [ADAPTER_A, ADAPTER_B]
    assert saved(devices[1], sensors) == [ADAPTER_A, ADAPTER_B]
    # The first item taken out: the one that moves up is still the same sensor on the same adapter
    assert saved(devices[2], [with_paths[1]]) == [ADAPTER_B]
    assert saved(devices[3], [sensors[1]]) == [ADAPTER_B]
    # And put in the other order
    assert saved(devices[4], list(reversed(with_paths))) == [ADAPTER_B, ADAPTER_A]
    # An item that names another number means that number as it is now
    other = [sensors[0], {"i2c": {"bus": 3, "address": "0x48"}}]
    assert saved(devices[5], other) == [ADAPTER_A, "platform/300000002.i2c"]
    # An item with no saved one to match is a new one, whatever it says its bus is: bus 11 is
    # the other adapter now, and that's what it gets
    assert saved(devices[3], [sensors[1], {"i2c": {"bus": 11, "address": "0x48", "path": ADAPTER_A}}]) == [
        ADAPTER_B,
        ADAPTER_B,
    ]


@linux
async def test_a_bus_that_is_gone_or_is_another_one_now_is_said(start):
    runner = start(bus=11)
    await runner.measure_now()
    await runner.stop()
    links = runner.system.sys / "bus/i2c/devices"
    (links / "i2c-11").unlink()
    before = len(runner.system.opened)
    gone = start(runner.device)
    with pytest.raises(I2CError) as error:
        await gone.measure_now()
    assert str(error.value) == (
        f"The I2C bus this device was set up on isn't there: it was bus 11 ({ADAPTER_A}). "
        "Its buses: 0, 1, 3, 10, 12, 22"
    )
    assert gone.status.state == "error" and len(runner.system.opened) == before

    # The number now belongs to another bus: the device isn't read from wherever that leads
    (links / "i2c-11").symlink_to((links / "i2c-3").resolve())
    other = start(runner.device)
    with pytest.raises(I2CError, match="I2C bus 11 isn't the bus this device was set up on any more") as error:
        await other.measure_now()
    assert "save its options again" in str(error.value) and len(runner.system.opened) == before
    # Its options saved again: the bus that was meant is nowhere, so the number means what it means now
    saved = runner.service.update(runner.device.id, options={"i2c": {"bus": 11, "address": "0x48"}})
    assert saved.options["i2c"]["path"] == "platform/300000002.i2c"
    assert await start(saved).measure_now() == {0: 21.5}


class OneBus:
    """A bus with a thermometer at 0x48 and something else at 0x76. ``there`` is what answers."""

    def __init__(self):
        self.there, self.asked = {0x48, 0x76}, []

    def transfer(self, address, write, read):
        if not write:
            self.asked.append(address)
        if address not in self.there:
            raise OSError(errno.ENXIO, "No such device or address")
        return bytes(read)

    def close(self):
        pass


async def test_a_sensor_thats_being_read_isnt_asked_whether_its_there(daemon, devices, tmp_path):
    wired = OneBus()
    daemon.buses.sys, daemon.buses.open = tmp_path / "sys", lambda bus: wired
    added = devices.add("input", "thermometer", options={"i2c": {"bus": 1, "address": "0x48"}})
    device = devices.update(added.id, enabled=True, period=0.1)
    await daemon.start()
    line = DaemonClient(tmp_path / "unused.sock")
    line._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://daemon")
    await eventually(lambda: daemon.status_of(device.id) and daemon.status_of(device.id).state == "running")
    # Reading: a sensor may be measuring between its command and its read, and isn't disturbed
    said = await line.bus(1)
    assert (said["bus"], said["found"], said["in_use"]) == (1, ["0x76"], {"0x48": [device.id]})
    assert 0x48 not in wired.asked
    # On another bus nothing of ours is in the way
    assert (await line.bus(2))["in_use"] == {}
    # In error: whether it answers is what one wants to know, and there's no read to disturb
    wired.there = {0x76}
    await eventually(lambda: daemon.status_of(device.id).state == "error")
    wired.asked.clear()
    said = await line.bus(1)
    assert (said["found"], said["in_use"]) == (["0x76"], {}) and 0x48 in wired.asked
    await line._client.aclose()
