"""Pins: who has which, switching and reading them, and PWM through /sys/class/pwm."""

import struct
import threading
import time

import pytest

from mycodo import boards
from mycodo.hardware import gpio
from mycodo.hardware.gpio import Edge, LineInfo, Pins, _LinuxLine, find_pwm, pwm_line
from mycodo.module import ModuleError, NoSuchPin, PinError, PinInUse, PwmNotSetUp

CM4 = boards.boards()["raspberry_pi_cm4"]
HEATER, FAN = ("id-heater", "the output Heater"), ("id-fan", "the output Fan")


class PlayedLine:
    def __init__(self, how):
        # A pin that's left as it is, is off unless a test says what it was
        self.how, self.on, self.closed = how, bool(how.get("on")), False
        self.switched, self.played = [], []

    def set(self, on):
        self.on = on
        self.switched.append(on)

    def get(self):
        return self.on

    def edges(self, timeout):
        self.waited = timeout
        played, self.played = self.played, []
        return played

    def close(self):
        self.closed = True


class PlayedChips:
    """GPIO chips a test plays: what the kernel lists, and what's asked of it."""

    def __init__(self, listed=None, error=None):
        self.listed = (
            listed
            if listed is not None
            else [LineInfo("pinctrl-bcm2711", offset, f"GPIO{offset}") for offset in range(2, 28)]
        )
        self.error, self.requests = error, []

    def lines(self):
        return list(self.listed)

    def request(self, chip, offset, **how):
        if self.error is not None:
            raise self.error
        line = PlayedLine(how)
        self.requests.append((chip, offset, how, line))
        return line


def words(*numbers):
    return struct.pack(f">{len(numbers)}I", *numbers)


def pwm_chip(root, number, compatible, gpios=None, channels=(0,), exported=True, reg=0x7E20C000):
    """A PWM chip in a played /sys, as the kernel lays one out."""
    chip = root / "sys/class/pwm" / f"pwmchip{number}"
    node = chip / "device/of_node"
    node.mkdir(parents=True)
    (node / "compatible").write_bytes(compatible.encode() + b"\0")
    if gpios is not None:
        (node / "gpios").write_bytes(words(*gpios))
    else:
        (node / "reg").write_bytes(words(reg, 0x28))
    (chip / "export").write_text("")
    for channel in channels if exported else ():
        folder = chip / f"pwm{channel}"
        folder.mkdir()
        for name, value in (("period", "0"), ("duty_cycle", "0"), ("enable", "0")):
            (folder / name).write_text(value + "\n")
    return chip


def routed(root, *pins):
    """The device tree's list of the pins the hardware PWM comes out of."""
    file = root / CM4.pwm_routed
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(words(*pins))


@pytest.fixture
def chips():
    return PlayedChips()


@pytest.fixture
def pins(chips, tmp_path):
    return Pins(CM4, chips, sys=tmp_path / "sys", root=tmp_path)


def test_a_pin_is_switched_on_its_chip_by_the_chips_label(pins, chips):
    relay = pins.output("gpio17", HEATER)
    chip, offset, how, line = chips.requests[0]
    assert (chip, offset) == ("pinctrl-bcm2711", 17)
    # Unless it's said what it starts as, a pin that's an output already is left as it is
    assert how == {"output": True, "active_low": False, "on": None}
    assert relay.name == "GPIO17" and relay.value is False
    relay.on()
    assert line.switched == [True] and relay.value is True
    relay.off()
    relay.set(1)
    assert line.switched == [True, False, True]
    # Something that's on while its pin is low, and on from the start: the kernel turns it around
    pins.output("GPIO27", FAN, active_low=True, on=True)
    assert chips.requests[1][2] == {"output": True, "active_low": True, "on": True}


