"""Texas Instruments ADS1115: measures four voltages, for sensors that answer with one."""

from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "ads1115",
    "name": "ADS1115",
    "manufacturer": "Texas Instruments",
    "description": "Four voltages, each between its pin and ground. It's how a sensor with an analog output is "
    "connected to a Raspberry Pi, which can't measure a voltage itself.",
    "guide": [
        "To record what a voltage stands for, such as a pressure or the moisture of soil, use the Rescale link beside "
        "its measurement. Turn off the measurements of pins that nothing is connected to: they pick up voltages from "
        "around them, and each one takes time.",
    ],
    "links": {
        "datasheet": "https://cdn-shop.adafruit.com/datasheets/ads1115.pdf",
        "product": "https://www.adafruit.com/product/1085",
    },
    "interfaces": ["i2c"],
    "period": 15,
    "measurements": [
        {"channel": channel, "kind": "electrical_potential", "unit": "volt", "name": f"Channel {channel}"}
        for channel in range(4)
    ],
    "options": [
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
    ],
}

VALUE, CONFIGURATION = 0x00, 0x01
# Measure once, at 128 a second, with the alert pin unused. In the first bit's place, whether it's done
ONCE = 0b1_000_000_1_100_00011
DONE = 0x8000
MEASURE_TIME = 0.009
# The gain's bits, and the voltage at the end of its range
GAINS = {0: (0, 6.144), 1: (1, 4.096), 2: (2, 2.048), 4: (3, 1.024), 8: (4, 0.512), 16: (5, 0.256)}
LOWEST, HIGHEST = -32768, 32767


class ADS1115(Input):
    def setup(self) -> None:
        self.adc = self.bus.i2c()
        # It can't say what it is, but this fails if nothing answers
        self.adc.read_register(CONFIGURATION, 2)

    def measure(self) -> dict[int, float]:
        bits, reach = GAINS[self.options.adc_gain]
        count = self.options.measurements_for_average
        values, beyond = {}, []
        for channel in sorted(self.measurements):
            read = [self._read(channel, bits) for _ in range(count)]
            values[channel] = sum(read) / count * reach / 32768
            if HIGHEST in read or LOWEST in read:
                beyond.append(str(channel))
        self.problem(
            f"The voltage is beyond ±{reach} V on channel {', '.join(beyond)}. Choose a Gain with a larger range"
            if beyond
            else ""
        )
        return values

    def _read(self, channel: int, gain: int) -> int:
        """One measurement of the voltage between a pin and ground, from -32768 to 32767."""
        self.adc.write_register(CONFIGURATION, (ONCE | (0b100 + channel) << 12 | gain << 9).to_bytes(2, "big"))
        for _ in range(10):
            self.sleep(MEASURE_TIME)
            if int.from_bytes(self.adc.read_register(CONFIGURATION, 2), "big") & DONE:
                return int.from_bytes(self.adc.read_register(VALUE, 2), "big", signed=True)
        raise ModuleError("The ADS1115 didn't finish its measurement")
