"""I2C devices on a bus: transfers, what goes wrong, taking turns, and which bus is which."""

import errno
import os
import sys
import threading

import pytest

from mycodo.hardware.i2c import Buses, Device, ask, buses, identity
from mycodo.module import I2CError, ModuleError, NoAnswer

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


def a_system(tmp_path=None, error=None):
    """Buses that open stand-ins. ``opened`` is every bus that was opened, in order."""
    system = Buses(sys=tmp_path / "sys", dev=tmp_path / "dev") if tmp_path else Buses()
    system.opened = []

    def open_bus(number):
        system.opened.append(Transport(error))
        system.opened[-1].number = number
        return system.opened[-1]

    system.open = open_bus
    return system


def add_bus(tmp_path, number, where, name, multiplexer=None):
    devices = tmp_path / "sys/devices"
    links = tmp_path / "sys/bus/i2c/devices"
    links.mkdir(parents=True, exist_ok=True)
    folder = devices / where / f"i2c-{number}"
    folder.mkdir(parents=True)
    (folder / "name").write_text(name + "\n", encoding="utf-8")
    if multiplexer:
        # As the kernel does: a link from the channel to the multiplexer chip on the parent bus
        chip = devices / where / multiplexer
        chip.mkdir(exist_ok=True)
        (folder / "mux_device").symlink_to(chip)
    (links / f"i2c-{number}").symlink_to(folder)


def make_system(tmp_path):
    """A /sys with the kinds of bus there are: on the board, software, a multiplexer's channels, and USB adapters."""
    for number, where, name in (
        (1, "platform/soc/fe804000.i2c", "bcm2835 (i2c@7e804000)"),
        (3, "platform/300000002.i2c", "300000002.i2c"),
        (22, "platform/soc/fe205000.i2c", "bcm2835 (i2c@7e205000)"),
        (0, "platform/soc/fe205000.i2c/i2c-22", "i2c-22-mux (chan_id 0)"),
        (10, "platform/soc/fe205000.i2c/i2c-22", "i2c-22-mux (chan_id 1)"),
        (11, "platform/scb/usb1/1-1/1-1.3/1-1.3:1.0", "i2c-tiny-usb at bus 001 device 004"),
        (12, "platform/scb/usb1/1-1/1-1.4/1-1.4:1.0", "i2c-tiny-usb at bus 001 device 005"),
    ):
        add_bus(tmp_path, number, where, name)
    (tmp_path / "dev").mkdir(exist_ok=True)
    return a_system(tmp_path)


def test_what_a_module_asks_becomes_transfers():
    system = a_system()
    device = Device(system, 3, 0x40)
    device.write([0xFE])
    assert device.read(3) == b"\x00\x00\x00"
    device.write_read(b"\xe7", 1)
    assert device.read_register(0xFE, 2) == b"\x00\x00"
    device.write_register(0x02, (0x7800).to_bytes(2, "big"))
    # Only the address, to ask whether the device is there
    device.write([])
    assert [bus.transfers[0] for bus in system.opened] == [
        (0x40, b"\xfe", 0),
        (0x40, b"", 3),
        (0x40, b"\xe7", 1),
        (0x40, b"\xfe", 2),
        (0x40, b"\x02\x78\x00", 0),
        (0x40, b"", 0),
    ]
    assert (device.bus, device.address) == (3, 0x40)
    # The bus is opened for each transfer and closed again: nothing holds it in between, so
    # an adapter can be unplugged without the system waiting for Mycodo
    assert all(bus.number == 3 and bus.closed for bus in system.opened)


def test_a_sequence_keeps_the_bus_open_and_a_stopped_device_has_none():
    system = a_system()
    device = Device(system, 3, 0x40)
    with device.held():
        device.write([1])
        with device.held():
            device.read(2)
        assert not system.opened[0].closed
    (bus,) = system.opened
    assert bus.transfers == [(0x40, b"\x01", 0), (0x40, b"", 2)] and bus.closed
    # After the device has stopped, a handle someone kept says so
    device.close()
    with pytest.raises(I2CError, match="The device has stopped, and its bus with it"):
        device.read(1)
    assert len(system.opened) == 1


