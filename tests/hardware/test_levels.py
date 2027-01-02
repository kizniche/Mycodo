"""What pinctrl says of each pin. Its text is as Raspberry Pi OS Bookworm writes it on a Compute Module 4."""

import subprocess

from mycodo import boards
from mycodo.hardware import levels as module
from mycodo.hardware.levels import Level, levels, read

CM4 = boards.boards()["raspberry_pi_cm4"]
SAID = """\
 0: ip    pu | hi // ID_SDA/GPIO0 = input
 3: a0    pu | hi // GPIO3 = SCL1
 9: a0    pd | lo // GPIO9 = SPI0_MISO
17: op dh pd | hi // GPIO17 = output
18: op -- pn | lo // GPIO18 = output
22: no    pd | -- // GPIO22 = none
42: op -- pn | lo // STATUS_LED_G_CLK/GPIO42 = output
something it may say one day
"""


def test_what_it_writes_is_understood():
    assert read(CM4, SAID) == {
        "GPIO0": Level(True, "input"),
        "GPIO3": Level(True, "SCL1"),
        "GPIO9": Level(False, "SPI0_MISO"),
        "GPIO17": Level(True, "output"),
        "GPIO18": Level(False, "output"),
        # Set to do nothing, it's neither. One that's no pin of the board isn't there.
        "GPIO22": Level(None, "none"),
    }


def test_it_only_gets_and_a_system_without_it_says_nothing(monkeypatch):
    asked, answers = [], [0]

    def run(command, **how):
        asked.append(command)
        if isinstance(answers[-1], Exception):
            raise answers[-1]
        return subprocess.CompletedProcess(command, answers[-1], SAID, "")

    monkeypatch.setattr(module.subprocess, "run", run)
    monkeypatch.setattr(module.shutil, "which", lambda program: f"/usr/bin/{program}")
    assert levels(CM4)["GPIO3"].function == "SCL1"
    assert asked == [["/usr/bin/pinctrl", "get", ",".join(str(number) for number in range(28))]]
    for wrong in (1, OSError("no"), subprocess.TimeoutExpired("pinctrl", 3)):
        answers.append(wrong)
        assert levels(CM4) == {}
    # Not on another board, and not where the program isn't
    asked.clear()
    answers.append(0)
    assert levels(boards.Board("generic", "This system", (), "", CM4.pins)) == {}
    monkeypatch.setattr(module.shutil, "which", lambda program: None)
    assert levels(CM4) == {} and asked == []
