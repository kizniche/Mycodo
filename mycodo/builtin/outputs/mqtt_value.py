"""A value, published to an MQTT topic: a setpoint, a volume, a position."""

from mycodo.builtin.outputs._mqtt import BROKER, CONNECTION, DELIVERY, DEPENDENCIES, MqttPublisher, filled
from mycodo.module import ModuleError, OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "mqtt_value",
    "name": "MQTT: a value",
    "manufacturer": "Mycodo",
    "description": "Publishes a number to an MQTT topic, for a device that takes a setpoint, a volume or a "
    "position. Off publishes 0, or another value.",
    "interfaces": ["network"],
    "dependencies": DEPENDENCIES,
    "channels": [{"channel": 0, "type": "amount", "level": "level"}],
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
        {
            "id": "off_value",
            "type": "number",
            "label": "Off Value",
            "default": 0,
            "required": True,
            "help": "What's published when it's switched off.",
        },
        {
            "id": "level",
            "type": "boolean",
            "label": "Publish it again after a restart",
            "default": False,
            "help": "For a setpoint or a position: the value is published again when this Output is started again, "
            "as after a change of its settings. Not for a volume, which would be given twice.",
        },
        *DELIVERY,
        *CONNECTION,
    ],
}


class MqttValue(MqttPublisher):
    async def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        if amount is None:
            if state == "on":
                raise ModuleError("A value is published: say which")
            amount = self.options.off_value
        await self.publish(filled(self.options.payload, value=amount, seconds=duration))

    def heard(self, text: str) -> bool | float | None:
        said = super().heard(text)
        # At its value for off, it's off
        return False if said == self.options.off_value and said is not None else said
