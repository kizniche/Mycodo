"""Values of a LoRaWAN device, from the messages The Things Network keeps of it.

It asks for the messages that came since the last one it has, so what was sent while Mycodo was off, or
without a network, is recorded later at its own time, for as long as it's kept there. The API is The Things
Stack's ApplicationUpStorage: https://www.thethingsindustries.com/docs/integrations/storage/"""

import asyncio
import importlib
import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from mycodo.builtin.inputs._json import at, number, path_of
from mycodo.module import Input, InputModule, ModuleError

NETWORKS = {
    "eu1": "eu1.cloud.thethings.network",
    "nam1": "nam1.cloud.thethings.network",
    "au1": "au1.cloud.thethings.network",
}

SIGNAL, NOISE = 0, 1

MODULE: InputModule = {
    "kind": "input",
    "id": "ttn_storage",
    "name": "The Things Network: values of a device",
    "manufacturer": "The Things Network",
    "description": "Records what a LoRaWAN device sends over The Things Network, from the messages its Storage "
    "Integration keeps. What was sent while Mycodo was off is recorded afterwards, each value at the time its "
    "message arrived.",
    "guide": [
        "In The Things Network's console, open the application and activate the Storage Integration under "
        "Integrations. Messages are kept from then on: for a day on the free network, longer on a paid one.",
        "The device needs a payload formatter there, which makes named values such as TempC_SHT of the bytes it "
        "sends. Many devices bring theirs. The names are what's asked for under Values.",
        "Under API keys, make a key with the right to read application traffic, and only that one. It's shown once.",
    ],
    "links": {"documentation": "https://www.thethingsindustries.com/docs/integrations/storage/"},
    "interfaces": ["network"],
    "dependencies": [{"pip": "httpx", "version": ">=0.28", "imports": "httpx"}],
    "listens": True,
    "measurements": [
        {
            "channel": SIGNAL,
            "kind": "signal_strength",
            "unit": "decibel_milliwatt",
            "help": "RSSI, at the gateway that heard the device best. Around -70 is strong, -120 is about to be lost.",
        },
        {
            "channel": NOISE,
            "kind": "signal_to_noise",
            "unit": "decibel",
            "help": "SNR, at the same gateway. Above 0 is good. LoRa is still heard far below it, down to about -20 "
            "at its slowest.",
        },
    ],
    "measurements_from": "values",
    "options": [
        {
            "id": "network",
            "type": "select",
            "label": "Network",
            "choices": [
                {"value": "eu1", "label": "Europe (eu1)"},
                {"value": "nam1", "label": "North America (nam1)"},
                {"value": "au1", "label": "Australia (au1)"},
                {"value": "other", "label": "Another server"},
            ],
            "required": True,
            "help": "Where the application is: it's at the beginning of the console's address.",
        },
        {
            "id": "host",
            "type": "text",
            "label": "Server",
            "required": True,
            "max_length": 253,
            "show_if": {"option": "network", "equals": "other"},
            "help": "The host name of a Things Stack of your own or a paid one, such as "
            "my-company.eu1.cloud.thethings.industries.",
        },
        {
            "id": "application",
            "type": "text",
            "label": "Application ID",
            "required": True,
            "max_length": 100,
            "help": "As the console shows it, not the application's name.",
        },
        {
            "id": "device",
            "type": "text",
            "label": "End device ID",
            "required": True,
            "max_length": 100,
            "help": "As the console shows it, not its DevEUI.",
        },
        {"id": "key", "type": "secret", "label": "API key", "required": True},
        {
            "id": "values",
            "type": "group_list",
            "label": "Values",
            "min_items": 1,
            "help": "Each one is a measurement, besides those of the signal. on, off, true and false count as 1 and 0.",
            "options": [
                {
                    "id": "path",
                    "type": "text",
                    "label": "Name in the message",
                    "required": True,
                    "max_length": 200,
                    "help": "The value's name in the decoded payload, such as TempC_SHT. For one inside another, "
                    "the names with dots: air.temperature.",
                },
                {"id": "kind", "type": "kind", "label": "Measures", "required": True},
                {"id": "unit", "type": "unit", "label": "In", "required": True},
                {"id": "name", "type": "text", "label": "Name", "max_length": 100},
            ],
        },
        {
            "id": "every",
            "type": "duration",
            "label": "Ask every",
            "default": 600,
            "min": 60,
            "max": 43200,
            "help": "How often it's asked for new messages. No message is lost by asking seldom, as long as it's "
            "more often than they're kept.",
        },
        {
            "id": "silence",
            "type": "duration",
            "label": "No message for",
            "default": 0,
            "min": 0,
            "max": 2592000,
            "help": "After this long without a message from the device it says so, until the next one comes: an empty "
            "battery is noticed. Give it a few times what's between two messages. 0 for never.",
        },
    ],
    "commands": [
        {"id": "ask_now", "label": "Ask now", "help": "Asks for new messages without waiting for the next time."},
        {
            "id": "read_again",
            "label": "Read all again",
            "help": "Records everything that's still kept once more, for a value that was added to the list "
            "since. What's there already stays as it is.",
        },
    ],
}

