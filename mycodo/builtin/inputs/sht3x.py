"""Sensirion SHT30, SHT31 and SHT35: humidity and temperature."""

from mycodo.builtin.inputs._sensirion import command, read_when_ready
from mycodo.module import Input, InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "sht3x",
    "name": "SHT3x (30, 31, 35)",
    "manufacturer": "Sensirion",
    "description": "Humidity and temperature, with the dew point and the vapor pressure deficit worked out from them. "
    "It has a heater that can dry it after condensation.",
    "links": {
        "datasheet": "https://cdn-shop.adafruit.com/product-files/2857/"
        "Sensirion_Humidity_SHT3x_Datasheet_digital-767294.pdf",
        "product": "https://www.adafruit.com/product/2857",
    },
    "interfaces": ["i2c"],
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "celsius", "range": [-40, 125]},
        {"channel": 1, "kind": "humidity", "unit": "percent", "range": [0, 100]},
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
        {
            "id": "i2c",
            "type": "i2c",
            "addresses": ["0x44", "0x45"],
            "default": {"address": "0x44"},
            "required": True,
        },
        {
            "id": "heater",
            "type": "boolean",
            "label": "Enable Heater",
            "default": False,
            "help": "Warms the sensor by a few degrees now and then, so that condensation evaporates. For air that's "
            "close to 100 %, where a wet sensor stays at 100 % long after the air is drier.",
        },
        {
            "id": "heater_seconds",
            "type": "number",
            "label": "Heater On Seconds",
            "min": 0.1,
            "max": 20,
            "default": 1,
            "required": True,
            "show_if": {"option": "heater", "equals": True},
            "help": "The sensor is still warm for a moment afterwards. Keep this well below the time between two "
            "measurements, or the next one is too warm and too dry.",
        },
        {
            "id": "heater_measurements",
            "type": "integer",
            "label": "Heater On Period",
            "min": 1,
            "max": 100000,
            "default": 10,
            "required": True,
            "show_if": {"option": "heater", "equals": True},
            "help": "After how many measurements it's turned on, over and over.",
        },
    ],
}

# One measurement at its most exact, without the sensor holding the bus while it measures
MEASURE, RESET, HEATER_ON, HEATER_OFF = 0x2400, 0x30A2, 0x306D, 0x3066
# Seconds a reset and a measurement take at most
RESET_TIME, MEASURE_TIME = 0.002, 0.016


class SHT3x(Input):
    def setup(self) -> None:
        self.sensor = self.bus.i2c()
        # Turns the heater off, too
        self.sensor.write(command(RESET))
        self.sleep(RESET_TIME)
        self.measured = 0

    def measure(self) -> dict[int, float]:
        self.sensor.write(command(MEASURE))
        self.sleep(MEASURE_TIME)
        raw_temperature, raw_humidity = read_when_ready(self, self.sensor, 2, "SHT3x")
        temperature = -45 + 175 * raw_temperature / 65535
        humidity = 100 * raw_humidity / 65535
        values = {0: temperature, 1: humidity}
        # Without any humidity these two have no meaning
        if humidity > 0:
            values[2] = self.calc.dewpoint(temperature, humidity)
            values[3] = self.calc.vapor_pressure_deficit(temperature, humidity)
        self._dry()
        return values

    def _dry(self) -> None:
        """Every so many measurements the heater is on for a while. After a measurement, so the next isn't warmed."""
        if not self.options.heater:
            return
        self.measured += 1
        if self.measured < self.options.heater_measurements:
            return
        self.measured = 0
        self.sensor.write(command(HEATER_ON))
        try:
            self.sleep(self.options.heater_seconds)
        finally:
            self.sensor.write(command(HEATER_OFF))
