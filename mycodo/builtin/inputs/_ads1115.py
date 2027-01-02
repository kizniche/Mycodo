"""What the Inputs on an ADS1115 have in common: its settings, and how a voltage is read."""

from collections.abc import Callable
from typing import Any

from mycodo.module import I2C, ModuleError

OPTIONS: Any = [
    {
        "id": "i2c",
        "type": "i2c",
        "addresses": ["0x48", "0x49", "0x4A", "0x4B"],
        "default": {"address": "0x48"},
        "required": True,
    },
    {
        "id": "adc_gain",
        "type": "select",
        "label": "Gain",
        "choices": [
            {"value": 0, "label": "2/3 (±6.144 V)"},
            {"value": 1, "label": "1 (±4.096 V)"},
            {"value": 2, "label": "2 (±2.048 V)"},
            {"value": 4, "label": "4 (±1.024 V)"},
            {"value": 8, "label": "8 (±0.512 V)"},
            {"value": 16, "label": "16 (±0.256 V)"},
        ],
        "default": 1,
        "help": "How large a voltage can be measured. Choose the smallest range that your sensor stays within, for "
        "the finest steps. A pin never takes more than the ADS1115's own supply, whatever is chosen here.",
    },
    {
        "id": "measurements_for_average",
        "type": "integer",
        "label": "Measurements to Average",
        "min": 1,
        "max": 100,
        "default": 5,
        "required": True,
        "help": "More of them give a steadier value and take longer: about a hundredth of a second each, for every "
        "channel.",
    },
]

VALUE, CONFIGURATION = 0x00, 0x01
# Measure once, at 128 a second, with the alert pin unused. In the first bit's place, whether it's done
ONCE = 0b1_000_000_1_100_00011
DONE = 0x8000
# The pin and the gain
WHICH = 0x7E00
MEASURE_TIME = 0.009
# How often it's looked whether it's done, and how often it's measured anew after something else told it to do another
LOOKS, TRIES = 10, 5
# The gain's bits, and the voltage at the end of its range
GAINS = {0: (0, 6.144), 1: (1, 4.096), 2: (2, 2.048), 4: (3, 1.024), 8: (4, 0.512), 16: (5, 0.256)}
LOWEST, HIGHEST = -32768, 32767


class Converter:
    """An ADS1115 on the bus."""

    def __init__(self, device: I2C, options: Any, sleep: Callable[[float], None]) -> None:
        self._device, self._sleep = device, sleep
        self._gain, self.reach = GAINS[options.adc_gain]
        self._count = options.measurements_for_average
        # It can't say what it is, but this fails if nothing answers
        device.read_register(CONFIGURATION, 2)

    def volts(self, channel: int) -> tuple[float, bool]:
        """The voltage between a pin and ground, and whether it may be beyond what the gain can measure."""
        read = [self._read(channel) for _ in range(self._count)]
        return sum(read) / self._count * self.reach / 32768, HIGHEST in read or LOWEST in read

    def _read(self, channel: int) -> int:
        """One measurement, from -32768 to 32767."""
        asked = ONCE | (0b100 + channel) << 12 | self._gain << 9
        for _ in range(TRIES):
            # Two Inputs can use one ADS1115. While it measures for one of them it takes no other order, but shows it as
            # its own, so the other one has to wait
            with self._device.held():
                self._device.write_register(CONFIGURATION, asked.to_bytes(2, "big"))
                is_now = self._when_done()
                value = int.from_bytes(self._device.read_register(VALUE, 2), "big", signed=True)
            # And this is for a program that isn't Mycodo's
            if is_now & WHICH == asked & WHICH:
                return value
        raise ModuleError("The ADS1115 is kept busy by something else that uses it")

    def _when_done(self) -> int:
        for _ in range(LOOKS):
            self._sleep(MEASURE_TIME)
            is_now = int.from_bytes(self._device.read_register(CONFIGURATION, 2), "big")
            if is_now & DONE:
                return is_now
        raise ModuleError("The ADS1115 didn't finish its measurement")


def beyond(converter: Converter, channels: list[int]) -> str:
    """What a user is told of these channels, whose voltages are too high or too low. Nothing without any."""
    if not channels:
        return ""
    return (
        f"The voltage is beyond ±{converter.reach} V on channel {', '.join(map(str, channels))}. Choose a Gain with a "
        "larger range"
    )