# Seconds an answer may take
TIMEOUT = 30.0
# Messages asked for at once: the rest is asked for after them
PAGE = 200
# The server says when a message came to the nanosecond
_TIME = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z")
_HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:\d{1,5})?")


def client_for(key: str) -> Any:
    """What asks the server. Made in a thread: it reads the certificates it trusts."""
    httpx = importlib.import_module("httpx")
    return httpx.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT)


class TtnStorage(Input):
    @classmethod
    def validate(cls, options: Any) -> None:
        if options.network == "other" and options.host and not _HOST.fullmatch(options.host.strip()):
            raise ModuleError("Server is a host name, without https:// before it or a path after it")
        if options.key and not re.fullmatch(r"[!-~]+", options.key.strip()):
            raise ModuleError("The API key has a character in it that no key has. Copy it again")

    async def setup(self) -> None:
        options = self.options
        host = NETWORKS.get(options.network) or options.host.strip()
        self.application, self.device = options.application.strip(), options.device.strip()
        self.host = host
        self.url = (
            f"https://{host}/api/v3/as/applications/{quote(self.application, safe='')}"
            f"/devices/{quote(self.device, safe='')}/packages/storage/uplink_message"
        )
        channels = {measurement.id: channel for channel, measurement in self.measurements.items()}
        self.readers = [(item.path.strip(), channels[item.id]) for item in options.values if item.id in channels]
        self.signal = bool({SIGNAL, NOISE} & self.measurements.keys())
        # The time of the last message it has, as the server wrote it, and the values that were found since it's
        # this device's. Another device begins from the beginning.
        of = f"{host}/{self.application}/{self.device}"
        kept = self.state.get("at")
        self.at: dict[str, Any] = dict(kept) if isinstance(kept, dict) and kept.get("of") == of else {"of": of}
        self.asking = asyncio.Lock()
        # What to say of values that no message had so far
        self.missing = ""
        self.client = await asyncio.to_thread(client_for, options.key.strip())

    async def teardown(self) -> None:
        if (client := getattr(self, "client", None)) is not None:
            await client.aclose()

    async def listen(self) -> None:
        while not self.stopping:
            try:
                await self._ask()
            except ModuleError as error:
                # Asked again at the next time: trying sooner is no help with a wrong key, and a network
                # that was away loses nothing
                self.problem(str(error))
            await self._until_the_next_time()

    async def _until_the_next_time(self) -> None:
        loop = asyncio.get_running_loop()
        until = loop.time() + self.options.every
        while not self.stopping and (left := until - loop.time()) > 0:
            await asyncio.sleep(min(1.0, left))

    async def ask_now(self) -> str:
        """The command: what's new."""
        return _messages(await self._ask())

    async def read_again(self) -> str:
        """The command: everything that's kept."""
        return _messages(await self._ask(again=True))

    async def _ask(self, again: bool = False) -> int:
        """Record what came since the last message, and say how things are. Returns how many messages came."""
        async with self.asking:
            after = None if again else self.at.get("received_at")
            count, names = 0, set[str]()
            while True:
                page = await self._page(after)
                new = [one for one in page if after is None or _order(one[0]) > _order(after)]
                if not new:
                    break
                for received, payload, signal in new:
                    names.update(payload)
                    self._record(received, payload, signal)
                count += len(new)
                after = new[-1][0]
                if _order(after) > _order(self.at.get("received_at") or after) or "received_at" not in self.at:
                    self.at["received_at"] = after
                # After its values: what's asked for again after a crash is only recorded twice at the same time
                self.state["at"] = dict(self.at)
                if len(page) < PAGE or self.stopping:
                    break
            self.problem(self._wrong(count, names))
            return count

    def _record(self, received: str, payload: dict[str, Any], signal: dict[int, float]) -> None:
        values = dict(signal)
        for path, channel in self.readers:
            try:
                # A name can have a dot in it
                found = payload[path] if path in payload else at(payload, path_of(path))
                if found is None:
                    continue
                values[channel] = number(found)
            except ValueError as error:
                # A device can send messages of more than one kind, with other values in each
                self.log.debug("Message of %s, %s: %s", received, path, error)
                continue
            if path not in self.at.setdefault("found", []):
                self.at["found"] = [*self.at["found"], path]
        if values:
            self.store(values, _time(received))

    def _wrong(self, count: int, names: set[str]) -> str:
        """What the user has to know, after the server answered as it should."""
        last = self.at.get("received_at")
        if last is None:
            return f"{self.host} has no message of {self.device} yet"
        missing = [path for path, _ in self.readers if path not in self.at.get("found", [])]
        if missing and count:
            self.missing = (
                f"No value called {', '.join(missing)} in its messages. There are: {', '.join(sorted(names))}"
                if names
                else "Its messages have no named values: the device needs a payload formatter in the console"
            )
        if missing and self.missing:
            return self.missing
        # The server has just been asked, so what it doesn't have the device hasn't sent
        quiet = (datetime.now(UTC) - _time(last)).total_seconds()
        if self.options.silence and quiet >= self.options.silence:
            return f"No message from {self.device} for {_long(quiet)}"
        return ""

    async def _page(self, after: str | None) -> list[tuple[str, dict[str, Any], dict[int, float]]]:
        """The oldest messages that came after this time, each with its time, its named values and its signal."""
        import httpx

        asked = {
            "order": "received_at",
            "limit": str(PAGE),
            "field_mask": "up.uplink_message.decoded_payload"
            + (",up.uplink_message.rx_metadata" if self.signal else ""),
        }
        if after is not None:
            asked["after"] = after
        try:
            answer = await self.client.get(self.url, params=asked)
        except httpx.TimeoutException:
            raise ModuleError(f"{self.host} didn't answer within {TIMEOUT:g} seconds") from None
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise ModuleError(f"{self.host} can't be reached: {str(error) or type(error).__name__}") from None
        if answer.status_code != 200:
            raise ModuleError(self._refused(answer.status_code, answer.text))
        messages = []
        for line in answer.text.splitlines():
            if not line.strip():
                continue
            try:
                said = json.loads(line)
            except ValueError:
                raise ModuleError(f"{self.host} answered something that isn't a message: {line[:80]!r}") from None
            if isinstance(said, dict) and "error" in said:
                raise ModuleError(f"{self.host} broke off: {_message(said['error'])}")
            result = said.get("result") if isinstance(said, dict) else None
            if not isinstance(result, dict) or not _TIME.fullmatch(str(result.get("received_at"))):
                raise ModuleError(f"{self.host} answered something that isn't a message: {line[:80]!r}")
            uplink = result.get("uplink_message")
            uplink = uplink if isinstance(uplink, dict) else {}
            payload = uplink.get("decoded_payload")
            messages.append(
                (
                    str(result["received_at"]),
                    payload if isinstance(payload, dict) else {},
                    _signal(uplink.get("rx_metadata")) if self.signal else {},
                )
            )
        return sorted(messages, key=lambda one: _order(one[0]))

    def _refused(self, status: int, body: str) -> str:
        try:
            said = _message(json.loads(body))
        except ValueError:
            said = ""
        why = {
            401: "it doesn't know the API key",
            403: f"the API key has no right to read the traffic of {self.application}",
            404: f"it has no application {self.application} with a device {self.device} and the Storage Integration",
            429: "it was asked too often",
        }.get(status, f"it answered {status}")
        return f"{self.host}: {why}" + (f" ({said})" if said else "")


