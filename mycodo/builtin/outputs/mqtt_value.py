"""A value, published to an MQTT topic: a setpoint, a volume, a position."""

from mycodo.builtin.outputs._mqtt import BROKER, DELIVERY, DEPENDENCIES, MqttPublisher, filled
from mycodo.module import ModuleError, OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "mqtt_value",
    "name": "MQTT: a value",
    "manufacturer": "Mycodo",
    "description": "Publishes a number to an MQTT topic, for a device that takes a setpoint, a volume or a "
    "position. Off publishes 0.",
    "interfaces": ["network"],
    "dependencies": DEPENDENCIES,
    "channels": [{"channel": 0, "type": "amount"}],
    "options": [
        *BROKER,
        {
            "id": "payload",
            "type": "text",
            "label": "Payload",
            "default": "{value}",
            "required": True,
            "help": '{value} is the value, and {seconds} the time it\'s on for, if any: such as {"volume": {value}}.',
        },
        *DELIVERY,
    ],
}


class MqttValue(MqttPublisher):
    async def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        if amount is None:
            if state == "on":
                raise ModuleError("A value is published: say which")
            amount = 0.0
        await self.publish(filled(self.options.payload, value=amount, seconds=duration))
