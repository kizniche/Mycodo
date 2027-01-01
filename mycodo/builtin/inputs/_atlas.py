"""What Atlas Scientific's EZO boards have in common: they're sent text and answer with text, over I2C or serial."""

import contextlib
import time
from typing import Any, ClassVar

from mycodo.module import Input, Module, ModuleError, NoAnswer, SetupError

# The first byte of an answer
DONE, WRONG, WORKING, NOTHING = 1, 2, 254, 255
# Seconds a board needs for a command. These take longer than the others
TAKES, TAKES_LONGER = 0.3, {"R": 0.9, "CAL": 0.9}
LONGEST_ANSWER = 40
# Seconds for a whole answer over serial
LONGEST_WAIT = 3.0
# The strings of a calibration that are asked for at most. A board has about ten
STRINGS = 50
# What a board says over serial besides its answers: an answer's end, and what it makes of its supply and its restarts
END, REFUSED, LAST_STRING = "*OK", "*ER", "*DONE"
STOP = "X"
# What a sensor answers instead of a value while it's warming up
WARMING_UP = "*warm"

INTERFACES: Any = ["i2c", "uart", "usb"]
GUIDE = (
    "The board comes set to serial (UART). Connect it to a serial port, or to USB with an adapter such as Atlas "
    "Scientific's own. To use it over I2C instead, switch it: connect it over serial once and press Set I2C Address, "
    "or use the jumper as the datasheet says."
)


