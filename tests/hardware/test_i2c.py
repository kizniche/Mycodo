"""I2C devices on a bus: transfers, what goes wrong, taking turns, and which bus is which."""

import errno
import os
import sys
import threading

import pytest

from mycodo.hardware.i2c import Buses, Device, buses, identity
from mycodo.module import I2CError, NoAnswer

linux = pytest.mark.skipif(sys.platform == "win32", reason="The system's buses are links in /sys")


class Transport:
    """A bus that records its transfers and answers with zeros, or fails."""

    def __init__(self, error=None):
        self.transfers, self.error, self.closed = [], error, False

    def transfer(self, address, write, read):
        self.transfers.append((address, write, read))
        if self.error is not None:
            raise self.error
        return bytes(read)

    def close(self):
        self.closed = True


def make_system(tmp_path):
    """A /sys with four kinds of bus: on the board, software, a multiplexer's two channels, and a USB adapter."""
    devices = tmp_path / "sys/devices"
    links = tmp_path / "sys/bus/i2c/devices"
    links.mkdir(parents=True)
    for number, where, name in (
        (1, "platform/soc/fe804000.i2c", "bcm2835 (i2c@7e804000)"),
        (3, "platform/300000002.i2c", "300000002.i2c"),
        (22, "platform/soc/fe205000.i2c", "bcm2835 (i2c@7e205000)"),
        (0, "platform/soc/fe205000.i2c/i2c-22", "i2c-22-mux (chan_id 0)"),
        (10, "platform/soc/fe205000.i2c/i2c-22", "i2c-22-mux (chan_id 1)"),
        (11, "platform/scb/usb1/1-1/1-1.3/1-1.3:1.0", "i2c-tiny-usb at bus 001 device 004"),
    ):
        folder = devices / where / f"i2c-{number}"
        folder.mkdir(parents=True)
        (folder / "name").write_text(name + "\n", encoding="utf-8")
        (links / f"i2c-{number}").symlink_to(folder)
    (tmp_path / "dev").mkdir()
    return Buses(sys=tmp_path / "sys", dev=tmp_path / "dev")


def test_what_a_module_asks_becomes_transfers():
    transport = Transport()
    device = Device(transport, threading.RLock(), 3, 0x40, Buses())
    device.write([0xFE])
    assert device.read(3) == b"\x00\x00\x00"
    device.write_read(b"\xe7", 1)
    assert device.read_register(0xFE, 2) == b"\x00\x00"
    device.write_register(0x02, (0x7800).to_bytes(2, "big"))
    assert transport.transfers == [
        (0x40, b"\xfe", 0),
        (0x40, b"", 3),
        (0x40, b"\xe7", 1),
        (0x40, b"\xfe", 2),
        (0x40, b"\x02\x78\x00", 0),
    ]
    assert (device.bus, device.address) == (3, 0x40)
    device.close()
    assert transport.closed


@pytest.mark.parametrize("number", [errno.ENXIO, 121])
def test_a_device_that_doesnt_answer_is_said_with_what_to_check(number, tmp_path):
    device = Device(Transport(OSError(number, "no ack")), threading.RLock(), 3, 0x40, Buses(sys=tmp_path))
    with pytest.raises(NoAnswer) as error:
        device.read_register(0x01, 2)
    assert str(error.value) == (
        "Nothing answers at 0x40 on I2C bus 3. Check the device's power and wiring, its address, "
        "and that it's on this bus. It has no I2C bus switched on"
    )


def test_a_bus_that_is_stuck_isnt_a_missing_device(tmp_path):
    system = Buses(sys=tmp_path)
    stuck = Device(Transport(OSError(errno.ETIMEDOUT, "timed out")), threading.RLock(), 3, 0x40, system)
    with pytest.raises(I2CError, match="I2C bus 3 didn't respond in time") as error:
        stuck.read(1)
    assert not isinstance(error.value, NoAnswer)
    broken = Device(Transport(OSError(errno.EIO, "Input/output error")), threading.RLock(), 3, 0x40, system)
    with pytest.raises(I2CError, match=r"Talking to 0x40 on I2C bus 3 failed \(.+\)\. Check the device's power"):
        broken.write([1])


def test_two_devices_on_a_bus_take_turns():
    system = Buses()
    assert system.lock(3) is system.lock(3) and system.lock(3) is not system.lock(1)
    first = Device(Transport(), system.lock(3), 3, 0x40, system)
    second_transport = Transport()
    second = Device(second_transport, system.lock(3), 3, 0x48, system)
    other_bus = Device(Transport(), system.lock(1), 1, 0x48, system)
    holding, done = threading.Event(), threading.Event()

    def sequence():
        # Several steps nobody may get in between, as with a multiplexer
        with first.held():
            first.write([1])
            holding.set()
            done.wait(5)
            first.read(1)

    def read():
        second.read(1)

    thread = threading.Thread(target=sequence)
    thread.start()
    assert holding.wait(5)
    waiting = threading.Thread(target=read)
    waiting.start()
    waiting.join(0.2)
    # The other device on the bus waits. One on another bus doesn't.
    assert waiting.is_alive() and second_transport.transfers == []
    other_bus.read(1)
    done.set()
    thread.join(5)
    waiting.join(5)
    assert second_transport.transfers == [(0x48, b"", 1)]


@linux
def test_the_systems_buses_and_what_each_one_is(tmp_path):
    system = make_system(tmp_path)
    assert buses(system.sys) == [0, 1, 3, 10, 11, 22]
    assert system.describe() == "Its buses: 0, 1, 3, 10, 11, 22"
    # A bus on the board, and a software bus
    assert identity(1, system.sys) == "platform/soc/fe804000.i2c"
    assert identity(3, system.sys) == "platform/300000002.i2c"
    # A multiplexer's channels are named by their parent and their channel, not by numbers that can change
    assert identity(0, system.sys) == "platform/soc/fe205000.i2c/channel 0"
    assert identity(10, system.sys) == "platform/soc/fe205000.i2c/channel 1"
    # A USB adapter is named by the port it's in
    assert identity(11, system.sys) == "platform/scb/usb1/1-1/1-1.3/1-1.3:1.0"
    assert identity(5, system.sys) is None


@linux
def test_a_bus_that_cant_be_opened_is_said_with_the_reason(tmp_path):
    system = make_system(tmp_path)
    with pytest.raises(I2CError) as error:
        system.open(7)
    assert str(error.value) == "There's no I2C bus 7 on this system. Its buses: 0, 1, 3, 10, 11, 22"
    # A file the user running the tests may not open (root may open anything)
    if os.geteuid() != 0:
        (tmp_path / "dev/i2c-3").write_text("", encoding="utf-8")
        (tmp_path / "dev/i2c-3").chmod(0)
        with pytest.raises(I2CError, match="Mycodo isn't allowed to use I2C bus 3 .* has to be in the i2c group"):
            system.open(3)
