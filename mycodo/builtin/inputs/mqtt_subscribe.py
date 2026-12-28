"""Values from MQTT topics: each one the user lists is a measurement, from the payload or from a place in
the JSON it holds."""

import asyncio
import contextlib
import importlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from mycodo.builtin.outputs._mqtt import DEPENDENCIES, TIMEOUT, client_class
from mycodo.module import Input, InputModule, ModuleError

MODULE: InputModule = {
    "kind": "input",
    "id": "mqtt_subscribe",
    "name": "MQTT: values from topics",
    "manufacturer": "Mycodo",
    "description": "Records values published to MQTT topics, by a sensor that publishes them (Tasmota, ESPHome, "
    "Zigbee2MQTT, Shelly) or anything else. Each value is a measurement of its own: the whole payload, or "
    "a place in the JSON it holds.",
    "interfaces": ["network"],
    "dependencies": DEPENDENCIES,
    "listens": True,
    "measurements": [],
    "measurements_from": "values",
    "options": [
        {
            "id": "host",
            "type": "text",
            "label": "Broker",
            "default": "localhost",
            "required": True,
            "max_length": 253,
            "help": "The MQTT broker's host name or IP address.",
        },
        {
            "id": "port",
            "type": "integer",
            "label": "Port",
            "default": 1883,
            "min": 1,
            "max": 65535,
            "required": True,
            "help": "1883 unless the broker was set up with another.",
        },
        {
            "id": "values",
            "type": "group_list",
            "label": "Values",
            "min_items": 1,
            "help": "Each one is a measurement. on, off, true and false count as 1 and 0.",
            "options": [
                {
                    "id": "topic",
                    "type": "text",
                    "label": "Topic",
                    "required": True,
                    "max_length": 1000,
                    "help": "Where it's published. + and # match any part of a topic.",
                },
                {
                    "id": "path",
                    "type": "text",
                    "label": "Place in the JSON",
                    "max_length": 200,
                    "help": "For a payload in JSON: the keys to the value, with dots, and a list's place as a "
                    "number, such as sensors.0.temperature. Empty for a payload that's the value itself.",
                },
                {
                    "id": "time_path",
                    "type": "text",
                    "label": "Time in the JSON",
                    "max_length": 200,
                    "help": "Where the payload says when it was measured, if it does (Time for Tasmota): "
                    "the value is stored at that time. An ISO time, or seconds since 1970; without a time "
                    "zone, this computer's. Without it, a value is stored when it comes, and one the broker "
                    "kept from before (retained) isn't stored: when it was measured isn't known.",
                },
                {"id": "kind", "type": "kind", "label": "Measures", "required": True},
                {"id": "unit", "type": "unit", "label": "In", "required": True},
                {"id": "name", "type": "text", "label": "Name", "max_length": 100},
            ],
        },
        {
            "id": "silence",
            "type": "duration",
            "label": "No message for",
            "default": 0,
            "min": 0,
            "max": 604800,
            "help": "After this long without a message on any of its topics the device says so, until the next "
            "one comes. 0 for never: a sensor that only publishes when something changes.",
        },
        {
            "id": "username",
            "type": "text",
            "label": "Username",
            "section": "Login",
            "max_length": 254,
            "help": "Only for a broker that asks for one.",
        },
        {"id": "password", "type": "secret", "label": "Password", "section": "Login"},
    ],
}

# A payload's time before this is a device whose clock isn't set; one further ahead of now isn't a time
# a value was measured at
EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)
AHEAD = timedelta(minutes=1)
# Seconds between looks at whether it's asked to stop, or has heard nothing for too long
LOOK_EVERY = 1.0