def test_a_bus_isnt_waited_for_on_the_daemons_loop():
    on_the_loop = [False]
    system = a_system()
    device = Device(system, 3, 0x40, on_the_loop=lambda: on_the_loop[0])
    device.read(1)
    # A handle taken in a plain setup() and used from an async method would stop every device
    on_the_loop[0] = True
    with pytest.raises(ModuleError, match="An I2C device is for a plain def method"):
        device.read(1)
    assert len(system.opened) == 1


@pytest.mark.parametrize("number", [errno.ENXIO, 121])
def test_a_device_that_doesnt_answer_is_said_with_what_to_check(number, tmp_path):
    system = a_system(tmp_path, OSError(number, "no ack"))
    with pytest.raises(NoAnswer) as error:
        Device(system, 3, 0x40).read_register(0x01, 2)
    assert str(error.value) == (
        "Nothing answers at 0x40 on I2C bus 3. Check the device's power and wiring, its address, "
        "and that it's on this bus. It has no I2C bus switched on"
    )
    assert system.opened[0].closed


def test_a_bus_that_is_stuck_isnt_a_missing_device(tmp_path):
    stuck = Device(a_system(tmp_path, OSError(errno.ETIMEDOUT, "timed out")), 3, 0x40)
    with pytest.raises(I2CError, match="I2C bus 3 didn't respond in time") as error:
        stuck.read(1)
    assert not isinstance(error.value, NoAnswer)
    broken = Device(a_system(tmp_path, OSError(errno.EIO, "Input/output error")), 3, 0x40)
    with pytest.raises(I2CError, match=r"Talking to 0x40 on I2C bus 3 failed \(.+\)\. Check the device's power"):
        broken.write([1])


def test_two_devices_on_a_bus_take_turns():
    system = a_system()
    assert system.lock(3) is system.lock(3) and system.lock(3) is not system.lock(1)
    first, second, other_bus = Device(system, 3, 0x40), Device(system, 3, 0x48), Device(system, 1, 0x48)
    holding, done = threading.Event(), threading.Event()

    def sequence():
        # Several steps nobody may get in between, as with a multiplexer
        with first.held():
            first.write([1])
            holding.set()
            done.wait(5)
            first.read(1)

    thread = threading.Thread(target=sequence)
    thread.start()
    assert holding.wait(5)
    waiting = threading.Thread(target=second.read, args=(1,))
    waiting.start()
    waiting.join(0.2)
    # The other device on the bus waits. One on another bus doesn't.
    assert waiting.is_alive() and len(system.opened) == 1
    other_bus.read(1)
    done.set()
    thread.join(5)
    waiting.join(5)
    assert [bus.transfers for bus in system.opened] == [
        [(0x40, b"\x01", 0), (0x40, b"", 1)],
        [(0x48, b"", 1)],
        [(0x48, b"", 1)],
    ]


@linux
def test_the_systems_buses_and_what_each_one_is(tmp_path):
    system = make_system(tmp_path)
    assert buses(system.sys) == [0, 1, 3, 10, 11, 12, 22]
    assert system.describe() == "Its buses: 0, 1, 3, 10, 11, 12, 22"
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
def test_two_multiplexer_chips_on_one_bus_are_told_apart(tmp_path):
    # Two PCA9548 on bus 1, for sixteen sensors with one address. The kernel names a channel by
    # its parent's number and the channel only, so channel 0 of each would look the same.
    add_bus(tmp_path, 1, "platform/soc/fe804000.i2c", "bcm2835 (i2c@7e804000)")
    parent = "platform/soc/fe804000.i2c/i2c-1"
    add_bus(tmp_path, 4, parent, "i2c-1-mux (chan_id 0)", multiplexer="1-0070")
    add_bus(tmp_path, 5, parent, "i2c-1-mux (chan_id 1)", multiplexer="1-0070")
    add_bus(tmp_path, 6, parent, "i2c-1-mux (chan_id 0)", multiplexer="1-0071")
    sys_folder = tmp_path / "sys"
    assert identity(4, sys_folder) == "platform/soc/fe804000.i2c/multiplexer 0070 channel 0"
    assert identity(5, sys_folder) == "platform/soc/fe804000.i2c/multiplexer 0070 channel 1"
    assert identity(6, sys_folder) == "platform/soc/fe804000.i2c/multiplexer 0071 channel 0"


