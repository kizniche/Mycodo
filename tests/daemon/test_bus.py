"""A running module's buses: opened from its options, followed when a bus changes its number, closed at the end."""

import asyncio
import logging
import sys

import pytest

from mycodo.daemon.context import DeviceContext
from mycodo.daemon.runner import InputRunner
from mycodo.measurements import MeasurementWriter
from mycodo.module import I2CError, ModuleError

from ..hardware.test_i2c import Transport, make_system

pytestmark = pytest.mark.anyio
linux = pytest.mark.skipif(sys.platform == "win32", reason="The system's buses are links in /sys")


class Thermometer(Transport):
    """A sensor that says 21.5 degrees in its register 0."""

    def transfer(self, address, write, read):
        super().transfer(address, write, read)
        return b"\x15\x80"[:read]


@pytest.fixture
def start(database, registry, devices, store, tmp_path, monkeypatch):
    """Starts a thermometer device on a system whose buses are stand-ins. Returns its runner."""
    system = make_system(tmp_path) if sys.platform != "win32" else None
    runners = []

    def start(device=None, bus=3):
        from mycodo.hardware.i2c import Buses

        buses = system or Buses(sys=tmp_path / "sys", dev=tmp_path / "dev")
        opened = []

        def open_bus(number):
            opened.append(Thermometer())
            opened[-1].number = number
            return opened[-1]

        monkeypatch.setattr(buses, "open", open_bus)
        if device is None:
            device = devices.add("input", "thermometer", options={"i2c": {"bus": bus, "address": "0x48"}})
        module = registry.get("input", "thermometer")
        context = DeviceContext(
            devices.get(device.id, secrets=True),
            module,
            database,
            MeasurementWriter(store, interval=0.02),
            store,
            registry.units,
            asyncio.get_running_loop(),
            buses=buses,
        )
        runner = InputRunner(module, context)
        runner.context, runner.opened, runner.cls, runner.system = context, opened, module.cls, buses
        runners.append(runner)
        return runner

    yield start
    for runner in runners:
        runner.context.stop()
        runner._executor.shutdown(wait=False)


async def test_a_module_reads_its_sensor_through_the_bus_its_option_names(start):
    runner = start(bus=3)
    assert await runner.measure_now() == {0: 21.5}
    (transport,) = runner.opened
    assert transport.number == 3 and transport.transfers == [(0x48, b"\x00", 2)]
    assert runner.cls.calls == ["setup on bus 3"]
    # Opened once, and closed when the device has stopped
    assert await runner.measure_now() == {0: 21.5} and len(runner.opened) == 1
    assert not transport.closed
    await runner.stop()
    assert transport.closed


async def test_a_bus_is_for_a_plain_method_and_mycodos_own_notes_arent_the_modules(start):
    runner = start()
    with pytest.raises(ModuleError, match=r"self.bus.i2c\(\) is for a plain def method"):
        runner.context.bus.i2c()
    await runner.measure_now()
    # What Mycodo remembers about the device's bus is kept apart from what its module saves
    assert dict(runner.context.state) == {}
    with pytest.raises(ModuleError, match="Names that start with _mycodo. are Mycodo's own"):
        runner.context.state["_mycodo.i2c-3"] = "mine"
    runner.context.state["calibration"] = 1.5
    assert dict(start(runner.device).context.state) == {"calibration": 1.5}


def renumber(system, old, new):
    """The bus that had one number comes back with another, as a USB adapter can after a restart."""
    links = system.sys / "bus/i2c/devices"
    folder = (links / f"i2c-{old}").resolve()
    (links / f"i2c-{old}").unlink()
    moved = folder.rename(folder.with_name(f"i2c-{new}"))
    (links / f"i2c-{new}").symlink_to(moved)


@linux
async def test_a_bus_that_comes_back_with_another_number_is_followed(start, caplog):
    runner = start(bus=11)
    assert await runner.measure_now() == {0: 21.5}
    await runner.stop()
    renumber(runner.system, 11, 12)
    again = start(runner.device)
    with caplog.at_level(logging.WARNING, logger="mycodo.device"):
        assert await again.measure_now() == {0: 21.5}
    assert again.opened[0].number == 12 and again.cls.calls[-1] == "setup on bus 12"
    assert "I2C bus 11 has the number 12 now (platform/scb/usb1/1-1/1-1.3/1-1.3:1.0): using it" in caplog.text
    await again.stop()


@linux
async def test_a_bus_that_is_gone_or_is_another_one_now_is_said(start, devices):
    runner = start(bus=11)
    await runner.measure_now()
    await runner.stop()
    links = runner.system.sys / "bus/i2c/devices"
    (links / "i2c-11").unlink()
    gone = start(runner.device)
    with pytest.raises(I2CError) as error:
        await gone.measure_now()
    assert str(error.value) == (
        "The I2C bus this device was set up on isn't there: it was bus 11 "
        "(platform/scb/usb1/1-1/1-1.3/1-1.3:1.0). Its buses: 0, 1, 3, 10, 22"
    )
    assert gone.status.state == "error" and gone.opened == []

    # The number now belongs to another bus: the device isn't read from wherever that leads
    (links / "i2c-11").symlink_to((links / "i2c-3").resolve())
    other = start(runner.device)
    with pytest.raises(I2CError, match="I2C bus 11 isn't the bus this device was set up on any more") as error:
        await other.measure_now()
    assert "save its options again" in str(error.value) and other.opened == []
    # Saved again, the number means the bus that has it now
    saved = devices.update(runner.device.id, name="Thermometer on the new adapter")
    accepted = start(saved)
    assert await accepted.measure_now() == {0: 21.5} and accepted.opened[0].number == 11