def test_one_device_has_a_pin_at_a_time(pins, chips):
    relay = pins.output("GPIO17", HEATER)
    with pytest.raises(PinInUse, match="GPIO17 is used by the output Heater: one device has a pin at a time"):
        pins.output("GPIO17", FAN)
    with pytest.raises(PinInUse, match="GPIO17 is taken twice by the output Heater"):
        pins.input("GPIO17", HEATER)
    assert len(chips.requests) == 1
    # Free again once it's let go of, and the kernel's line with it
    relay.close()
    assert chips.requests[0][3].closed
    pins.output("GPIO17", FAN)
    # A device that stopped without closing what it held holds nothing any more
    pins.input("GPIO22", HEATER)
    pins.release("id-heater")
    pins.input("GPIO22", FAN)


def test_pins_the_board_doesnt_have_or_doesnt_give(pins):
    with pytest.raises(NoSuchPin, match="Raspberry Pi Compute Module 4 has no pin called GPIO40"):
        pins.output("GPIO40", HEATER)
    with pytest.raises(PinInUse, match="GPIO0 is the system's \\(ID EEPROM of a HAT\\) and can't be used"):
        pins.output("GPIO0", HEATER)
    # What a module is told is an error a user reads
    assert issubclass(PinInUse, PinError) and issubclass(PinError, ModuleError)


@pytest.mark.parametrize(
    "error, said",
    [
        (PermissionError(13, "Permission denied"), "Mycodo may not use GPIO17: its user has to be in the group"),
        (OSError(16, "Device or resource busy"), "GPIO17 is used by the system or another program \\(spi0 CS0\\)"),
        (OSError(22, "Invalid argument"), "GPIO17 can't be used: Invalid argument"),
        (ImportError("No module named 'gpiod'"), "Pins need libgpiod's Python bindings"),
    ],
)
def test_what_the_system_refuses_is_said_so_it_can_be_acted_on(tmp_path, error, said):
    listed = [LineInfo("pinctrl-bcm2711", 17, "GPIO17", True, "spi0 CS0")]
    pins = Pins(CM4, PlayedChips(listed, error), sys=tmp_path / "sys", root=tmp_path)
    with pytest.raises(PinError, match=said):
        pins.output("GPIO17", HEATER)
    # The pin isn't left taken by the device that didn't get it
    pins._chips.error = None
    pins.output("GPIO17", FAN)


def test_a_pin_is_read_and_its_edges_come_with_the_kernels_time(pins, chips):
    button = pins.input("GPIO5", HEATER, pull="up", debounce=0.005, active_low=True, edges=True)
    chip, offset, how, line = chips.requests[0]
    assert how == {"output": False, "active_low": True, "pull": "up", "debounce": 0.005, "edges": True}
    line.on = True
    assert button.read() is True
    # Waited for in pieces, none longer than the time that's left
    assert button.edges(timeout=0.1) == [] and 0 <= line.waited <= 0.1
    line.played = [(True, 5_000_000_000, 1), (False, 5_000_250_000, 2)]
    first, second = button.edges()
    assert (first, second) == (Edge(True, 5.0, 1), Edge(False, 5.00025, 2))
    assert second.seconds - first.seconds == pytest.approx(0.00025)
    with pytest.raises(PinError, match='A pull is "up", "down" or "none", not \'high\''):
        pins.input("GPIO6", HEATER, pull="high")
    pins.input("GPIO6", HEATER)


def test_what_goes_wrong_with_a_pin_in_use_is_a_pin_error(pins, chips):
    relay = pins.output("GPIO17", HEATER)

    def fails(on):
        raise OSError(5, "Input/output error")

    chips.requests[0][3].set = fails
    with pytest.raises(PinError, match="GPIO17 couldn't be used: Input/output error"):
        relay.on()


