"""On and off, published to an MQTT topic."""

from mycodo.builtin.outputs._mqtt import BROKER, CONNECTION, DELIVERY, DEPENDENCIES, MqttPublisher, filled
from mycodo.module import ModuleError, OutputModule

MODULE: OutputModule = {
    "kind": "output",
    "id": "mqtt_on_off",
    "name": "MQTT: on and off",
    "manufacturer": "Mycodo",
    "description": "Publishes a payload for on and one for off to an MQTT topic, for a device that listens to it "
    "(Tasmota, ESPHome, Shelly, Zigbee2MQTT).",
    "interfaces": ["network"],
    "dependencies": DEPENDENCIES,
    "channels": [{"channel": 0, "type": "on_off"}],
    "options": [
        *BROKER,
        {
            "id": "payload_on",
            "type": "text",
            "label": "Payload for on",
            "default": "on",
            "required": True,
            "help": "What the device takes for on, as its manual has it: on, ON, 1 or a JSON text.",
        },
        {"id": "payload_off", "type": "text", "label": "Payload for off", "default": "off", "required": True},
        {
            "id": "payload_on_for",
            "type": "text",
            "label": "Payload for on for a time",
            "help": "Sent in place of the payload for on when it's on for a time, with {seconds} for the "
            "time. A device that can time itself then goes off even if the off is lost.",
        },
        *DELIVERY,
        *CONNECTION,
    ],
}


class MqttOnOff(MqttPublisher):
    @classmethod
    def validate(cls, options: object) -> None:
        on, off = getattr(options, "payload_on", None), getattr(options, "payload_off", None)
        if on is not None and on == off:
            raise ModuleError("The payloads for on and off are different, or the device can't tell them apart")

    async def set(
        self, channel: int, state: str | None = None, amount: float | None = None, duration: float | None = None
    ) -> None:
        if state != "on":
            payload = self.options.payload_off
        elif duration is not None and self.options.payload_on_for:
            payload = filled(self.options.payload_on_for, seconds=duration)
        else:
            payload = self.options.payload_on
        await self.publish(payload)

    def heard(self, text: str) -> bool | None:
        if text == self.options.payload_on.strip():
            return True
        if text == self.options.payload_off.strip():
            return False
        return None