@linux
def test_a_counter_in_a_usb_adapters_path_isnt_part_of_what_it_is(tmp_path):
    # An MCP2221 or CP2112 is a HID device, whose name ends in a number that goes up with every
    # HID device found since the system started: the same adapter in the same port, after a keyboard
    port = "platform/scb/usb1/1-1/1-1.2/1-1.2:1.2"
    add_bus(tmp_path, 11, f"{port}/0003:04D8:00DD.0001", "MCP2221 usb-i2c bridge")
    add_bus(tmp_path, 12, f"{port}/0003:04D8:00DD.0007", "MCP2221 usb-i2c bridge")
    sys_folder = tmp_path / "sys"
    assert identity(11, sys_folder) == identity(12, sys_folder) == f"{port}/0003:04D8:00DD"
    # And a device the kernel numbers itself, with a number that counts up over the whole
    # system: what's kept is which one it is among the ones like it, so two of them stay two
    adapter = "platform/scb/usb1/1-1/1-1.4/1-1.4:1.0"
    add_bus(tmp_path, 13, f"{adapter}/dln2-i2c.3.auto", "dln2-i2c")
    assert identity(13, sys_folder) == f"{adapter}/dln2-i2c.auto0"
    add_bus(tmp_path, 14, f"{adapter}/dln2-i2c.5.auto", "dln2-i2c")
    assert identity(13, sys_folder) == f"{adapter}/dln2-i2c.auto0"
    assert identity(14, sys_folder) == f"{adapter}/dln2-i2c.auto1"


@linux
def test_a_device_finds_its_bus_again_before_every_transfer(tmp_path):
    system = make_system(tmp_path)
    adapter = "platform/scb/usb1/1-1/1-1.3/1-1.3:1.0"
    moves = []
    device = Device(system, 11, 0x48, path=adapter, moved=lambda *move: moves.append(move))
    device.read(1)
    assert (device.bus, system.opened[-1].number, moves) == (11, 11, [])
    # Nothing holds a bus between two transfers, so it can go and come back as another number
    # while the device runs. The next transfer goes to where the bus is now, and says so once.
    links = system.sys / "bus/i2c/devices"
    folder = (links / "i2c-11").resolve()
    (links / "i2c-11").unlink()
    (links / "i2c-15").symlink_to(folder.rename(folder.with_name("i2c-15")))
    device.read(1)
    device.read(1)
    assert (device.bus, system.opened[-1].number) == (15, 15)
    assert moves == [(11, 15, adapter)]
    # Back at its own number: used again, with nothing to say about it
    (links / "i2c-15").unlink()
    (links / "i2c-11").symlink_to(folder.with_name("i2c-15").rename(folder))
    device.read(1)
    assert (device.bus, system.opened[-1].number) == (11, 11) and len(moves) == 1
    (links / "i2c-11").unlink()
    (links / "i2c-15").symlink_to(folder.rename(folder.with_name("i2c-15")))
    device.read(1)
    assert len(moves) == 2
    # Another adapter that takes the old number isn't read in its place
    (links / "i2c-15").unlink()
    (links / "i2c-11").symlink_to((links / "i2c-12").resolve())
    opened = len(system.opened)
    with pytest.raises(I2CError, match="I2C bus 11 isn't the bus this device was set up on any more"):
        device.read(1)
    (links / "i2c-11").unlink()
    with pytest.raises(I2CError, match="The I2C bus this device was set up on isn't there: it was bus 11"):
        device.read(1)
    assert len(system.opened) == opened
    # A device whose option doesn't say what its bus is goes by the number alone
    plain = Device(system, 12, 0x48)
    plain.read(1)
    assert system.opened[-1].number == 12


def remove_bus(tmp_path, number):
    link = tmp_path / "sys/bus/i2c/devices" / f"i2c-{number}"
    folder = link.resolve()
    link.unlink()
    for file in folder.iterdir():
        file.unlink()
    folder.rmdir()