def compensation(of: str, otherwise: str) -> Any:
    """The options for a reading that depends on a temperature."""
    return [
        {
            "id": "temperature_comp_meas",
            "type": "measurement",
            "label": "Temperature Compensation: Measurement",
            "kinds": ["temperature"],
            "help": f"The temperature of the {of}, which the reading depends on. The board is told it before each "
            f"measurement. Without one, it goes by {otherwise}.",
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


COMPENSATION: Any = compensation("water", "25 °C, or by what was set with the command below")

LED: Any = {
    "id": "led",
    "type": "select",
    "label": "LED Mode",
    "choices": [
        {"value": "on", "label": "Always On"},
        {"value": "off", "label": "Always Off"},
        {"value": "measure", "label": "Only On During Measure"},
    ],
    "default": "on",
    "required": True,
}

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


def point(command: str, label: str, says: str, field: dict[str, Any]) -> Any:
    """A command that calibrates to a value."""
    return {"id": command, "label": label, "help": says, "fields": [field | {"type": "number", "required": True}]}


def connection(default: str) -> Any:
    """How the board is connected, and where it is. Any address can be chosen, since a board can be given another."""
    return [
        {
            "id": "connection",
            "type": "select",
            "label": "Connection",
            "choices": [{"value": "i2c", "label": "I2C"}, {"value": "uart", "label": "Serial or USB"}],
            "default": "i2c",
            "required": True,
        },
        {
            "id": "i2c",
            "type": "i2c",
            "addresses": [f"0x{number:02x}" for number in range(0x08, 0x78)],
            "default": {"address": default},
            "required": True,
            "show_if": {"option": "connection", "equals": "i2c"},
        },
        {
            "id": "uart",
            "type": "uart",
            "required": True,
            "show_if": {"option": "connection", "equals": "uart"},
            "help": "For USB, a name that begins with /dev/serial/by-id/ stays the same when other adapters are "
            "plugged in. The boards come set to a baud rate of 9600.",
        },
    ]


def set_address(default: str) -> Any:
    return {
        "id": "set_i2c_address",
        "label": "Set I2C Address",
        "help": "Gives the board another address, to have two of a kind on one bus. Over serial, it also switches the "
        "board to I2C. Select the new address in the settings above afterwards: until then, this Input can't reach "
        "the board.",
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


class Silent(ModuleError):
    """A board on a serial port didn't answer."""


class Board:
    """A board on an I2C bus."""

    def __init__(self, device: Any, name: str) -> None:
        self.device, self.name = device, name

    def start(self) -> None:
        """Nothing is needed over I2C."""

    def send(self, command: str) -> None:
        """Send a command that the board restarts with, and doesn't answer any more."""
        self.device.write(command.encode("ascii"))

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

    def setting(self, name: str) -> list[str]:
        """What the board has for a setting: it answers ``Cal,?`` with ``?Cal,2``."""
        return [part.strip() for part in self.ask(f"{name},?").split(",")[1:]]


class SerialBoard(Board):
    """A board on a serial port. It answers with lines, and with ``*OK`` after them."""

    def start(self) -> None:
        """Have it speak only when it's asked, and say when an answer is complete."""
        # One that sleeps is woken by the first command, and doesn't carry it out
        with contextlib.suppress(ModuleError):
            self.ask("C,0")
        # Before anything else that's waited for: with this off, no answer has an end
        self.ask("*OK,1")
        self.ask("C,0")

    def send(self, command: str) -> None:
        self.device.write(f"{command}\r".encode("ascii"))

    def ask(self, command: str) -> str:
        self.device.clear()
        self.send(command)
        answer = ""
        until = time.monotonic() + LONGEST_WAIT
        while (left := until - time.monotonic()) > 0:
            line: str = self.device.read_until(b"\r", left).decode("ascii", "replace").strip()
            if line == END:
                return answer
            if line == LAST_STRING or (command == STOP and line.startswith(LAST_STRING)):
                # A pump also says so by itself, with the volume, when it has given all of it. An end that follows
                # isn't to be taken for that of the next command
                self.device.read_until(b"\r", TAKES)
                return line
            if line == REFUSED:
                raise ModuleError(f"The {self.name} board doesn't take the command {command}")
            if line and (not line.startswith("*") or line.lower() == WARMING_UP):
                answer = line
        raise Silent(
            f"The {self.name} board gave no answer to {command}. Check the port and the baud rate, that the board's TX "
            "goes to RX and its RX to TX, and that it's set to serial: one that's set to I2C has a blue light"
        )


def factory_or_own(points: list[str]) -> str:
    """The calibration of a board that comes with one, which one of a user's own is used instead of."""
    own = {"1": "the zero point", "2": "the high point", "3": "the zero and the high point"}
    if not points or points[0] not in own:
        return "The factory's calibration is used"
    return f"Your calibration of {own[points[0]]} is used"


class AtlasDevice(Module):
    """A device on one of the boards, which says ``kind`` of itself when it's asked what it is."""

    kind = ""

    def setup(self) -> None:
        if self.options.connection == "uart":
            self.board: Board = SerialBoard(self.bus.uart(), self.kind)
            self.board.start()
        else:
            self.board = Board(self.bus.i2c(), self.kind)
        says = self.board.ask("i").split(",")
        if len(says) < 2 or says[1].strip().upper() != self.kind.upper():
            raise SetupError(f"The board there isn't for {self.kind}: it answered {','.join(says)!r}")

    def calibrate(self, command: str) -> str:
        self.board.ask(command)
        return self.calibration()

    def calibration(self) -> str:
        """What a user is told of the board's calibration."""
        points = self.board.setting("Cal")
        if not points or points[0] == "0":
            return "Not calibrated"
        return f"Calibrated at {points[0]} point{'' if points[0] == '1' else 's'}"

    def clear_calibrate(self) -> str:
        return self.calibrate("Cal,clear")

    def set_i2c_address(self, new_i2c_address: str) -> str:
        address = int(new_i2c_address, 16)
        if not 0x08 <= address <= 0x77:
            raise ModuleError("An I2C address is from 0x08 to 0x77")
        # It restarts with the new address, and doesn't answer at this one any more
        self.board.send(f"I2C,{address}")
        return f"The board's address is 0x{address:02x} now. Select I2C and that address in this Input's settings"


class AtlasInput(AtlasDevice, Input):
    """An Input for one of the boards."""

    # For a board that gives several values: what it calls each, in the order it gives them, and its channel here.
    # None is for one that isn't recorded here
    gives: ClassVar[dict[str, int | None]] = {}

    def setup(self) -> None:
        super().setup()
        if self.gives:
            self.turn_on({name: self._records(name) for name in self.gives})
        if hasattr(self.options, "led"):
            self.board.ask("L,1" if self.options.led == "on" else "L,0")

    def turn_on(self, values: dict[str, bool]) -> None:
        """Have the board give these values, and not those: it only gives the ones that are turned on in it."""
        on = [name.upper() for name in self.board.setting("O")]
        wrong = [name for name in values if values[name] != (name.upper() in on)]
        # On first: it always has one that way
        for name in sorted(wrong, key=lambda name: values[name], reverse=True):
            self.board.ask(f"O,{name},{int(values[name])}")

    def _records(self, name: str) -> bool:
        return self.gives[name] in self.measurements

    def measure(self) -> dict[int, float]:
        channels = [channel for name, channel in self.gives.items() if channel is not None and self._records(name)]
        if self.gives and not channels:
            return {}
        if hasattr(self.options, "temperature_comp_meas"):
            self.compensate()
        return dict(zip(channels or [0], self.values(len(channels) or 1), strict=True))

    def values(self, count: int) -> list[float]:
        """Have it measure. Besides the values, a board can name one of them in its answer."""
        flashes = getattr(self.options, "led", None) == "measure"
        if flashes:
            self.board.ask("L,1")
        try:
            answer = self.board.ask("R")
        finally:
            if flashes:
                self.board.ask("L,0")
        names = {name.upper() for name in self.gives}
        try:
            found = [float(part) for part in answer.split(",") if part.strip().upper() not in names]
        except ValueError:
            found = []
        if len(found) != count:
            what = "which isn't a value" if count == 1 else f"and not with {count} values"
            raise ModuleError(f"The {self.kind} board answered {answer!r}, {what}")
        return found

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

    def compensation_temp_set(self, compensation_temp_c: float) -> str:
        self.board.ask(f"T,{compensation_temp_c:.2f}")
        return f"The board goes by {', '.join(self.board.setting('T'))} °C"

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
        with contextlib.suppress(NoAnswer, Silent):
            self.board.ask(f"Import,{strings[-1]}")
        time.sleep(2)
        return f"Imported. {self.calibration()}"
