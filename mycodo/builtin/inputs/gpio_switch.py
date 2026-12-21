"""A switch, a contact or a float on a pin: its state recorded when it changes, at the kernel's own time
of the change. What Mycodo 8's rpi_gpio_state and rpi_edge did, without reading the pin every period."""

import time
from datetime import UTC, datetime, timedelta

from mycodo.module import Input, InputModule

MODULE: InputModule = {
    "kind": "input",
    "id": "gpio_switch",
    "name": "GPIO pin: switch",
    "manufacturer": "Mycodo",
    "description": "Records whether a switch, a door contact or a float switch on a pin is closed, when it "
    "opens or closes: 1 for on, 0 for off.",
    "interfaces": ["gpio"],
    "listens": True,
    "measurements": [{"channel": 0, "kind": "gpio_state", "unit": "bool", "name": "State", "on_change": True}],
    "options": [
        {"id": "pin", "type": "gpio_pin", "label": "Pin", "required": True},
        {
            "id": "pull",
            "type": "select",
            "label": "Pin's resistor",
            "choices": ["up", "down", "none"],
            "default": "up",
            "help": "Up for a switch between the pin and ground, down for one between the pin and 3.3 V, "
            "none for a circuit that has its own resistor.",
        },
        {
            "id": "on_level",
            "type": "select",
            "label": "On is",
            "choices": ["low", "high"],
            "default": "low",
            "help": "The pin's level when the switch is on. Low for a switch to ground with the resistor up.",
        },
        {
            "id": "debounce",
            "type": "number",
            "label": "Debounce",
            "default": 0.02,
            "min": 0,
            "max": 1,
            "unit": "seconds",
            "help": "How long a level has to last to count: a mechanical switch bounces for a few "
            "thousandths of a second when it's switched.",
        },
    ],
}


class GpioSwitch(Input):
    def setup(self) -> None:
        options = self.options
        self.pin = self.bus.input_pin(
            pull=options.pull, debounce=options.debounce or None, active_low=options.on_level == "low", edges=True
        )

    def listen(self) -> None:
        # What it is when it starts, and then each change, at the time the kernel saw it
        on = self.pin.read()
        self.store({0: 1.0 if on else 0.0})
        while not self.stopping:
            edges = self.pin.edges()
            if not edges:
                continue
            # The kernel's clock against the wall clock, for the time of each change
            monotonic, wall = time.monotonic(), datetime.now(UTC)
            for edge in edges:
                if edge.rising == on:
                    # A change back that the kernel's debounce or a lost edge left out: no change of state
                    continue
                on = edge.rising
                self.store({0: 1.0 if on else 0.0}, wall - timedelta(seconds=max(0.0, monotonic - edge.seconds)))

    def teardown(self) -> None:
        pin = getattr(self, "pin", None)
        if pin is not None:
            pin.close()