def _signal(gateways: Any) -> dict[int, float]:
    """The signal at the gateway that heard a message best. Nothing when none says how it heard it."""
    heard = []
    for gateway in gateways if isinstance(gateways, list) else []:
        strength = gateway.get("rssi") if isinstance(gateway, dict) else None
        # The server leaves out what's 0: no message comes in at 0 dBm, so a strength that isn't there isn't
        # known. A ratio that isn't there is 0.
        ratio = gateway.get("snr", 0.0) if isinstance(gateway, dict) else None
        if isinstance(strength, int | float) and isinstance(ratio, int | float):
            heard.append((float(ratio), float(strength)))
    if not heard:
        return {}
    ratio, strength = max(heard)
    return {SIGNAL: strength, NOISE: ratio}


def _message(error: Any) -> str:
    """What the server says is wrong, in its words."""
    return str(error.get("message") or "")[:200] if isinstance(error, dict) else ""


def _order(time: str) -> tuple[str, str]:
    """A time as the server writes it, so that two can be compared to the nanosecond."""
    found = _TIME.fullmatch(time)
    return (found[1], (found[2] or "").ljust(9, "0")) if found else ("", "")


def _time(time: str) -> datetime:
    second, fraction = _order(time)
    return datetime.fromisoformat(f"{second}.{fraction[:6]}+00:00")


def _messages(count: int) -> str:
    return {0: "No new message", 1: "1 message"}.get(count, f"{count} messages")


def _long(seconds: float) -> str:
    if seconds >= 2 * 86400:
        return f"{seconds / 86400:.0f} days"
    return f"{seconds / 3600:.0f} hours" if seconds >= 7200 else f"{seconds / 60:.0f} minutes"
