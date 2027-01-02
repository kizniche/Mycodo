"""What each pin is set to do now, and whether it's high or low: read without taking or changing any.

Linux tells who has a pin, but not the level of one that nobody has, and taking it to read it would change how
it's set. Raspberry Pi's own ``pinctrl`` (in Raspberry Pi OS since Bookworm) reads the chip's registers instead.
Only its ``get`` is used here, which changes nothing.
"""

import re
import shutil
import subprocess
from dataclasses import dataclass

from mycodo.boards import Board

PROGRAM = "pinctrl"
TIMEOUT = 3.0
# A line of `pinctrl get`:   3: a0    pu | hi // GPIO3 = SCL1
_LINE = re.compile(r"^\s*(\d+):\s+(\S+)[^|]*\|\s*(hi|lo|--)\s*//\s*\S+\s*=\s*(.+?)\s*$")


@dataclass(frozen=True)
class Level:
    # None for a pin that nothing can be read from, as one that's set to do nothing
    high: bool | None
    # "input", "output", "none", or the part of the chip the pin belongs to now: SDA1, TXD0, SPI0_MOSI
    function: str


def levels(board: Board, program: str = PROGRAM) -> dict[str, Level]:
    """Each pin of a Raspberry Pi, by the board's name for it. Empty for another board and where the program isn't."""
    path = shutil.which(program)
    if path is None or not board.chip.startswith("pinctrl-") or not board.pins:
        return {}
    numbers = ",".join(str(pin.line) for pin in board.pins)
    try:
        done = subprocess.run([path, "get", numbers], capture_output=True, text=True, timeout=TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return {}
    return read(board, done.stdout) if done.returncode == 0 else {}


def read(board: Board, said: str) -> dict[str, Level]:
    """What ``pinctrl get`` wrote, by the board's names for its pins. A line that isn't understood is left out."""
    names = {pin.line: pin.name for pin in board.pins}
    found = {}
    for line in said.splitlines():
        matched = _LINE.match(line)
        if matched and (name := names.get(int(matched.group(1)))):
            found[name] = Level({"hi": True, "lo": False}.get(matched.group(3)), matched.group(4))
    return found
