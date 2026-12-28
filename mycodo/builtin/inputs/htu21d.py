"""TE Connectivity HTU21D and HTU21D-F: humidity and temperature."""

from mycodo.module import Input, InputModule, ModuleError, NoAnswer

MODULE: InputModule = {
    "kind": "input",
    "id": "htu21d",
    "name": "HTU21D",
    "manufacturer": "TE Connectivity",
    "description": "Humidity and temperature, with the dew point and the vapor pressure deficit worked out from them.",
    "links": {
        "datasheet": "https://cdn-shop.adafruit.com/datasheets/1899_HTU21D.pdf",
        "manufacturer": "https://www.te.com/usa-en/product-CAT-HSC0004.html",
        "product": "https://www.adafruit.com/product/1899",
    },
    "interfaces": ["i2c"],
    "period": 15,
    "measurements": [
        # Its ranges by the datasheet: a sensor that's soaked reads up to 118 %
        {"channel": 0, "kind": "temperature", "unit": "celsius", "range": [-40, 125]},
        {"channel": 1, "kind": "humidity", "unit": "percent", "range": [-6, 118]},
        {
            "channel": 2,
            "kind": "dewpoint",
            "unit": "celsius",
            "help": "The temperature at which this air would begin to form dew.",
        },
        {
            "channel": 3,
            "kind": "vapor_pressure_deficit",
            "unit": "pascal",
            "help": "How strongly this air draws water from leaves: higher in warm, dry air.",
        },
    ],
    "options": [
        # The sensor has this one address
        {"id": "i2c", "type": "i2c", "addresses": ["0x40"], "default": {"address": "0x40"}, "required": True},
    ],
}

# Commands. The two measurements are asked for without the sensor holding the bus while it
# measures, so other devices on the bus aren't kept waiting.
MEASURE_TEMPERATURE, MEASURE_HUMIDITY, RESET = 0xF3, 0xF5, 0xFE
# Seconds the sensor takes at most: a reset, and each measurement at the resolution it starts with
RESET_TIME, TEMPERATURE_TIME, HUMIDITY_TIME = 0.015, 0.050, 0.016
# The last two bits of a value aren't part of it: they say which measurement it is
STATUS = 0x03
# Percent of humidity to add for every degree the sensor is below 25 °C
TEMPERATURE_COEFFICIENT = -0.15


class HTU21D(Input):
    def setup(self) -> None:
        self.sensor = self.bus.i2c()
        self.sensor.write([RESET])
        self.sleep(RESET_TIME)

    def measure(self) -> dict[int, float]:
        temperature = -46.85 + 175.72 * self._value(MEASURE_TEMPERATURE, TEMPERATURE_TIME) / 65536
        humidity = -6 + 125 * self._value(MEASURE_HUMIDITY, HUMIDITY_TIME) / 65536
        # The sensor reads a little differently away from 25 °C: the datasheet's correction
        humidity += (25 - temperature) * TEMPERATURE_COEFFICIENT
        values = {0: temperature, 1: humidity}
        # The sensor can read a little outside 0 to 100 %, where these two have no meaning
        if 0 < humidity <= 100:
            values[2] = self.calc.dewpoint(temperature, humidity)
            values[3] = self.calc.vapor_pressure_deficit(temperature, humidity)
        return values

    def _value(self, command: int, takes: float) -> int:
        """Ask for a measurement and read it: 16 bits, of which the last two aren't part of the value."""
        self.sensor.write([command])
        self.sleep(takes)
        answer = self._read_when_ready()
        # Three zeros pass the checksum, and are what a line stuck low reads as
        if crc8(answer[:2]) != answer[2] or not any(answer):
            raise ModuleError(
                "What came from the HTU21D's address isn't a value (its checksum doesn't fit): "
                "check the wiring, and that the device there is an HTU21D"
            )
        return int.from_bytes(answer[:2], "big") & ~STATUS

    def _read_when_ready(self) -> bytes:
        """The sensor doesn't answer until its measurement is done."""
        for _ in range(10):
            try:
                answer: bytes = self.sensor.read(3)
            except NoAnswer:
                self.sleep(0.01)
            else:
                return answer
        raise ModuleError("The HTU21D didn't finish its measurement")


def crc8(data: bytes) -> int:
    """The sensor's checksum: CRC-8 with the polynomial x^8 + x^5 + x^4 + 1, starting from 0."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc << 1) ^ 0x131 if crc & 0x80 else crc << 1
    return crc & 0xFF
