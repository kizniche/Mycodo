"""Texas Instruments TMP006: the temperature of what's in front of it, measured from its infrared light."""

import math

from mycodo.module import Input, InputModule, ModuleError, SetupError

MODULE: InputModule = {
    "kind": "input",
    "id": "tmp006",
    "name": "TMP006",
    "manufacturer": "Texas Instruments",
    "description": "The temperature of an object in front of the sensor, without touching it, "
    "and the temperature of the sensor itself.",
    "links": {
        "datasheet": "https://cdn-shop.adafruit.com/datasheets/tmp006.pdf",
        "product": "https://www.adafruit.com/product/1296",
    },
    "interfaces": ["i2c"],
    "period": 15,
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "celsius", "name": "Object", "help": "What the sensor looks at."},
        {
            "channel": 1,
            "kind": "temperature",
            "unit": "celsius",
            "name": "Die",
            "range": [-40, 125],
            "help": "The sensor itself.",
        },
    ],
    "options": [
        {
            "id": "i2c",
            "type": "i2c",
            "addresses": ["0x40", "0x41", "0x42", "0x43", "0x44", "0x45", "0x46", "0x47"],
            "default": {"address": "0x40"},
            "required": True,
        },
        {
            "id": "samples",
            "type": "select",
            "label": "Samples averaged",
            "choices": [1, 2, 4, 8, 16],
            "default": 16,
            "help": "More samples give a steadier value and take longer: a quarter of a second each.",
        },
    ],
}

# Registers
VOLTAGE, DIE_TEMPERATURE, CONFIGURATION, MANUFACTURER, DEVICE = 0x00, 0x01, 0x02, 0xFE, 0xFF
# Configuration: measuring, and how many samples go into one value
MEASURING, READY = 0x7000, 0x0080
SAMPLES = {1: 0x0000, 2: 0x0200, 4: 0x0400, 8: 0x0600, 16: 0x0800}
# What the two identity registers hold: "TI", and the TMP006
IDENTITY = (0x5449, 0x0067)
# Seconds one sample takes
SAMPLE_TIME = 0.25

# From the sensor's voltage to the object's temperature: the coefficients of TI's user guide
# for the TMP006 (SBOU107), as Adafruit's TMP006 library has them
A1, A2 = 1.75e-3, -1.678e-5
B0, B1, B2 = -2.94e-5, -5.7e-7, 4.63e-9
C2 = 13.4
S0 = 6.4e-14
T_REFERENCE = 298.15
KELVIN = 273.15


class TMP006(Input):
    def setup(self) -> None:
        self.sensor = self.bus.i2c()
        found = (self._register(MANUFACTURER), self._register(DEVICE))
        if found != IDENTITY:
            raise SetupError(
                f"The device at 0x{self.sensor.address:02x} on I2C bus {self.sensor.bus} isn't a TMP006: "
                f"it says it's {found[0]:04x}:{found[1]:04x}"
            )
        self.sensor.write_register(CONFIGURATION, (MEASURING | SAMPLES[self.options.samples]).to_bytes(2, "big"))

    def measure(self) -> dict[int, float]:
        self._wait_for_a_value()
        # The die temperature is in the upper 14 bits, in steps of 1/32 of a degree
        die = (self._register(DIE_TEMPERATURE, signed=True) >> 2) / 32
        # In steps of 156.25 nanovolts
        voltage = self._register(VOLTAGE, signed=True) * 156.25e-9
        return {0: object_temperature(voltage, die), 1: die}

    def _register(self, register: int, signed: bool = False) -> int:
        return int.from_bytes(self.sensor.read_register(register, 2), "big", signed=signed)

    def _wait_for_a_value(self) -> None:
        """A value takes as long as its samples: right after the sensor is started there isn't one yet."""
        waited, longest = 0.0, self.options.samples * SAMPLE_TIME + 1.0
        while not self._register(CONFIGURATION) & READY:
            if self.stopping:
                raise ModuleError("The device was stopped while the TMP006 was measuring")
            if waited >= longest:
                raise ModuleError(f"The TMP006 had no value ready after {longest:g} seconds")
            self.sleep(0.1)
            waited += 0.1


def object_temperature(voltage: float, die: float) -> float:
    """The temperature of the object in celsius, from the thermopile's voltage and the die's temperature in celsius."""
    die_kelvin = die + KELVIN
    difference = die_kelvin - T_REFERENCE
    sensitivity = S0 * (1 + A1 * difference + A2 * difference**2)
    offset = B0 + B1 * difference + B2 * difference**2
    seebeck = (voltage - offset) + C2 * (voltage - offset) ** 2
    fourth_power = die_kelvin**4 + seebeck / sensitivity
    if fourth_power < 0:
        raise ModuleError("The TMP006's reading doesn't work out to a temperature")
    return math.sqrt(math.sqrt(fourth_power)) - KELVIN
