"""Sensirion SCD40 and SCD41: carbon dioxide, temperature and humidity."""

import time

from mycodo.builtin.inputs._sensirion import command, read
from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "scd4x",
    "name": "SCD4x (40, 41)",
    "manufacturer": "Sensirion",
    "description": "Carbon dioxide, temperature and humidity, with the dew point and the vapor pressure deficit "
    "worked out from the last two.",
    "guide": [
        "The sensor measures every 5 seconds by itself, and its newest value is recorded each period.",
        "It drifts over the years. There are two ways to correct that: calibrate it now and then in air whose CO2 you "
        "know, or let it do so by itself, which only works where it's in fresh air at least once a week.",
    ],
    "links": {
        "datasheet": "https://sensirion.com/media/documents/48C4B7FB/64C134E7/Sensirion_SCD4x_Datasheet.pdf",
        "product": ["https://www.adafruit.com/product/5187", "https://www.adafruit.com/product/5190"],
    },
    "interfaces": ["i2c"],
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "co2", "unit": "ppm", "range": [0, 40000]},
        {"channel": 1, "kind": "temperature", "unit": "celsius", "range": [-10, 60]},
        {"channel": 2, "kind": "humidity", "unit": "percent", "range": [0, 100]},
        {
            "channel": 3,
            "kind": "dewpoint",
            "unit": "celsius",
            "help": "The temperature at which this air would begin to form dew.",
        },
        {
            "channel": 4,
            "kind": "vapor_pressure_deficit",
            "unit": "pascal",
            "help": "How strongly this air draws water from leaves: higher in warm, dry air.",
        },
    ],
    "options": [
        {
            "id": "i2c",
            "type": "i2c",
            "addresses": ["0x62"],
            "default": {"address": "0x62"},
            "required": True,
        },
        {
            "id": "temperature_offset",
            "type": "number",
            "label": "Temperature Offset",
            "unit": "°C",
            "min": 0,
            "max": 20,
            "default": 4,
            "required": True,
            "help": "How much warmer the sensor is than the air, from its own heat. It's taken off the temperature, "
            "and the humidity is corrected to match. If it reads 1 °C too warm, add 1 here. It doesn't affect the CO2.",
        },
        {
            "id": "altitude",
            "type": "integer",
            "label": "Altitude",
            "unit": "m",
            "min": 0,
            "max": 3000,
            "default": 0,
            "required": True,
            "help": "Above sea level. Air is thinner higher up, and the CO2 reads too low without this.",
        },
        {
            "id": "self_calibration_enabled",
            "type": "boolean",
            "label": "Automatic Self-Calibration",
            "default": False,
            "help": "The sensor takes the lowest CO2 of about a week for fresh air (400 ppm). Leave it off in a room "
            "that's never aired that well, or where CO2 is added: it would read lower and lower.",
        },
        {
            "id": "persist_settings",
            "type": "boolean",
            "label": "Persist Settings",
            "default": True,
            "help": "The sensor keeps the three settings above when it has no power. They're only written to it when "
            "they changed, as its memory lasts for about 2000 times.",
        },
    ],
    "commands": [
        {
            "id": "co2_calibration",
            "label": "Calibrate CO2",
            "help": "Sets the sensor to the CO2 that it's in now. It has to have measured there for at least 3 "
            "minutes, in air that stays the same.",
            "confirm": "Calibrate the sensor to this concentration?",
            "fields": [
                {
                    "id": "co2_concentration",
                    "type": "integer",
                    "label": "CO2 Concentration",
                    "unit": "ppm",
                    "min": 1,
                    "max": 40000,
                    "default": 400,
                    "required": True,
                    "help": "Of the air around the sensor. Outdoors it's a little more than 400.",
                }
            ],
        }
    ],
}

