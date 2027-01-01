"""What Atlas Scientific's EZO boards have in common: they're sent text and answer with text, over I2C."""

import contextlib
import time
from typing import Any

from mycodo.module import Input, ModuleError, NoAnswer, SetupError

# The first byte of an answer
DONE, WRONG, WORKING, NOTHING = 1, 2, 254, 255
# Seconds a board needs for a command. These take longer than the others
TAKES, TAKES_LONGER = 0.3, {"R": 0.9, "CAL": 0.9}
LONGEST_ANSWER = 40
# The strings of a calibration that are asked for at most. A board has about ten
STRINGS = 50

COMPENSATION: list[Any] = [
    {
        "id": "temperature_comp_meas",
        "type": "measurement",
        "label": "Temperature Compensation: Measurement",
        "kinds": ["temperature"],
        "help": "The temperature of the water, which the reading depends on. The board is told it before each "
        "measurement. Without one, it goes by 25 °C, or by what was set with the command below.",
    },
    {
        "id": "max_age",
        "type": "duration",
        "label": "Temperature Compensation: Max Age",
        "min": 1,
        "default": 120,
        "required": True,
        "show_if": {"option": "temperature_comp_meas", "given": True},
        "help": "An older temperature isn't used. The Input says so, and goes on with the last one.",
    },
]

SET_TEMPERATURE: Any = {
    "id": "compensation_temp_set",
    "label": "Set Temperature Compensation",
    "help": "The temperature of the calibration solution, for a calibration. The board forgets it without power.",
    "fields": [
        {
            "id": "compensation_temp_c",
            "type": "number",
            "label": "Compensation Temperature",
            "unit": "°C",
            "min": -20,
            "max": 200,
            "default": 25,
            "required": True,
        }
    ],
}

CLEAR: Any = {
    "id": "clear_calibrate",
    "label": "Clear Calibration",
    "help": "The board forgets its calibration. Do this before a new one.",
    "confirm": "Clear the board's calibration?",
}

KEEP_CALIBRATION: Any = [
    {
        "id": "calibration_export",
        "label": "Export Calibration",
        "help": "Shows the board's calibration as text, to keep or to give to another board.",
        "advanced": True,
    },
    {
        "id": "calibration_import",
        "label": "Import Calibration",
        "help": "Gives the board a calibration that was exported. It restarts when it has all of it.",
        "advanced": True,
        "fields": [{"id": "calibration_import_str", "type": "text", "label": "Calibration String", "required": True}],
    },
]


def address(default: str) -> Any:
    """Where the board is. Any address can be chosen, since a board can be given another one."""
    return {
        "id": "i2c",
        "type": "i2c",
        "addresses": [f"0x{number:02x}" for number in range(0x08, 0x78)],
        "default": {"address": default},
        "required": True,
    }


def set_address(default: str) -> Any:
    return {
        "id": "set_i2c_address",
        "label": "Set I2C Address",
        "help": "Gives the board another address, to have two of a kind on one bus. Select the new one in the settings "
        "above afterwards: until then, this Input can't reach the board.",
        "advanced": True,
        "fields": [
            {
                "id": "new_i2c_address",
                "type": "text",
                "label": "New I2C Address",
                "pattern": "0x[0-7][0-9a-fA-F]",
                "default": default,
                "required": True,
                "help": "From 0x08 to 0x77.",
            }
        ],
    }