@linux
def test_two_multiplexer_chips_that_swap_under_a_running_device(tmp_path):
    add_bus(tmp_path, 1, "platform/soc/fe804000.i2c", "bcm2835 (i2c@7e804000)")
    parent = "platform/soc/fe804000.i2c/i2c-1"
    add_bus(tmp_path, 23, parent, "i2c-1-mux (chan_id 0)", multiplexer="1-0070")
    add_bus(tmp_path, 24, parent, "i2c-1-mux (chan_id 0)", multiplexer="1-0071")
    (tmp_path / "dev").mkdir()
    system = a_system(tmp_path)
    second_chip = identity(24, system.sys)
    assert second_chip == "platform/soc/fe804000.i2c/multiplexer 0071 channel 0"
    device = Device(system, 24, 0x48, path=second_chip)
    device.read(1)
    assert system.opened[-1].number == 24
    entry = os.readlink(system.sys / "bus/i2c/devices/i2c-24")
    # Both chips are taken away and found again in the other order. Bus 24's entry reads
    # exactly as before: only the chip behind it says that it's the other chip's channel now.
    remove_bus(tmp_path, 23)
    remove_bus(tmp_path, 24)
    add_bus(tmp_path, 23, parent, "i2c-1-mux (chan_id 0)", multiplexer="1-0071")
    add_bus(tmp_path, 24, parent, "i2c-1-mux (chan_id 0)", multiplexer="1-0070")
    assert os.readlink(system.sys / "bus/i2c/devices/i2c-24") == entry
    device.read(1)
    assert (device.bus, system.opened[-1].number) == (23, 23)


@linux
def test_a_bus_that_changes_in_the_moment_its_opened_isnt_used(tmp_path):
    system = make_system(tmp_path)
    adapter = "platform/scb/usb1/1-1/1-1.3/1-1.3:1.0"
    device = Device(system, 11, 0x48, path=adapter)
    device.read(1)
    links = system.sys / "bus/i2c/devices"
    plain_open, moved = system.open, []

    def open_as_it_moves(number):
        # Between the look at the bus and the open: the adapter goes, and another takes its number
        if not moved:
            moved.append(number)
            folder = (links / "i2c-11").resolve()
            (links / "i2c-11").unlink()
            (links / "i2c-15").symlink_to(folder.rename(folder.with_name("i2c-15")))
            (links / "i2c-11").symlink_to((links / "i2c-12").resolve())
        return plain_open(number)

    system.open = open_as_it_moves
    device.read(1)
    # What was opened in that moment was closed unused, and the transfer went to where the bus is
    wrong, right = system.opened[-2:]
    assert (wrong.number, wrong.transfers, wrong.closed) == (11, [], True)
    assert (right.number, right.transfers) == (15, [(0x48, b"", 1)])


@linux
def test_a_bus_that_cant_be_opened_is_said_with_the_reason(tmp_path):
    make_system(tmp_path)
    system = Buses(sys=tmp_path / "sys", dev=tmp_path / "dev")
    with pytest.raises(I2CError) as error:
        system.open(7)
    assert str(error.value) == "There's no I2C bus 7 on this system. Its buses: 0, 1, 3, 10, 11, 12, 22"
    # A file the user running the tests may not open (root may open anything)
    if os.geteuid() != 0:
        (tmp_path / "dev/i2c-3").write_text("", encoding="utf-8")
        (tmp_path / "dev/i2c-3").chmod(0)
        with pytest.raises(I2CError, match="Mycodo isn't allowed to use I2C bus 3 .* has to be in the i2c group"):
            system.open(3)


@linux
def test_a_bus_in_words_a_person_can_pick_it_by(tmp_path):
    from mycodo.hardware.i2c import what

    system = make_system(tmp_path)
    sys_folder = system.sys if hasattr(system, "sys") else tmp_path / "sys"
    assert what(1, sys_folder) == "pins 3 and 5 of the 40-pin header"
    assert what(11, sys_folder) == "a USB adapter"
    assert what(0, sys_folder) == "channel 0 of a bus the board switches"
    assert what(22, sys_folder) == "on the board"
    # Nothing more is known of this one than where it is, until its driver says what it is
    assert what(3, sys_folder) == "on the board"
    device = tmp_path / "sys/devices/platform/300000002.i2c"
    driver = tmp_path / "sys/bus/platform/drivers/i2c-gpio"
    driver.mkdir(parents=True)
    (device / "driver").symlink_to(driver)
    assert what(3, sys_folder) == "software I2C on GPIO pins"
    # The bus a Raspberry Pi 4 reads a monitor's name over
    add_bus(tmp_path, 20, "platform/soc/fef04500.i2c", "fef04500.i2c")
    described = tmp_path / "sys/devices/platform/soc/fef04500.i2c/i2c-20/of_node"
    described.mkdir()
    (described / "compatible").write_bytes(b"brcm,bcm2711-hdmi-i2c\0")
    assert what(20, sys_folder) == "an HDMI port's own bus, not for sensors"
    # A multiplexer's channel, by the chip's address
    add_bus(tmp_path, 4, "platform/soc/fe804000.i2c/i2c-1", "i2c-1-mux (chan_id 0)", multiplexer="1-0070")
    assert what(4, sys_folder) == "channel 0 of the multiplexer at 0x70"
    assert what(99, sys_folder) == ""