START, STOP, READY, READ, LOAD, SAVE = 0x21B1, 0x3F86, 0xE4B8, 0xEC05, 0x3646, 0x3615
CALIBRATE = 0x362F
# The commands that read and that write each setting
OFFSET, ALTITUDE, SELF_CALIBRATION = (0x2318, 0x241D), (0x2322, 0x2427), (0x2313, 0x2416)
# Seconds the sensor needs for these, and for any other command
STOP_TIME, LOAD_TIME, SAVE_TIME, CALIBRATE_TIME, COMMAND_TIME = 0.5, 0.03, 0.8, 0.4, 0.001
# Seconds a value is waited for. There's a new one every 5
READY_WITHIN = 10
# Seconds it has to have measured before it's calibrated
SETTLED_AFTER = 180


class SCD4x(Input):
    def setup(self) -> None:
        self.sensor = self.bus.i2c()
        # It may still be measuring from before, and takes no settings then
        self._send(STOP, takes=STOP_TIME)
        # What it has in its memory, so that only what's different is written there
        self._send(LOAD, takes=LOAD_TIME)
        changed = False
        for (reads, writes), value in (
            (OFFSET, round(self.options.temperature_offset * 65535 / 175)),
            (ALTITUDE, self.options.altitude),
            (SELF_CALIBRATION, int(self.options.self_calibration_enabled)),
        ):
            if self._ask(reads, 1)[0] != value:
                self._send(writes, value)
                changed = True
        if changed and self.options.persist_settings:
            self._send(SAVE, takes=SAVE_TIME)
        self._start()

    def teardown(self) -> None:
        self._send(STOP, takes=STOP_TIME)

    def measure(self) -> dict[int, float]:
        for _ in range(READY_WITHIN * 2):
            # The lowest 11 bits are 0 while there's no new value
            if self._ask(READY, 1)[0] & 0x07FF:
                break
            self.sleep(0.5)
            if self.stopping:
                raise ModuleError("The device was stopped while the SCD4x was measuring")
        else:
            # It doesn't measure by itself after it's been without power
            self.setup()
            raise ModuleError(
                f"The SCD4x had no value for {READY_WITHIN} seconds, as after losing its power. It was started again"
            )
        co2, raw_temperature, raw_humidity = self._ask(READ, 3)
        temperature = -45 + 175 * raw_temperature / 65535
        humidity = 100 * raw_humidity / 65535
        values = {0: float(co2), 1: temperature, 2: humidity}
        # Without any humidity these two have no meaning
        if humidity > 0:
            values[3] = self.calc.dewpoint(temperature, humidity)
            values[4] = self.calc.vapor_pressure_deficit(temperature, humidity)
        return values

    def co2_calibration(self, co2_concentration: int) -> str:
        """The command: the CO2 around the sensor is this much."""
        measured_for = time.monotonic() - self.started
        if measured_for < SETTLED_AFTER:
            raise ModuleError(
                "The sensor has to measure for 3 minutes before it's calibrated. "
                f"Try again in {round(SETTLED_AFTER - measured_for) + 1} seconds"
            )
        self._send(STOP, takes=STOP_TIME)
        try:
            self._send(CALIBRATE, co2_concentration, takes=CALIBRATE_TIME)
            correction = read(self.sensor, 1, "SCD4x")[0]
        finally:
            self._start()
        if correction == 0xFFFF:
            raise ModuleError("The sensor couldn't calibrate itself, and nothing was changed")
        return f"Calibrated to {co2_concentration} ppm: a correction of {correction - 0x8000:+d} ppm"

    def _start(self) -> None:
        self._send(START)
        self.started = time.monotonic()

    def _send(self, code: int, *values: int, takes: float = COMMAND_TIME) -> None:
        self.sensor.write(command(code, *values))
        # Not self.sleep(), which doesn't wait while the device is stopped: the sensor needs this time then, too
        time.sleep(takes)

    def _ask(self, code: int, count: int) -> list[int]:
        self._send(code)
        return read(self.sensor, count, "SCD4x")