class Board:
    """A board on an I2C bus."""

    def __init__(self, device: Any, name: str) -> None:
        self.device, self.name = device, name

    def ask(self, command: str) -> str:
        """Send a command, and the board's answer when it has one."""
        self.device.write(command.encode("ascii"))
        takes = TAKES_LONGER.get(command.partition(",")[0].upper(), TAKES)
        for _ in range(5):
            # Not the module's own sleep(), which doesn't wait while the device is stopped: the board needs the time
            time.sleep(takes)
            answer = bytes(self.device.read(LONGEST_ANSWER))
            if answer[0] != WORKING:
                break
            takes = TAKES
        if answer[0] == DONE:
            # The highest bit of a character can arrive set on a Raspberry Pi, and none of them has it
            return bytes(byte & 0x7F for byte in answer[1:].partition(b"\x00")[0]).decode("ascii").strip()
        if answer[0] == WRONG:
            raise ModuleError(f"The {self.name} board doesn't take the command {command}")
        if answer[0] in (WORKING, NOTHING):
            raise ModuleError(f"The {self.name} board gave no answer to {command}")
        raise ModuleError(
            f"What came from the {self.name} board's address isn't an answer: "
            "check the wiring, and that the device there is an Atlas Scientific board"
        )

    def number(self, command: str) -> float:
        answer = self.ask(command)
        try:
            return float(answer)
        except ValueError:
            raise ModuleError(f"The {self.name} board answered {answer!r}, which isn't a value") from None

    def setting(self, name: str) -> list[str]:
        """What the board has for a setting: it answers ``Cal,?`` with ``?Cal,2``."""
        return [part.strip() for part in self.ask(f"{name},?").split(",")[1:]]


class AtlasInput(Input):
    """An Input for one of the boards, which says ``kind`` of itself when it's asked what it is."""

    kind = ""

    def setup(self) -> None:
        self.board = Board(self.bus.i2c(), self.kind)
        says = self.board.ask("i").split(",")
        if len(says) < 2 or says[1].strip().upper() != self.kind.upper():
            raise SetupError(f"The board there isn't for {self.kind}: it answered {','.join(says)!r}")

    def compensate(self) -> None:
        """Tell the board the temperature of the water, where a measurement of it was selected."""
        chosen = self.options.temperature_comp_meas
        if not chosen:
            return
        temperature = self.latest(chosen, self.options.max_age)
        if temperature is None:
            self.problem("There's no recent temperature for the compensation. The last one is used until there is")
            return
        self.board.ask(f"T,{temperature:.2f}")
        self.problem("")

    def calibrate(self, command: str) -> str:
        self.board.ask(command)
        return self.calibration()

    def calibration(self) -> str:
        """What a user is told of the board's calibration."""
        points = self.board.setting("Cal")
        return f"Calibrated at {points[0]} points" if points and points[0] != "0" else "Not calibrated"

    def compensation_temp_set(self, compensation_temp_c: float) -> str:
        self.board.ask(f"T,{compensation_temp_c:.2f}")
        return f"The board goes by {', '.join(self.board.setting('T'))} °C"

    def clear_calibrate(self) -> str:
        return self.calibrate("Cal,clear")

    def calibration_export(self) -> str:
        strings: list[str] = []
        for _ in range(STRINGS):
            part = self.board.ask("Export")
            if part.upper() == "*DONE":
                return ",".join(strings)
            strings.append(part)
        raise ModuleError("The board didn't come to an end with its calibration")

    def calibration_import(self, calibration_import_str: str) -> str:
        strings = [part.strip() for part in calibration_import_str.split(",") if part.strip()]
        if len(strings) < 2:
            raise ModuleError("That isn't an exported calibration: it has several parts, with commas between them")
        for part in strings[:-1]:
            self.board.ask(f"Import,{part}")
        # It restarts as soon as it has the last one, and may not get to answer
        with contextlib.suppress(NoAnswer):
            self.board.ask(f"Import,{strings[-1]}")
        time.sleep(2)
        return f"Imported. {self.calibration()}"

    def set_i2c_address(self, new_i2c_address: str) -> str:
        address = int(new_i2c_address, 16)
        if not 0x08 <= address <= 0x77:
            raise ModuleError("An I2C address is from 0x08 to 0x77")
        # It restarts with the new address, and doesn't answer at this one any more
        self.board.device.write(f"I2C,{address}".encode("ascii"))
        return f"The board's address is 0x{address:02x} now. Select it in this Input's settings"