def test_the_pins_a_page_offers_with_who_has_each(tmp_path):
    listed = [
        LineInfo("pinctrl-bcm2711", 0, "ID_SDA", True, "300000002.i2c"),
        LineInfo("pinctrl-bcm2711", 2, "GPIO2", True, "i2c-gpio"),
        LineInfo("pinctrl-bcm2711", 17, "GPIO17", True, "mycodo"),
        LineInfo("pinctrl-bcm2711", 26, "GPIO26", True, "pwm_gpio@1a"),
        LineInfo("raspberrypi-exp-gpio", 2, "PWR_LED_OFF", True, "PWR"),
    ]
    pwm_chip(tmp_path, 0, "raspberrypi,firmware-poe-pwm")
    pwm_chip(tmp_path, 1, "pwm-gpio", gpios=(7, 26, 0))
    pwm_chip(tmp_path, 2, "brcm,bcm2835-pwm", channels=(0, 1))
    routed(tmp_path, 18)
    pins = Pins(CM4, PlayedChips(listed), sys=tmp_path / "sys", root=tmp_path)
    pins.output("GPIO17", HEATER)
    states = {state.name: state for state in pins.states()}
    assert len(states) == 28 and states["GPIO17"].header == 11
    # A device of Mycodo's, the system, and nobody
    assert (states["GPIO17"].holder, states["GPIO17"].device_id) == ("the output Heater", "id-heater")
    assert (states["GPIO2"].holder, states["GPIO2"].device_id) == ("the system (i2c-gpio)", None)
    assert states["GPIO5"].holder == "" and states["GPIO0"].reserved
    # The kernel holds a software PWM's pin for the PWM: that isn't someone else having it
    assert states["GPIO26"].holder == ""
    # Where PWM is set up now, and what a pin could have
    assert {name: state.pwm for name, state in states.items() if state.pwm} == {
        "GPIO18": "hardware",
        "GPIO26": "software",
    }
    assert states["GPIO12"].pwm_possible == "hardware" and states["GPIO5"].pwm_possible == "software"


def test_a_system_no_board_file_describes_has_the_lines_the_kernel_names(tmp_path):
    listed = [
        LineInfo("gpio-a", 0, "HEADER_7"),
        LineInfo("gpio-a", 1, ""),
        LineInfo("gpio-a", 2, "LED"),
        LineInfo("gpio-b", 0, "LED"),
    ]
    chips = PlayedChips(listed)
    pins = Pins(None, chips, sys=tmp_path / "sys", root=tmp_path)
    # A name the kernel gives once is the pin's. One it gives twice, or not at all, doesn't say which.
    assert [state.name for state in pins.states()] == ["HEADER_7", "gpio-a:1", "gpio-a:2", "gpio-b:0"]
    pins.output("gpio-b:0", HEATER)
    assert chips.requests[0][:2] == ("gpio-b", 0)
    assert pins.board.id == "generic" and not pins.board.tested

    # And one with no GPIO at all, or without libgpiod's bindings, says so
    class NoBindings(PlayedChips):
        def lines(self):
            raise ImportError("No module named 'gpiod'")

    for without in (PlayedChips([]), NoBindings()):
        nothing = Pins(None, without, sys=tmp_path / "sys", root=tmp_path)
        assert nothing.states() == []
        with pytest.raises(NoSuchPin, match="This system has no pins Mycodo can use, so there's no GPIO17"):
            nothing.output("GPIO17", HEATER)