class MqttSubscribe(Input):
    @classmethod
    def validate(cls, options: Any) -> None:
        import aiomqtt

        for place, item in enumerate(getattr(options, "values", None) or [], 1):
            topic = (item.topic or "").strip()
            try:
                aiomqtt.Wildcard(topic)
            except ValueError:
                raise ModuleError(
                    f"Value {place}: {topic!r} isn't a topic to subscribe to. + stands for one part of a topic, "
                    "# for the rest of it, as its last part"
                ) from None

    async def setup(self) -> None:
        # Imported in a thread: it takes a moment, and the loop is everyone's
        await asyncio.to_thread(importlib.import_module, "aiomqtt")
        self.where = f"{self.options.host.strip()}:{self.options.port}"
        # Each value that's recorded: its topic, its place in the JSON, and its channel
        channels = {measurement.id: number for number, measurement in self.measurements.items()}
        self.readers = [
            (item.topic.strip(), _path(item.path), _path(item.time_path), channels[item.id])
            for item in self.options.values
            if item.id in channels
        ]

    async def listen(self) -> None:
        import aiomqtt

        client = client_class()(
            self.options.host.strip(),
            self.options.port,
            username=self.options.username or None,
            password=self.options.password or None,
            timeout=TIMEOUT,
        )
        try:
            await client.__aenter__()
        except aiomqtt.MqttError as problem:
            raise ModuleError(f"The MQTT broker at {self.where} didn't answer: {problem}") from None
        try:
            for topic in sorted({reader[0] for reader in self.readers}):
                await client.subscribe(topic, qos=1)
            await self._heard(client)
        except aiomqtt.MqttError as problem:
            # Connected again when the device is started again
            raise ModuleError(f"Lost the MQTT broker at {self.where}: {problem}") from None
        finally:
            with contextlib.suppress(aiomqtt.MqttError):
                await client.__aexit__(None, None, None)

    async def _heard(self, client: Any) -> None:
        """Messages are read by a task of their own, never cancelled while the device runs: aiomqtt's
        iterator loses a message that came as its wait was cancelled. Beside it, whether the device
        is asked to stop, or has heard nothing for too long, is looked at every LOOK_EVERY."""
        loop = asyncio.get_running_loop()
        self._heard_at, self._silent = loop.time(), False
        reading = asyncio.create_task(self._each(client), name=f"mqtt {self.where}")
        try:
            while not self.stopping and not reading.done():
                await asyncio.wait({reading}, timeout=LOOK_EVERY)
                quiet = loop.time() - self._heard_at
                if self.options.silence and quiet >= self.options.silence and not self._silent:
                    self._silent = True
                    topics = ", ".join(sorted({reader[0] for reader in self.readers}))
                    self.problem(f"No message on {topics} for {_seconds(quiet)}")
            if reading.done():
                # A lost connection: said by the error it ended with
                reading.result()
        finally:
            reading.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reading

    async def _each(self, client: Any) -> None:
        async for message in client.messages:
            if not message.retain:
                # A retained one is what the broker kept from before, not a sign the sensor is there
                self._heard_at = asyncio.get_running_loop().time()
                if self._silent:
                    self._silent = False
                    self.problem("")
            self._read(str(message.topic), message.payload, bool(message.retain))

    def _read(self, topic: str, payload: Any, retained: bool = False) -> None:
        """The values a message holds, stored at the time the payload says, or now. A retained
        message is what the broker kept from before: without a time in it, when it was measured
        isn't known, and it isn't stored."""
        import aiomqtt

        text = payload.decode("utf-8", "replace") if isinstance(payload, bytes | bytearray) else str(payload)
        by_time: dict[datetime | None, dict[int, float]] = {}
        for wanted, path, time_path, channel in self.readers:
            if not aiomqtt.Topic(topic).matches(wanted):
                continue
            if retained and not time_path:
                self.log.debug("%s: a retained value without a time isn't stored", topic)
                continue
            try:
                value = value_at(text, path)
                when = time_at(text, time_path) if time_path else None
            except ValueError as error:
                self.log.warning("%s: %s", topic, error)
                continue
            by_time.setdefault(when, {})[channel] = value
        for when, values in by_time.items():
            self.store(values, when)


def _path(text: str | None) -> list[str]:
    return [part for part in (text or "").strip().split(".") if part]


def value_at(text: str, path: list[str]) -> float:
    """The number a payload holds, or the one at a place in its JSON. Raises ValueError saying why not."""
    if not path:
        return _number(text.strip(), text)
    return _number(_at(text, path), text)


def time_at(text: str, path: list[str]) -> datetime:
    """The time at a place in a payload's JSON, if it can be when the value was measured. Raises ValueError
    saying why not: a device whose clock isn't set yet says 1970, and a time ahead of now isn't one yet."""
    when = _time_at(text, path)
    now = datetime.now(UTC)
    if when < EARLIEST:
        raise ValueError(f"The payload's time, {when.isoformat()}, is from before its clock was set")
    if when > now + AHEAD:
        raise ValueError(f"The payload's time, {when.isoformat()}, is ahead of this computer's ({now.isoformat()})")
    return when


def _time_at(text: str, path: list[str]) -> datetime:
    """The time at a place in a payload's JSON: an ISO time (in this computer's time zone when it
    has none), or seconds since 1970 (milliseconds when it's that big). Raises ValueError saying why not."""
    found = _at(text, path)
    if isinstance(found, int | float) and not isinstance(found, bool):
        seconds = found / 1000 if found > 1e11 else found
        try:
            return datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError):
            raise ValueError(f"Not a time: {found!r}") from None
    if isinstance(found, str):
        try:
            when = datetime.fromisoformat(found.strip())
        except ValueError:
            raise ValueError(f"Not a time: {found[:80]!r}") from None
        # Without a zone: this computer's (Tasmota's Time is the device's own, set to the same zone)
        if when.tzinfo is None and when < EARLIEST.replace(tzinfo=None):
            # Before it's put in a zone: a time that early can't be converted on every system
            raise ValueError(f"The payload's time, {when.isoformat()}, is from before its clock was set")
        try:
            return (when if when.tzinfo is not None else when.astimezone()).astimezone(UTC)
        except (OverflowError, OSError, ValueError):
            raise ValueError(f"Not a time: {found[:80]!r}") from None
    raise ValueError(f"Not a time: {str(found)[:80]!r}")


def _at(text: str, path: list[str]) -> Any:
    try:
        found: Any = json.loads(text)
    except ValueError:
        raise ValueError(f"The payload isn't JSON: {text[:80]!r}") from None
    for depth, key in enumerate(path):
        where = ".".join(path[: depth + 1])
        if isinstance(found, dict) and key in found:
            found = found[key]
        elif isinstance(found, list) and key.isdigit() and int(key) < len(found):
            found = found[int(key)]
        else:
            raise ValueError(f"The payload has nothing at {where}")
    return found


def _number(found: Any, text: str) -> float:
    if isinstance(found, bool):
        return 1.0 if found else 0.0
    if isinstance(found, int | float):
        return float(found)
    if isinstance(found, str):
        word = found.strip().lower()
        if word in ("on", "true", "open", "yes"):
            return 1.0
        if word in ("off", "false", "closed", "no"):
            return 0.0
        try:
            return float(word)
        except ValueError:
            pass
    raise ValueError(f"Not a number: {str(found)[:80]!r}")


def _seconds(seconds: float) -> str:
    return f"{seconds / 60:.0f} minutes" if seconds >= 120 else f"{seconds:.0f} seconds"