class Wired(Transport):
    """A bus with devices at some addresses; ``says`` is the error of an address nothing is at."""

    def __init__(self, *addresses, says=errno.ENXIO, no_write=False):
        super().__init__()
        self.addresses, self.says, self.no_write = addresses, says, no_write

    def transfer(self, address, write, read):
        self.transfers.append((address, write, read))
        if self.no_write and not read:
            raise OSError(errno.EOPNOTSUPP, "Operation not supported")
        if address not in self.addresses:
            raise OSError(self.says, "x")
        return bytes(read)


def test_a_bus_is_asked_for_what_answers(tmp_path):
    system = Buses(sys=tmp_path / "sys", dev=tmp_path / "dev")
    for says in (errno.ENXIO, 121, errno.EIO):
        wired = Wired(0x23, 0x40, 0x50, 0x76, says=says)
        system.open = lambda bus, wired=wired: wired
        answers = ask(system, 1)
        assert (answers.bus, answers.found, answers.unasked) == (1, (0x23, 0x40, 0x50, 0x76), ())
        assert not answers.held_low and wired.closed
    # The addresses devices have, each by its address alone, or by a byte read where memory chips are:
    # nothing is ever written to them
    asked = {address: (write, read) for address, write, read in wired.transfers}
    assert min(asked) == 0x08 and max(asked) == 0x77 and len(asked) == len(wired.transfers) == 112
    assert {address for address, how in asked.items() if how == (b"", 1)} == {*range(0x30, 0x38), *range(0x50, 0x60)}
    assert {how for how in asked.values()} == {(b"", 0), (b"", 1)}


def test_what_is_being_read_isnt_asked(tmp_path):
    system = Buses(sys=tmp_path / "sys", dev=tmp_path / "dev")
    wired = Wired(0x40, 0x51)
    system.open = lambda bus: wired
    # The other is on another bus, where it's in nobody's way
    answers = ask(system, 3, in_use=[(3, 0x40), (1, 0x51)])
    assert (answers.found, answers.in_use) == ((0x51,), (0x40,))
    assert 0x40 not in {address for address, _, _ in wired.transfers}


def test_what_an_adapter_cant_ask_isnt_said_to_be_missing(tmp_path):
    system = Buses(sys=tmp_path / "sys", dev=tmp_path / "dev")
    system.open = lambda bus: Wired(0x40, 0x50, no_write=True)
    answers = ask(system, 1)
    assert answers.found == (0x50,) and 0x40 in answers.unasked and 0x51 not in answers.unasked


def test_an_adapter_that_says_yes_to_every_address_isnt_believed(tmp_path):
    # As the Raspberry Pi's HDMI ports' own buses do: yes to an address alone, and an answer to a
    # read only where something is
    system = Buses(sys=tmp_path / "sys", dev=tmp_path / "dev")
    asked_alone = [address for address in range(0x08, 0x78) if address not in {*range(0x30, 0x38), *range(0x50, 0x60)}]
    system.open = lambda bus: Wired(*asked_alone, 0x50)
    answers = ask(system, 20)
    assert answers.found == (0x50,) and answers.unasked == tuple(asked_alone) and not answers.held_low


def test_a_bus_whose_line_is_held(tmp_path):
    system = Buses(sys=tmp_path / "sys", dev=tmp_path / "dev")
    # Low: nothing is there, and every address seems to answer
    system.open = lambda bus: Wired(*range(0x80))
    assert ask(system, 1).held_low
    # Or the bus doesn't get anything out: said after the first, not after each
    stuck = Wired(says=errno.ETIMEDOUT)
    system.open = lambda bus: stuck
    with pytest.raises(I2CError, match="didn't respond in time"):
        ask(system, 1)
    assert len(stuck.transfers) == 1 and stuck.closed
    # The bus is free again for the devices on it
    assert system.lock(1).acquire(blocking=False)