def test_software_pwm_on_the_pin_its_chip_names(pins, tmp_path, monkeypatch):
    pwm_chip(tmp_path, 0, "raspberrypi,firmware-poe-pwm")
    chip = pwm_chip(tmp_path, 1, "pwm-gpio", gpios=(7, 26, 0))
    assert find_pwm(CM4.pin("GPIO26"), CM4, tmp_path / "sys", tmp_path) == (chip, 0, "software")
    written = []
    real = gpio.PwmPin._write

    def write(self, name, value):
        written.append((name, value))
        real(self, name, value)

    monkeypatch.setattr(gpio.PwmPin, "_write", write)
    fan = pins.pwm("GPIO26", FAN)
    assert (fan.name, fan.kind, fan.duty) == ("GPIO26", "software", 0.0)
    fan.set(25, frequency=1000)
    # A cycle of a millisecond, a quarter of it on. The time on is never longer than the cycle on the way.
    assert written == [("duty_cycle", 0), ("period", 1_000_000), ("duty_cycle", 250_000), ("enable", 1)]
    assert (chip / "pwm0/period").read_text() == "1000000" and (chip / "pwm0/enable").read_text() == "1"
    written.clear()
    fan.set(60)
    assert written == [("duty_cycle", 600_000)] and (fan.duty, fan.frequency) == (60.0, 1000.0)
    written.clear()
    fan.set(60, frequency=50)
    assert written == [("duty_cycle", 0), ("period", 20_000_000), ("duty_cycle", 12_000_000)]
    fan.off()
    assert (chip / "pwm0/duty_cycle").read_text() == "0" and (chip / "pwm0/enable").read_text() == "1"
    for duty in (-1, 100.5):
        with pytest.raises(PinError, match="A duty cycle is from 0 to 100"):
            fan.set(duty)
    # Let go of: the pin stays as it was last set, and another device can have it
    fan.close()
    assert (chip / "pwm0/enable").read_text() == "1"
    again = pins.pwm("GPIO26", HEATER)
    with pytest.raises(PinError, match="PWM needs a frequency above 0"):
        again.set(50)


def test_hardware_pwm_on_the_pin_it_comes_out_of(pins, tmp_path):
    chip = pwm_chip(tmp_path, 2, "brcm,bcm2835-pwm", channels=(0, 1))
    routed(tmp_path, 18, 19)
    # Each channel has two pins it can be on: which one is the firmware's settings' choice
    assert find_pwm(CM4.pin("GPIO18"), CM4, tmp_path / "sys", tmp_path) == (chip, 0, "hardware")
    assert find_pwm(CM4.pin("GPIO19"), CM4, tmp_path / "sys", tmp_path) == (chip, 1, "hardware")
    assert find_pwm(CM4.pin("GPIO12"), CM4, tmp_path / "sys", tmp_path) is None
    light = pins.pwm("GPIO19", HEATER)
    light.set(50, frequency=20000)
    assert light.kind == "hardware" and (chip / "pwm1/duty_cycle").read_text() == "25000"
    assert (chip / "pwm0/enable").read_text().strip() == "0"


def test_pwm_that_isnt_set_up_says_what_to_run(pins, tmp_path):
    pwm_chip(tmp_path, 0, "raspberrypi,firmware-poe-pwm")
    with pytest.raises(PwmNotSetUp) as software:
        pins.pwm("GPIO5", FAN)
    assert str(software.value) == (
        "PWM isn't set up for GPIO5. Run: sudo mycodo-admin hardware pwm GPIO5 (it adds the line "
        "dtoverlay=pwm-gpio,gpio=5 to the firmware's config.txt), then restart the system"
    )
    # A pin of the hardware PWM gets that
    with pytest.raises(PwmNotSetUp) as hardware:
        pins.pwm("GPIO12", FAN)
    assert hardware.value.line == "dtoverlay=pwm,pin=12,func=4" == pwm_line(CM4.pin("GPIO12"), CM4)
    assert pwm_line(CM4.pin("GPIO18"), CM4) == "dtoverlay=pwm,pin=18,func=2"
    # Neither is left taken
    pins.output("GPIO5", HEATER)
    pins.output("GPIO12", HEATER)


def test_a_pwm_channel_whose_files_never_come(pins, tmp_path, monkeypatch):
    monkeypatch.setattr(gpio, "PWM_FILES_WAIT", 0.05)
    chip = pwm_chip(tmp_path, 1, "pwm-gpio", gpios=(7, 26, 0), exported=False)
    with pytest.raises(PinError, match="PWM on GPIO26 can't be used: No such file or directory"):
        pins.pwm("GPIO26", FAN)
    # It was asked for, as the kernel wants it
    assert (chip / "export").read_text() == "0"


