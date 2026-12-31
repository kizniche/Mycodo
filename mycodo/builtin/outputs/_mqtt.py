"""What the MQTT outputs share: a connection to the broker, publishing, and an optional state topic.

They run on the daemon's loop (aiomqtt is asyncio). Each device has its own connection, with a client ID
that's made up unless the user gives one, so two of Mycodo's never knock each other off the broker.
"""

import asyncio
import contextlib
import importlib
import ssl
from typing import Any

from mycodo.module import ModuleError, Output, SetupError
from mycodo.module.declaration import Dependency, Option

DEPENDENCIES: list[Dependency] = [{"pip": "aiomqtt", "version": ">=2.5", "imports": "aiomqtt"}]

BROKER: list[Option] = [
    {
        "id": "host",
        "type": "text",
        "private": True,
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
        "help": "1883 unless the broker was set up with another. With TLS it's mostly 8883.",
    },
    {
        "id": "topic",
        "type": "text",
        "label": "Topic",
        "required": True,
        "max_length": 1000,
        "help": "The topic the payload is published to.",
    },
]
# How the broker is reached, beside its address: the same for the Outputs and the Input
CONNECTION: list[Option] = [
    {
        "id": "use_tls",
        "type": "boolean",
        "label": "Use TLS",
        "section": "Connection",
        "default": False,
        "help": "Encrypts the connection, the login included. The broker has to be set up for it.",
    },
    {
        "id": "tls_check",
        "type": "boolean",
        "label": "Check the broker's certificate",
        "section": "Connection",
        "default": True,
        "show_if": {"option": "use_tls", "equals": True},
        "help": "Without it the connection is encrypted, but something else on the network could pose as the broker.",
    },
    {
        "id": "tls_ca",
        "type": "text",
        "private": True,
        "label": "CA certificate",
        "section": "Connection",
        "max_length": 500,
        "show_if": {"option": "use_tls", "equals": True},
        "help": "For a broker with a certificate of your own: the CA's file on this computer (PEM), such as "
        "/etc/mosquitto/certs/ca.crt. Empty: the CAs this computer trusts.",
    },
    {
        "id": "use_websockets",
        "type": "boolean",
        "label": "Use WebSockets",
        "section": "Connection",
        "default": False,
        "help": "For a broker that's reached over WebSockets, such as one behind a web server. Its port is another one "
        "then.",
    },
    {
        "id": "websocket_path",
        "type": "text",
        "label": "WebSocket path",
        "section": "Connection",
        "default": "/mqtt",
        "max_length": 500,
        "show_if": {"option": "use_websockets", "equals": True},
    },
    {
        "id": "client_id",
        "type": "text",
        "private": True,
        "label": "Client ID",
        "section": "Connection",
        "max_length": 100,
        "help": "What it's called at the broker, for one that only lets certain clients in. Two clients with the same "
        "one keep throwing each other out. Empty: a new one is made up each time.",
    },
    {
        "id": "keepalive",
        "type": "integer",
        "label": "Keep Alive",
        "section": "Connection",
        "unit": "second",
        "default": 60,
        "required": True,
        "min": 0,
        "max": 65535,
        "help": "The longest the connection is silent. A broker that's gone is noticed after about that long. 0 turns "
        "it off.",
    },
]
DELIVERY: list[Option] = [
    {
        "id": "state_topic",
        "type": "text",
        "label": "State topic",
        "max_length": 1000,
        "help": "Where the device publishes what it's at, if it does: the page shows it, and a change made "
        "elsewhere is picked up.",
    },
    {
        "id": "qos",
        "type": "select",
        "label": "Quality of service",
        "choices": [0, 1, 2],
        "default": 1,
        "advanced": True,
        "help": "0 sends once, 1 until the broker has it, 2 exactly once.",
    },
    {
        "id": "retain",
        "type": "boolean",
        "label": "Retained",
        "default": False,
        "advanced": True,
        "help": "The broker keeps the last payload and gives it to a device that connects later.",
    },
    {
        "id": "username",
        "type": "text",
        "private": True,
        "label": "Username",
        "section": "Login",
        "max_length": 254,
        "help": "Only for a broker that asks for one.",
    },
    {"id": "password", "type": "secret", "label": "Password", "section": "Login"},
]

# Seconds to wait for the broker
TIMEOUT = 10.0
# Seconds a look right after a publish waits for the state topic to say what the device did
ANSWER_WAIT = 1.5


