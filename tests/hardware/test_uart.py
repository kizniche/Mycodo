"""Serial ports, played by a pseudo terminal: what one end writes, the other reads."""

import contextlib
import logging
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from mycodo.hardware.uart import Port, ports
from mycodo.module import ModuleError, UartError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Pseudo terminals are Linux's")


@pytest.fixture
def line():
    """The far end, which a test plays, and the port at this one."""
    far, near = os.openpty()
    port = Port(os.ttyname(near), 9600)
    port.open()
    yield far, port
    port.close()
    for end in (far, near):
        with contextlib.suppress(OSError):
            os.close(end)


def test_lines_are_read_as_they_come(line):
    far, port = line
    port.write(b"R\r")
    assert os.read(far, 10) == b"R\r"
    os.write(far, b"9.560\r*OK\r7.")
    assert port.read_until(b"\r") == b"9.560\r" and port.read_until(b"\r") == b"*OK\r"
    # The start of a line isn't given for a line, and isn't lost
    began = time.monotonic()
    assert port.read_until(b"\r", timeout=0.3) == b"" and 0.25 < time.monotonic() - began < 1
    os.write(far, b"01\r")
    assert port.read_until(b"\r") == b"7.01\r"


def test_bytes_are_read_and_forgotten(line):
    far, port = line
    os.write(far, b"\xff\x86\x01\x00rest")
    assert port.read(2) == b"\xff\x86" and port.read(2) == b"\x01\x00"
    assert port.read(20, timeout=0.3) == b"rest"
    os.write(far, b"old")
    time.sleep(0.05)
    port.clear()
    assert port.read(3, timeout=0.1) == b""


def test_a_port_is_one_devices(line):
    _, port = line
    with pytest.raises(UartError, match="Another device of Mycodo's or another program"):
        Port(port.device, 9600).open()


def test_letting_go_ends_a_wait(line):
    _, port = line
    given = []
    waiting = threading.Thread(target=lambda: given.append(port.read(1, timeout=30)))
    waiting.start()
    time.sleep(0.1)
    port.close()
    waiting.join(3)
    assert not waiting.is_alive() and given == [b""]
    with pytest.raises(UartError, match="was let go of"):
        port.write(b"x")


def test_a_port_that_goes_away(line):
    far, port = line
    os.close(far)
    with pytest.raises(UartError, match="stopped working"):
        for _ in range(3):
            port.read(1, timeout=0.1)
            port.write(b"x")


def test_a_port_that_goes_away_is_opened_again_whatever_is_done_first(line):
    far, port = line
    os.close(far)
    # What was waiting is forgotten before a question: that fails with an error of its own kind
    with pytest.raises(UartError, match="stopped working"):
        for _ in range(3):
            port.clear()
    assert port._port is None and not port.closed


def test_a_port_that_isnt_there():
    with pytest.raises(UartError, match="There's no serial port /dev/ttyNONE9"):
        Port("/dev/ttyNONE9", 9600).open()


def test_each_port_is_named_once(tmp_path):
    (tmp_path / "serial" / "by-id").mkdir(parents=True)
    for name in ("ttyAMA0", "ttyUSB0", "ttyUSB1"):
        (tmp_path / name).touch()
    (tmp_path / "serial" / "by-id" / "usb-FTDI_DN0").symlink_to(tmp_path / "ttyUSB0")
    (tmp_path / "serial0").symlink_to(tmp_path / "ttyAMA0")
    assert [name.removeprefix(tmp_path.as_posix()) for name in ports(tmp_path)] == [
        "/serial/by-id/usb-FTDI_DN0",
        "/serial0",
        "/ttyUSB1",
    ]


def test_a_device_names_its_port_by_an_option(line):
    from mycodo.daemon.context import DeviceBus
    from mycodo.hardware.i2c import Buses

    _, other = line
    other.close()
    option = SimpleNamespace(device=other.device, baud=9600)
    bus = DeviceBus(SimpleNamespace(uart=option), Buses(), logging.getLogger("test"), lambda: False)
    port = bus.uart()
    assert bus.uart(option) is port and not port.closed
    bus.close()
    assert port.closed
    with pytest.raises(ModuleError, match="needs an option of type uart"):
        DeviceBus(SimpleNamespace(), Buses(), logging.getLogger("test"), lambda: False).uart()
    with pytest.raises(ModuleError, match="for a plain def method"):
        DeviceBus(SimpleNamespace(uart=option), Buses(), logging.getLogger("test"), lambda: True).uart()
