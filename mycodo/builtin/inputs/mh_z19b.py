"""Winsen MH-Z19B: carbon dioxide, over a serial port."""

from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "mh_z19b",
    "name": "MH-Z19B",
    "manufacturer": "Winsen",
    "description": "Carbon dioxide, over a serial port.",
    "guide": [
        "Connect the sensor's TX to the computer's RX, and its RX to the computer's TX. Its TX and RX work with the "
        "3.3 volts of a Raspberry Pi, but the sensor itself needs 5 volts.",
        "After it gets power it needs 3 minutes to warm up. What it gives before that isn't the CO2 of the air.",
        "It drifts over the months. There are two ways to correct that: calibrate it at least every 6 months, or let "
        "it do so by itself, which only works where it's in fresh air every day.",
    ],
    "links": {
        "product": "https://www.winsen-sensor.com/sensors/co2-sensor/mh-z19b.html",
        "datasheet": "https://www.winsen-sensor.com/d/files/MH-Z19B.pdf",
    },
    "interfaces": ["uart", "usb"],
    "measurements": [{"channel": 0, "kind": "co2", "unit": "ppm", "range": [0, 10000]}],
    "options": [
        {
            "id": "uart",
            "type": "uart",
            "required": True,
            "help": "The sensor always uses a baud rate of 9600. For a USB adapter, a name that begins with "
            "/dev/serial/by-id/ stays the same when other adapters are plugged in.",
        },
        {
            "id": "abc_enable",
            "type": "boolean",
            "label": "Automatic Baseline Correction",
            "default": False,
            "help": "Every 24 hours the sensor corrects itself, as if it had been in fresh air (400 ppm) in that "
            "time. It suits homes, schools and offices that are aired each day. Leave it off in a greenhouse or "
            "wherever CO2 is added: the values would become wrong. A new sensor has this on, and Mycodo turns it off "
            "unless you turn it on here.",
        },
        {
            "id": "measure_range",
            "type": "select",
            "label": "Measurement Range",
            "choices": [
                {"value": "1000", "label": "0 to 1000 ppm"},
                {"value": "2000", "label": "0 to 2000 ppm"},
                {"value": "3000", "label": "0 to 3000 ppm"},
                {"value": "5000", "label": "0 to 5000 ppm"},
                {"value": "10000", "label": "0 to 10000 ppm"},
            ],
            "default": "5000",
            "required": True,
            "help": "The sensor is set to this when the Input starts. Winsen names 2000, 5000 and 10000 ppm, and 10000 "
            "only for newer sensors. The others may not work with every sensor.",
        },
    ],
    "commands": [
        {
            "id": "calibrate_zero_point",
            "label": "Calibrate Zero Point",
            "help": "Sets the sensor to 400 ppm, which is about what the air outdoors has. It has to have been on in "
            "that air for more than 20 minutes.",
            "confirm": "Is the sensor in air with 400 ppm, and has it been for more than 20 minutes?",
        },
        {
            "id": "calibrate_span_point",
            "label": "Calibrate Span Point",
            "help": "Sets the sensor to a higher CO2. This is rarely needed, and only right if you can make air with "
            "exactly that much CO2. Calibrate the zero point first, and then leave the sensor in this air for more "
            "than 20 minutes.",
            "confirm": "Is the sensor in air with exactly this CO2, and has it been for more than 20 minutes?",
            "advanced": True,
            "fields": [
                {
                    "id": "span_point_value_ppmv",
                    "type": "integer",
                    "label": "Span Point",
                    "unit": "ppm",
                    "min": 1000,
                    "max": 10000,
                    "default": 2000,
                    "required": True,
                    "help": "The CO2 of the air around the sensor. Winsen recommends 2000 ppm, and at least 1000.",
                }
            ],
        },
    ],
}

START = 0xFF
READ, ZERO_POINT, SPAN_POINT, BASELINE, RANGE = 0x86, 0x87, 0x88, 0x79, 0x99
LENGTH = 9
# Seconds a measurement is waited for, and an answer to any other command. By the datasheet there's none to those, but
# many sensors give one. It takes about 10 ms at 9600 baud
ANSWER_WITHIN, REST_WITHIN = 1.0, 0.2


def checksum(data: bytes) -> int:
    """Of all the bytes between the first and the last one."""
    return -sum(data) & 0xFF


def command(code: int, data: bytes = b"") -> bytes:
    """What's sent to the sensor: the first byte, its number (always 1), the command, 5 bytes and the checksum."""
    body = bytes([0x01, code]) + data.ljust(5, b"\x00")
    return bytes([START]) + body + bytes([checksum(body)])


class MHZ19B(Input):
    def setup(self) -> None:
        self.port = self.bus.uart()
        # Whether the sensor has the settings. They're sent again after it didn't answer: it may have had no power
        self.is_set = False

    def measure(self) -> dict[int, float]:
        if not self.is_set:
            self._tell(BASELINE, b"\xa0" if self.options.abc_enable else b"")
            # In the last two of the five bytes, as the datasheet has it since version 1.5. Before, it had the first two
            self._tell(RANGE, bytes(3) + int(self.options.measure_range).to_bytes(2, "big"))
        # Only once it's known that the sensor is there
        self.is_set = False
        co2 = self._read()
        self.is_set = True
        return {0: float(co2)}

    def calibrate_zero_point(self) -> str:
        return self._calibrate(ZERO_POINT, 400)

    def calibrate_span_point(self, span_point_value_ppmv: int) -> str:
        return self._calibrate(SPAN_POINT, span_point_value_ppmv, span_point_value_ppmv.to_bytes(2, "big"))

    def _calibrate(self, code: int, to: int, data: bytes = b"") -> str:
        # The sensor doesn't say whether it did it, so at least it's known to be there
        before = self._read()
        self._tell(code, data)
        return (
            f"The sensor was told to calibrate to {to} ppm. It measured {before} ppm before, and doesn't say whether "
            "it worked: look at its next values"
        )

    def _read(self) -> int:
        """The CO2 in ppm."""
        self._send(READ)
        answer = self.port.read(LENGTH, ANSWER_WITHIN)
        if not answer:
            raise ModuleError(
                "The MH-Z19B didn't answer. Check that it has 5 volts, and that its TX goes to the computer's RX and "
                "its RX to the computer's TX"
            )
        if len(answer) < LENGTH or answer[0] != START or answer[1] != READ or answer[8] != checksum(answer[1:8]):
            raise ModuleError(f"The MH-Z19B's answer wasn't a valid one: {answer.hex(' ')}")
        return int.from_bytes(answer[2:4], "big")

    def _tell(self, code: int, data: bytes = b"") -> None:
        """A command whose answer, if there's one, means nothing."""
        self._send(code, data)
        self.port.read(LENGTH, REST_WITHIN)

    def _send(self, code: int, data: bytes = b"") -> None:
        # What came of an earlier answer isn't taken for this one's
        self.port.clear()
        self.port.write(command(code, data))