class MqttPublisher(Output):
    """Publishes a channel's state to a topic. A subclass says what's published, and what a payload on
    the state topic means."""

    async def setup(self) -> None:
        # Imported in a thread: it takes a moment, and the loop is everyone's
        await asyncio.to_thread(importlib.import_module, "aiomqtt")
        self._client: Any = None
        self._listening: asyncio.Task[None] | None = None
        # What the state topic last said, and whether it has said anything since the last publish
        self._said: bool | float | None = None
        self._news = asyncio.Event()
        self.where = f"{self.options.host.strip()}:{self.options.port}"
        await self._connect(SetupError)

    async def _connect(self, error: type[ModuleError]) -> None:
        import aiomqtt

        client = await client_for(self.options)
        try:
            await client.__aenter__()
        except aiomqtt.MqttError as problem:
            raise error(f"The MQTT broker at {self.where} didn't answer: {problem}") from None
        self._client = client
        # What was said before the connection was lost isn't known to be so now: a retained state
        # comes again with the subscription
        self._said = None
        self._news.clear()
        if self.options.state_topic:
            try:
                await client.subscribe(self.options.state_topic, qos=self.options.qos)
            except aiomqtt.MqttError as problem:
                await self._close()
                raise error(f"The MQTT broker at {self.where} refused the state topic: {problem}") from None
            self._listening = asyncio.create_task(self._listen(client), name=f"mqtt state {self.where}")

    async def _listen(self, client: Any) -> None:
        import aiomqtt

        try:
            async for message in client.messages:
                payload = message.payload
                text = payload.decode("utf-8", "replace") if isinstance(payload, bytes | bytearray) else str(payload)
                said = self.heard(text.strip())
                if said is None:
                    self.log.debug("The state topic said %r, which isn't a state", text[:100])
                else:
                    self._said = said
                    self._news.set()
        except aiomqtt.MqttError as problem:
            # Connected again at the next publish or check
            self.log.warning("Lost the MQTT broker at %s: %s", self.where, problem)
            if self._client is client:
                self._client = None

    async def _close(self) -> None:
        listening, self._listening = self._listening, None
        if listening is not None:
            listening.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await listening
        client, self._client = self._client, None
        if client is not None:
            import aiomqtt

            with contextlib.suppress(aiomqtt.MqttError):
                await client.__aexit__(None, None, None)

    async def publish(self, payload: str) -> None:
        """Publish to the topic. A connection that was lost is made again, once."""
        import aiomqtt

        for last in (False, True):
            if self._client is None:
                await self._connect(ModuleError)
            try:
                # What the state topic says from here on is the answer to this
                self._news.clear()
                await self._client.deliver(
                    self.options.topic, payload, qos=self.options.qos, retain=self.options.retain, timeout=TIMEOUT
                )
                return
            except aiomqtt.MqttError as problem:
                await self._close()
                if last:
                    raise ModuleError(f"The MQTT broker at {self.where} didn't take it: {problem}") from None

    def heard(self, text: str) -> bool | float | None:
        """What a payload on the state topic means, or None for one that isn't a state."""
        try:
            return float(text)
        except ValueError:
            return None

    async def get(self, channel: int) -> bool | float | None:
        if not self.options.state_topic:
            return None
        if self._client is None:
            await self._connect(ModuleError)
        if not self._news.is_set():
            # Published, and the device hasn't said yet what it did: what it said before is about
            # before. Not known, if it doesn't say in a moment; a later look settles it.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(ANSWER_WAIT):
                    await self._news.wait()
            if not self._news.is_set():
                return None
        return self._said

    async def teardown(self) -> None:
        if getattr(self, "where", None) is not None:
            await self._close()


def _trusts(options: Any) -> ssl.SSLContext:
    """What a broker's certificate is checked with. Raises SetupError for a CA's file that can't be read."""
    ca = (options.tls_ca or "").strip()
    try:
        context = ssl.create_default_context(cafile=ca or None)
    except (OSError, ssl.SSLError) as error:
        raise SetupError(f"The CA certificate at {ca} couldn't be read: {error}") from None
    if not options.tls_check:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


async def client_for(options: Any) -> Any:
    """A client for the broker in a device's options, not connected yet."""
    more: dict[str, Any] = {}
    if options.use_tls:
        # In a thread: it reads the certificates from the disk
        more["tls_context"] = await asyncio.to_thread(_trusts, options)
    if options.use_websockets:
        path = (options.websocket_path or "").strip().lstrip("/")
        more |= {"transport": "websockets", "websocket_path": f"/{path}"}
    return client_class()(
        options.host.strip(),
        options.port,
        username=options.username or None,
        password=options.password or None,
        identifier=(options.client_id or "").strip() or None,
        keepalive=options.keepalive,
        timeout=TIMEOUT,
        **more,
    )


_CLIENT: Any = None


def client_class() -> Any:
    """aiomqtt's Client, with the watch for writing added only to a socket paho still has open.

    paho asks for the watch when it has something to send, and aiomqtt adds it a step later on the
    loop (paho may be on another thread). When the broker has just gone, paho closes the socket in
    between, and the loop was then given a closed socket to watch: an error in the log, and a file
    descriptor that a new connection may already be using.
    """
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT
    import aiomqtt

    class Client(aiomqtt.Client):
        def _on_socket_register_write(self, client: Any, userdata: Any, sock: Any) -> None:
            def write() -> None:
                # As aiomqtt's own: a write that fails is a lost connection
                try:
                    client.loop_write()
                except Exception as problem:
                    if not self._disconnected.done():
                        self._disconnected.set_exception(problem)

            def watch() -> None:
                if client.socket() is sock:
                    self._loop.add_writer(sock.fileno(), write)

            self._loop.call_soon_threadsafe(watch)

        async def deliver(self, *given: Any, **named: Any) -> None:
            """publish(), given up as soon as the connection is lost: aiomqtt's waits out its timeout."""
            publishing = asyncio.ensure_future(self.publish(*given, **named))
            try:
                await asyncio.wait({publishing, self._disconnected}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                if not publishing.done():
                    publishing.cancel()
                    with contextlib.suppress(asyncio.CancelledError, aiomqtt.MqttError):
                        await publishing
            if publishing.cancelled():
                raise aiomqtt.MqttError("The connection was lost")
            publishing.result()

    _CLIENT = Client
    return Client


def filled(template: str, **values: float | None) -> str:
    """A payload with {duty}, {value} or {seconds} in it filled. Not str.format: braces of a JSON
    payload stay as they are."""
    for name, value in values.items():
        template = template.replace("{" + name + "}", "" if value is None else f"{value:g}")
    return template
