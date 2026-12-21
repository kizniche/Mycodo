"""An MQTT 3.1.1 broker for tests: enough of one for aiomqtt and paho to connect, publish, subscribe and
ping. What's published is kept, a test can publish as a device would, and can drop every client."""

import asyncio
import contextlib
from dataclasses import dataclass, field


@dataclass
class Published:
    topic: str
    payload: str
    qos: int
    retain: bool


@dataclass
class _Client:
    writer: asyncio.StreamWriter
    topics: list[str] = field(default_factory=list)


def matches(wildcard: str, topic: str) -> bool:
    wanted, given = wildcard.split("/"), topic.split("/")
    for index, part in enumerate(wanted):
        if part == "#":
            return True
        if index >= len(given) or part not in ("+", given[index]):
            return False
    return len(wanted) == len(given)


def _string(data: bytes, at: int) -> tuple[str, int]:
    length = int.from_bytes(data[at : at + 2], "big")
    return data[at + 2 : at + 2 + length].decode(), at + 2 + length


def _encoded(text: str) -> bytes:
    raw = text.encode()
    return len(raw).to_bytes(2, "big") + raw


def _packet(first: int, body: bytes) -> bytes:
    length, header = len(body), bytearray([first])
    while True:
        byte, length = length % 128, length // 128
        header.append(byte | (128 if length else 0))
        if not length:
            return bytes(header) + body


class PlayedBroker:
    def __init__(self, login: tuple[str, str] | None = None) -> None:
        """:param login: the username and password it takes; without one, anyone connects"""
        self.login = login
        self.published: list[Published] = []
        self.connects = 0
        # A device that answers: a payload on a topic here is said on another topic a moment later,
        # as {command topic: (state topic, seconds later)}
        self.answers: dict[str, tuple[str, float]] = {}
        self.port = 0
        self._clients: list[_Client] = []
        self._retained: dict[str, str] = {}
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> "PlayedBroker":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_: object) -> None:
        self.drop_all()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        for task in list(self._tasks):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def drop_all(self) -> None:
        """Every client loses its connection, as when the broker restarts."""
        for client in self._clients:
            client.writer.close()
        self._clients.clear()

    def keep(self, topic: str, payload: str) -> None:
        """A retained payload, as a device that published one before: given to each client that subscribes."""
        self._retained[topic] = payload

    def say(self, topic: str, payload: str) -> None:
        """Publish as a device would, to the clients subscribed."""
        for client in self._clients:
            if any(matches(wildcard, topic) for wildcard in client.topics):
                client.writer.write(_packet(0x30, _encoded(topic) + payload.encode()))

    async def wait_for(self, count: int, timeout: float = 5.0) -> list[Published]:
        """The payloads once there are at least ``count`` of them."""
        async with asyncio.timeout(timeout):
            while len(self.published) < count:
                await asyncio.sleep(0.01)
        return self.published

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        client = _Client(writer)
        try:
            while True:
                first = (await reader.readexactly(1))[0]
                length, shift = 0, 0
                while True:
                    byte = (await reader.readexactly(1))[0]
                    length += (byte & 127) << shift
                    shift += 7
                    if not byte & 128:
                        break
                body = await reader.readexactly(length)
                if not self._answer(client, first, body):
                    break
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            if client in self._clients:
                self._clients.remove(client)
            writer.close()
            self._tasks.discard(task)

    def _answer(self, client: _Client, first: int, body: bytes) -> bool:
        kind, flags, writer = first >> 4, first & 15, client.writer
        if kind == 1:  # CONNECT
            _, at = _string(body, 0)
            connect_flags = body[at + 1]
            at += 4
            _, at = _string(body, at)  # client ID
            if connect_flags & 4:  # a will
                _, at = _string(body, at)
                _, at = _string(body, at)
            username = password = None
            if connect_flags & 128:
                username, at = _string(body, at)
            if connect_flags & 64:
                password, at = _string(body, at)
            if self.login is not None and (username, password) != self.login:
                writer.write(_packet(0x20, b"\x00\x05"))
                return False
            self.connects += 1
            self._clients.append(client)
            writer.write(_packet(0x20, b"\x00\x00"))
        elif kind == 3:  # PUBLISH
            qos, retain = (flags >> 1) & 3, bool(flags & 1)
            topic, at = _string(body, 0)
            packet_id = body[at : at + 2] if qos else b""
            payload = body[at + len(packet_id) :].decode()
            self.published.append(Published(topic, payload, qos, retain))
            if topic in self.answers:
                state_topic, later = self.answers[topic]
                asyncio.get_running_loop().call_later(later, self.say, state_topic, payload)
            if retain:
                self._retained[topic] = payload
            if qos == 1:
                writer.write(_packet(0x40, packet_id))
            elif qos == 2:
                writer.write(_packet(0x50, packet_id))
        elif kind == 6:  # PUBREL
            writer.write(_packet(0x70, body[:2]))
        elif kind == 8:  # SUBSCRIBE
            at, granted = 2, b""
            while at < len(body):
                topic, at = _string(body, at)
                at += 1
                client.topics.append(topic)
                granted += b"\x00"
            writer.write(_packet(0x90, body[:2] + granted))
            for topic, payload in self._retained.items():
                if any(matches(wildcard, topic) for wildcard in client.topics):
                    writer.write(_packet(0x31, _encoded(topic) + payload.encode()))
        elif kind == 10:  # UNSUBSCRIBE
            writer.write(_packet(0xB0, body[:2]))
        elif kind == 12:  # PINGREQ
            writer.write(_packet(0xD0, b""))
        elif kind == 14:  # DISCONNECT
            return False
        return True