def test_a_pin_the_hardware_pwm_comes_out_of_is_only_used_with_pwm(pins, chips, tmp_path):
    pwm_chip(tmp_path, 2, "brcm,bcm2835-pwm", channels=(0, 1), reg=0x7E20C000)
    routed(tmp_path, 18)
    # As a plain pin its function would be switched away from the PWM until a restart, with PWM
    # still looking ready: it's refused, and nothing is asked of the kernel
    for take in (pins.output, pins.input):
        with pytest.raises(PinInUse) as refused:
            take("GPIO18", HEATER)
        assert str(refused.value) == (
            "GPIO18 is set up for hardware PWM (the line dtoverlay=pwm,pin=18,func=2 in the firmware's config.txt) "
            "and is only used with PWM: take that line out and restart the system to use it otherwise"
        )
    assert chips.requests == []
    # With PWM it's taken, and a pin the PWM isn't routed to is a plain pin
    pins.pwm("GPIO18", HEATER)
    pins.output("GPIO12", FAN)


def test_a_software_pwms_pin_is_only_used_with_pwm(tmp_path):
    listed = [LineInfo("pinctrl-bcm2711", 26, "GPIO26", True, "pwm_gpio@1a")]
    pins = Pins(CM4, PlayedChips(listed, OSError(16, "Device or resource busy")), sys=tmp_path / "sys", root=tmp_path)
    with pytest.raises(PinInUse, match="GPIO26 is set up for software PWM and is only used with PWM"):
        pins.output("GPIO26", HEATER)


def test_a_wait_for_edges_ends_when_the_device_is_stopping(pins, chips, monkeypatch):
    monkeypatch.setattr(gpio, "EDGE_WAIT", 0.01)
    stopping = threading.Event()
    switch = pins.input("GPIO6", HEATER, edges=True, stopping=stopping.is_set)
    line = chips.requests[0][3]
    waits = []

    def nothing_happens(timeout):
        waits.append(timeout)
        if len(waits) == 5:
            stopping.set()
        return []

    line.edges = nothing_happens
    # Without a time it waits in pieces, and returns nothing once the device is stopping
    assert switch.edges() == [] and waits == [0.01] * 5
    # With a time it waits that long at most, also in pieces
    stopping.clear()
    waits.clear()
    line.edges = lambda timeout: waits.append(timeout) or time.sleep(timeout) or []
    started = time.monotonic()
    assert switch.edges(timeout=0.03) == [] and 0.02 <= time.monotonic() - started < 1
    assert max(waits) <= 0.01
    # And a wait ends when the pin is let go of from somewhere else
    waits.clear()
    line.edges = lambda timeout: switch.close() or []
    assert switch.edges() == []


def test_edges_come_with_the_kernels_count_and_only_when_asked_for(pins, chips):
    counted = pins.input("GPIO5", HEATER, edges=True)
    chips.requests[0][3].played = [(True, 1_000_000_000, 1), (False, 1_100_000_000, 2), (True, 9_000_000_000, 40)]
    first, second, third = counted.edges(0)
    # A number missing between two edges was lost: the kernel keeps only so many between two reads
    assert (first.count, second.count, third.count) == (1, 2, 40)
    plain = pins.input("GPIO6", HEATER)
    assert chips.requests[1][2]["edges"] is False and plain.read() is False
    with pytest.raises(PinError, match="GPIO6 wasn't asked for with edges=True"):
        plain.edges(0)


def test_a_handle_does_nothing_once_its_let_go_of(pins, chips, tmp_path):
    chip = pwm_chip(tmp_path, 1, "pwm-gpio", gpios=(7, 26, 0))
    relay, button, fan = (
        pins.output("GPIO17", HEATER),
        pins.input("GPIO5", HEATER, edges=True),
        pins.pwm("GPIO26", HEATER),
    )
    fan.set(20, frequency=1000)
    for handle in (relay, button, fan):
        handle.close()
        handle.close()
    said = "was let go of, and can't be used through this any more"
    for use in (relay.on, lambda: relay.value, button.read, lambda: button.edges(0), lambda: fan.set(75), fan.off):
        with pytest.raises(PinError, match=said):
            use()
    # Another device has the pin now, and the old handle can't set it
    theirs = pins.pwm("GPIO26", FAN)
    theirs.set(10, frequency=1000)
    with pytest.raises(PinError, match=said):
        fan.set(90)
    assert (chip / "pwm0/duty_cycle").read_text() == "100000"


