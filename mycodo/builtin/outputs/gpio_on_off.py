"""One pin of the board, on and off: a relay, a solid state relay, a transistor."""

from mycodo.module import Output, OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "gpio_on_off",
    "name": "GPIO pin: on and off",
    "manufacturer": "Mycodo",
    "description": "Switches one pin of the board on and off, for a relay or anything else a pin can drive.",
    "interfaces": ["gpio"],
    "channels": [{"channel": 0, "type": "on_off"}],
    "options": [
        {"id": "pin", "type": "gpio_pin", "label": "Pin", "required": True},
        {
            "id": "on_level",
            "type": "select",
            "label": "On is",
            "choices": ["high", "low"],
            "default": "high",
            "help": "The level of the pin that switches what's connected on. Many relay boards switch on at low.",
        },
    ],
}


class GpioOnOff(Output):
    def setup(self) -> None:
        # Taken as it is: a relay that's on stays on until Mycodo says what it starts as
        self.pin = self.bus.output_pin(active_low=self.options.on_level == "low")

    def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        self.pin.set(state == "on")

    def get(self, channel: int) -> bool:
        return bool(self.pin.value)
