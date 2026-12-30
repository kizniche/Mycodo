"""A duty cycle, published to an MQTT topic: a dimmer, a fan's speed."""

import math

from mycodo.builtin.outputs._mqtt import BROKER, CONNECTION, DELIVERY, DEPENDENCIES, MqttPublisher, filled
from mycodo.module import OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "mqtt_duty_cycle",
    "name": "MQTT: duty cycle",
    "manufacturer": "Mycodo",
    "description": "Publishes a duty cycle from 0 to 100 to an MQTT topic, for a dimmer or a fan that listens to it.",
    "interfaces": ["network"],
    "dependencies": DEPENDENCIES,
    "channels": [{"channel": 0, "type": "pwm"}],
    "options": [
        *BROKER,
        {
            "id": "payload",
            "type": "text",
            "label": "Payload",
            "default": "{duty}",
            "required": True,
            "help": "{duty} is the duty cycle, from 0 to 100, and {seconds} the time it's on for, if any: "
            'such as {"brightness": {duty}}.',
        },
        {
            "id": "round",
            "type": "select",
            "label": "Round to a whole number",
            "choices": [
                {"value": "no", "label": "No"},
                {"value": "near", "label": "To the nearest"},
                {"value": "up", "label": "Up"},
                {"value": "down", "label": "Down"},
            ],
            "default": "no",
            "help": "For a device that takes no 33.3.",
        },
        {
            "id": "invert",
            "type": "boolean",
            "label": "Inverted",
            "default": False,
            "help": "Publishes 100 minus the duty cycle, for a device that's fully on at 0.",
        },
        *DELIVERY,
        *CONNECTION,
    ],
}


ROUNDS = {"near": lambda duty: math.floor(duty + 0.5), "up": math.ceil, "down": math.floor}


class MqttDutyCycle(MqttPublisher):
    # The duty cycle that was asked for last, and what was published for it
    asked: tuple[float, float] | None = None

    async def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        duty = amount if amount is not None else 100.0 if state == "on" else 0.0
        sent = 100.0 - duty if self.options.invert else duty
        if self.options.round in ROUNDS:
            # Not up for what's only a whole number by the computer's arithmetic: 100 - 0.1 - 0.9
            sent = float(ROUNDS[self.options.round](round(sent, 6)))
        self.asked = (duty, sent)
        await self.publish(filled(self.options.payload, duty=sent, seconds=duration))

    def heard(self, text: str) -> bool | float | None:
        said = super().heard(text)
        if said is None:
            return None
        if self.asked is not None and math.isclose(said, self.asked[1], abs_tol=0.01):
            # Rounded or not, it's at what it was asked for
            return self.asked[0]
        return 100.0 - said if self.options.invert else said
