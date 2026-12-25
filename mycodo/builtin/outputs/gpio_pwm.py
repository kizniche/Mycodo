"""One pin of the board with PWM: a dimmer, a fan, a motor driver."""

from mycodo.module import Output, OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "gpio_pwm",
    "name": "GPIO pin: PWM",
    "manufacturer": "Mycodo",
    "description": "Sets how much of the time one pin of the board is on, from 0 to 100 %, many times a second.",
    "interfaces": ["gpio"],
    "channels": [{"channel": 0, "type": "pwm"}],
    "options": [
        {"id": "pin", "type": "gpio_pin", "label": "Pin", "can": "pwm", "required": True},
        {
            "id": "frequency",
            "type": "number",
            "label": "Frequency",
            "unit": "hertz",
            "default": 1000,
            "min": 0.1,
            "max": 1000000,
            "help": "Cycles per second. What a load takes is in its datasheet: a fan often wants 25000.",
        },
        {
            "id": "invert",
            "type": "boolean",
            "label": "Inverted",
            "default": False,
            "help": "For a load that's fully on while the pin is low.",
        },
    ],
}


class GpioPwm(Output):
    def setup(self) -> None:
        self.pwm = self.bus.pwm()

    def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        duty = float(amount or 0.0) if state != "off" else 0.0
        self.pwm.set(100.0 - duty if self.options.invert else duty, self.options.frequency)
