"""A duty cycle, published to an MQTT topic: a dimmer, a fan's speed."""

from mycodo.builtin.outputs._mqtt import BROKER, DELIVERY, DEPENDENCIES, MqttPublisher, filled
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
        *DELIVERY,
    ],
}


class MqttDutyCycle(MqttPublisher):
    async def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        duty = amount if amount is not None else 100.0 if state == "on" else 0.0
        await self.publish(filled(self.options.payload, duty=duty, seconds=duration))