def test_only_the_handle_that_has_a_pin_frees_it(pins, chips):
    first = pins.output("GPIO17", HEATER)
    # A device that stopped has its handles closed for it: the kernel's line goes with Mycodo's note of it
    pins.release("id-heater")
    assert chips.requests[0][3].closed
    with pytest.raises(PinError, match="was let go of"):
        first.on()
    second = pins.output("GPIO17", HEATER)
    # A handle from before, closed late, doesn't free what the device has now
    first.close()
    with pytest.raises(PinInUse, match="GPIO17 is used by the output Heater"):
        pins.output("GPIO17", FAN)
    second.close()
    pins.output("GPIO17", FAN)


def test_values_that_cant_be_right_are_refused(pins, tmp_path):
    for debounce in (-1, float("nan"), "soon", True):
        with pytest.raises(PinError, match="A debounce is a number of seconds, 0 or more"):
            pins.input("GPIO5", HEATER, debounce=debounce)
    pins.input("GPIO5", HEATER, debounce=0)
    pwm_chip(tmp_path, 1, "pwm-gpio", gpios=(7, 26, 0))
    fan = pins.pwm("GPIO26", FAN)
    # A cycle of a nanosecond has no room for half of it
    with pytest.raises(PinError, match="GPIO26 can't do 50 % at 1e\\+09 Hz: a cycle is only 1 ns"):
        fan.set(50, frequency=1e9)
    for frequency in (float("inf"), float("nan"), 0, -5):
        with pytest.raises(PinError, match="PWM needs a frequency above 0"):
            fan.set(50, frequency=frequency)
    for duty in (float("nan"), True, "half"):
        with pytest.raises(PinError, match="A duty cycle is from 0 to 100"):
            fan.set(duty, frequency=1000)
    # All off and all on fit any cycle
    fan.set(0, frequency=1e9)
    fan.set(100, frequency=1e9)


def test_which_pwm_chip_is_a_pins_in_the_corners(pins, tmp_path):
    # A second controller of the same kind, which the board's pins aren't on, numbered first
    pwm_chip(tmp_path, 1, "brcm,bcm2835-pwm", channels=(0, 1), reg=0x7E20C800)
    right = pwm_chip(tmp_path, 3, "brcm,bcm2835-pwm", channels=(0, 1), reg=0x7E20C000)
    routed(tmp_path, 12, 18)
    assert find_pwm(CM4.pin("GPIO18"), CM4, tmp_path / "sys", tmp_path) == (right, 0, "hardware")
    # Both pins of one channel routed: it's one channel, and one device's
    pins.pwm("GPIO18", HEATER)
    with pytest.raises(PinInUse) as same:
        pins.pwm("GPIO12", FAN)
    assert str(same.value) == (
        "GPIO12 and GPIO18 are one PWM channel, which the output Heater has: what's set on one is on both"
    )
    pins.output("GPIO5", FAN)


