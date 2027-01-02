"""The boards Mycodo knows, how a system is recognized as one, and what a board file has to hold."""

import pytest

from mycodo import boards
from mycodo.boards import BoardError, choose, recognize


def system(tmp_path, *names):
    """A system whose device tree calls it these names."""
    folder = tmp_path / "proc/device-tree"
    folder.mkdir(parents=True)
    (folder / "compatible").write_bytes(b"".join(name.encode() + b"\0" for name in names))
    return tmp_path


def test_the_boards_there_are_files_for():
    known = boards.boards()
    assert sorted(known) == [
        "raspberry_pi_3",
        "raspberry_pi_4",
        "raspberry_pi_5",
        "raspberry_pi_cm4",
        "raspberry_pi_zero_2_w",
    ]
    # A chip is known by its label: its number isn't the same from one kernel to the next
    assert {board.id: board.chip for board in known.values()} == {
        "raspberry_pi_3": "pinctrl-bcm2835",
        "raspberry_pi_zero_2_w": "pinctrl-bcm2835",
        "raspberry_pi_4": "pinctrl-bcm2711",
        "raspberry_pi_cm4": "pinctrl-bcm2711",
        "raspberry_pi_5": "pinctrl-rp1",
    }
    # Only the one Mycodo was run on says so
    assert [board.id for board in known.values() if board.tested] == ["raspberry_pi_cm4"]
    # No two boards answer to one name
    names = [name for board in known.values() for name in board.compatible]
    assert len(names) == len(set(names))


def test_the_40_pin_header():
    board = boards.boards()["raspberry_pi_4"]
    assert len(board.pins) == 28 and [pin.line for pin in board.pins] == list(range(28))
    assert all(pin.name == f"GPIO{pin.line}" for pin in board.pins)
    headers = [pin.header for pin in board.pins]
    assert len(set(headers)) == 28 and all(1 <= header <= 40 for header in headers)
    # The power and ground pins of the header aren't GPIOs
    assert sorted((*headers, *board.power)) == list(range(1, 41))
    by_kind = {name: [number for number, kind in board.power.items() if kind == name] for name in board.power.values()}
    assert by_kind == {"3.3 V": [1, 17], "5 V": [2, 4], "Ground": [6, 9, 14, 20, 25, 30, 34, 39]}
    by_name = {pin.name: pin for pin in board.pins}
    assert (by_name["GPIO17"].header, by_name["GPIO2"].header, by_name["GPIO21"].header) == (11, 3, 40)
    assert by_name["GPIO2"].also == "I2C1 SDA" and by_name["GPIO17"].also == ""
    # The two pins a HAT's ID chip is on aren't offered
    assert [pin.name for pin in board.pins if pin.reserved] == ["GPIO0", "GPIO1"]
    # Found whatever the case it's typed in
    assert board.pin(" gpio17 ") is by_name["GPIO17"] and board.pin("GPIO99") is None


def test_which_pins_the_hardware_pwm_comes_out_of():
    board = boards.boards()["raspberry_pi_cm4"]
    routed = {pin.name: (pin.pwm_channel, pin.pwm_function) for pin in board.pins if pin.pwm_channel is not None}
    # Two channels, each on one of two pins: 4 selects it on 12 and 13 (Alt0), 2 on 18 and 19 (Alt5)
    assert routed == {"GPIO12": (0, 4), "GPIO13": (1, 4), "GPIO18": (0, 2), "GPIO19": (1, 2)}
    assert board.pwm_compatible == "brcm,bcm2835-pwm"
    assert board.pwm_routed == "proc/device-tree/soc/gpio@7e200000/pwm_pins/brcm,pins"
    # The controller's address: the Pi 4 and the CM4 have a second one of the same kind
    assert board.pwm_reg == 0x7E20C000
    assert board.gpio_node == "proc/device-tree/soc/gpio@7e200000"
    # Not described for the Pi 5 until someone has checked it there
    five = boards.boards()["raspberry_pi_5"]
    assert five.pwm_compatible is None and not any(pin.pwm_channel is not None for pin in five.pins)


@pytest.mark.parametrize(
    "names, board",
    [
        (("raspberrypi,4-compute-module", "brcm,bcm2711"), "raspberry_pi_cm4"),
        (("raspberrypi,4-model-b", "brcm,bcm2711"), "raspberry_pi_4"),
        (("raspberrypi,400", "brcm,bcm2711"), "raspberry_pi_4"),
        (("raspberrypi,3-model-b-plus", "brcm,bcm2837"), "raspberry_pi_3"),
        (("raspberrypi,model-zero-2-w", "brcm,bcm2837"), "raspberry_pi_zero_2_w"),
        (("raspberrypi,5-model-b", "brcm,bcm2712"), "raspberry_pi_5"),
    ],
)
def test_a_system_is_recognized_by_what_its_device_tree_calls_it(tmp_path, names, board):
    assert recognize(system(tmp_path, *names)).id == board


def test_a_system_no_file_describes(tmp_path):
    # Another board with a device tree, and a PC, which has none
    assert recognize(system(tmp_path / "other", "radxa,rock-5b", "rockchip,rk3588")) is None
    assert recognize(tmp_path / "pc") is None


def test_the_settings_can_name_the_board(tmp_path):
    cm4 = system(tmp_path, "raspberrypi,4-compute-module")
    assert choose(None, cm4).id == "raspberry_pi_cm4"
    assert choose("raspberry_pi_5", cm4).id == "raspberry_pi_5"
    # "none" for a board whose pins Mycodo shouldn't take from a file
    assert choose("none", cm4) is None
    with pytest.raises(BoardError, match="There's no board called pi4. The boards: raspberry_pi_3, .*, or none"):
        choose("pi4", cm4)


def test_a_board_file_that_cant_be_used_says_what_is_wrong(tmp_path):
    file = tmp_path / "mine.toml"
    file.write_text('name = "Mine"\ncompatible = ["me,mine"]\npins = "raspberry_pi_40pin"\n', encoding="utf-8")
    with pytest.raises(BoardError, match="mine.toml isn't a board file Mycodo can use: KeyError\\('gpio_chip'\\)"):
        boards._load(file)
    file.write_text("name = \n", encoding="utf-8")
    with pytest.raises(BoardError, match="mine.toml can't be read"):
        boards._load(file)
    file.write_text(
        'name = "Mine"\ncompatible = ["me,mine"]\ngpio_chip = "chip"\npins = "raspberry_pi_40pin"\n'
        '[pwm]\ncompatible = "x"\n[pwm.pins]\nGPIO99 = { channel = 0, function = 4 }\n',
        encoding="utf-8",
    )
    with pytest.raises(BoardError, match="names pins the board doesn't have: GPIO99"):
        boards._load(file)
    file.write_text(
        'name = "Mine"\ncompatible = ["me,mine"]\ngpio_chip = "chip"\npins = "no_such_pins"\n', encoding="utf-8"
    )
    with pytest.raises(BoardError, match="no_such_pins.toml can't be read"):
        boards._load(file)
