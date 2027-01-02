"""Texas Instruments ADS1115: measures four voltages, for sensors that answer with one."""

from mycodo.builtin.inputs import _ads1115
from mycodo.module import Input, InputModule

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
        'For a pH or EC probe there\'s an Input of its own, "ADS1115: Generic Analog pH/EC", which can be calibrated '
        "with solutions. Both can use the same ADS1115.",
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
    "options": _ads1115.OPTIONS,
}


class ADS1115(Input):
    def setup(self) -> None:
        self.adc = _ads1115.Converter(self.bus.i2c(), self.options, self.sleep)

    def measure(self) -> dict[int, float]:
        read = {channel: self.adc.volts(channel) for channel in sorted(self.measurements)}
        self.problem(_ads1115.beyond(self.adc, [channel for channel, (_, too_far) in read.items() if too_far]))
        return {channel: volts for channel, (volts, _) in read.items()}