def test_pwm_on_a_system_no_board_file_describes(tmp_path):
    one = [LineInfo("gpio-a", offset, f"PIN_{offset}") for offset in range(8)]
    pwm_chip(tmp_path, 0, "pwm-gpio", gpios=(3, 5, 0))
    pins = Pins(None, PlayedChips(one), sys=tmp_path / "sys", root=tmp_path)
    # With one GPIO chip, a line's number says which pin a software PWM is on
    assert pins.pwm("PIN_5", FAN).kind == "software"
    # What's missing is said without a file of the Raspberry Pi's firmware, and without a command
    with pytest.raises(PwmNotSetUp) as missing:
        pins.pwm("PIN_6", FAN)
    assert missing.value.line is None and "mycodo-admin" not in str(missing.value)
    assert "Mycodo has no description of this board" in str(missing.value)
    # With two chips a number doesn't say which
    two = one + [LineInfo("gpio-b", 5, "OTHER_5")]
    pins = Pins(None, PlayedChips(two), sys=tmp_path / "sys", root=tmp_path)
    with pytest.raises(PwmNotSetUp):
        pins.pwm("PIN_5", FAN)


def test_a_pin_let_go_of_under_a_wait_ends_the_wait_with_nothing(pins, chips, monkeypatch):
    monkeypatch.setattr(gpio, "EDGE_WAIT", 0.01)
    switch = pins.input("GPIO6", HEATER, edges=True)
    line = chips.requests[0][3]

    class RequestReleasedError(Exception):
        """What libgpiod raises for a line that was released under a call."""

    def released(timeout):
        switch.close()
        raise RequestReleasedError("GPIO lines have been released")

    line.edges = released
    assert switch.edges() == []
    # Not let go of by the module, it's said in the handle's own words, as an error a module can catch
    other = pins.input("GPIO5", HEATER, edges=True)
    chips.requests[1][3].edges = lambda timeout: (_ for _ in ()).throw(RequestReleasedError("released"))
    with pytest.raises(PinError, match="GPIO5 was let go of"):
        other.edges(0)
    chips.requests[1][3].get = lambda: (_ for _ in ()).throw(RequestReleasedError("released"))
    with pytest.raises(PinError, match="GPIO5 was let go of"):
        other.read()


def test_a_wait_for_edges_isnt_for_the_daemons_loop(pins, chips):
    on_the_loop = [True]
    switch = pins.input("GPIO6", HEATER, edges=True, on_the_loop=lambda: on_the_loop[0])
    for timeout in (None, 0.5):
        with pytest.raises(PinError, match="edges\\(\\) with a wait is for a plain def method"):
            switch.edges(timeout)
    # What's there already is given without a wait
    chips.requests[0][3].played = [(True, 1_000_000_000, 1)]
    assert [edge.count for edge in switch.edges(0)] == [1]
    on_the_loop[0] = False
    assert switch.edges(0.01) == []


def test_a_software_pwm_on_another_chips_line_isnt_this_boards(tmp_path):
    pins = Pins(CM4, PlayedChips(), sys=tmp_path / "sys", root=tmp_path)
    node = tmp_path / CM4.gpio_node
    node.mkdir(parents=True)
    (node / "phandle").write_bytes(words(7))
    # Line 26 of an expander, and line 5 of the board's own chip
    pwm_chip(tmp_path, 1, "pwm-gpio", gpios=(11, 26, 0))
    mine = pwm_chip(tmp_path, 2, "pwm-gpio", gpios=(7, 5, 0))
    assert find_pwm(CM4.pin("GPIO26"), CM4, tmp_path / "sys", tmp_path) is None
    assert find_pwm(CM4.pin("GPIO5"), CM4, tmp_path / "sys", tmp_path) == (mine, 0, "software")
    fan = pins.pwm("GPIO5", FAN)
    for frequency in ("100", True):
        with pytest.raises(PinError, match="A frequency is a number of cycles per second"):
            fan.set(50, frequency)


def test_two_that_wait_for_one_pins_edges_dont_wait_for_each_other():
    pytest.importorskip("gpiod")
    waits = []

    class Request:
        def wait_edge_events(self, timeout):
            waits.append(timeout)
            # There are some, and then another thread has taken them
            return timeout != 0

        def read_edge_events(self):
            raise AssertionError("This would wait for the next, and nothing could let go of the pin meanwhile")

    assert _LinuxLine(Request(), 17).edges(0.2) == [] and waits == [0.2, 0]
