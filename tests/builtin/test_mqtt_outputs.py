"""The MQTT outputs, with aiomqtt and paho talking to a played broker."""

import asyncio
import ssl
import sys
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import pytest

from mycodo.builtin.outputs import _mqtt, mqtt_duty_cycle, mqtt_on_off, mqtt_value
from mycodo.module import ModuleError, SetupError
from mycodo.module.testing import FakeContext, create
from mycodo.module.values import Values
from mycodo.registry.options import missing_required

from .played_broker import PlayedBroker

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    # paho asks the loop to watch its socket, which Windows' default loop can't do. Mycodo runs on Linux.
    if sys.platform == "win32":
        return ("asyncio", {"loop_factory": asyncio.SelectorEventLoop})
    return "asyncio"


@pytest.fixture
async def broker():
    async with PlayedBroker() as played:
        yield played


def output(cls, broker, **options):
    return create(cls, {"host": "127.0.0.1", "port": broker.port, "topic": "tank/valve"} | options, FakeContext())


async def eventually(check, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


async def test_on_and_off_are_published(broker):
    valve = output(mqtt_on_off.MqttOnOff, broker)
    await valve.setup()
    try:
        await valve.set(0, "on")
        await valve.set(0, "off")
        sent = await broker.wait_for(2)
        assert [(one.topic, one.payload, one.qos, one.retain) for one in sent] == [
            ("tank/valve", "on", 1, False),
            ("tank/valve", "off", 1, False),
        ]
        # On for a time: the payload for on, unless there's one that says the time
        await valve.set(0, "on", duration=90)
        assert (await broker.wait_for(3))[-1].payload == "on"
    finally:
        await valve.teardown()
    timed = output(
        mqtt_on_off.MqttOnOff, broker, payload_on_for='{"state": "on", "for": {seconds}}', qos=0, retain=True
    )
    await timed.setup()
    try:
        await timed.set(0, "on", duration=90)
        await timed.set(0, "on", duration=2.5)
        await timed.set(0, "on")
        sent = (await broker.wait_for(6))[3:]
        assert [one.payload for one in sent] == ['{"state": "on", "for": 90}', '{"state": "on", "for": 2.5}', "on"]
        assert {(one.qos, one.retain) for one in sent} == {(0, True)}
    finally:
        await timed.teardown()
    # Payloads the device can't tell apart
    with pytest.raises(ModuleError, match="are different"):
        mqtt_on_off.MqttOnOff.validate(Values({**dict(valve.options), "payload_off": "on"}))


@pytest.fixture
def quick_answers(monkeypatch):
    """A device that hasn't answered is waited for a fifth of a second, not one and a half."""
    monkeypatch.setattr(_mqtt, "ANSWER_WAIT", 0.2)


async def test_the_state_topic_says_what_the_device_is_at(broker, quick_answers):
    valve = output(mqtt_on_off.MqttOnOff, broker, state_topic="tank/valve/state")
    await valve.setup()
    try:
        assert await valve.get(0) is None
        broker.say("tank/valve/state", "on")
        await eventually(lambda: valve._said is True)
        assert await valve.get(0) is True
        # Something that isn't a state changes nothing
        broker.say("tank/valve/state", "starting")
        broker.say("tank/valve/state", " off ")
        await eventually(lambda: valve._said is False)
    finally:
        await valve.teardown()
    # Without a state topic nothing is known
    plain = output(mqtt_on_off.MqttOnOff, broker)
    await plain.setup()
    try:
        assert await plain.get(0) is None
    finally:
        await plain.teardown()


async def test_a_look_right_after_a_switch_waits_for_the_device_to_answer(broker, quick_answers):
    # A device that says what it did on its state topic a moment after each command
    broker.answers["tank/valve"] = ("tank/valve/state", 0.05)
    valve = output(mqtt_on_off.MqttOnOff, broker, state_topic="tank/valve/state")
    await valve.setup()
    try:
        for state, said in (("on", True), ("off", False), ("on", True)):
            await valve.set(0, state)
            # Not what it said before the switch: what it says after
            assert await valve.get(0) is said, state
        # A device that doesn't answer: not known, rather than what it said before
        broker.answers.clear()
        await valve.set(0, "off")
        assert await valve.get(0) is None
        # Until it says
        broker.say("tank/valve/state", "off")
        await eventually(lambda: valve._said is False)
        assert await valve.get(0) is False
    finally:
        await valve.teardown()


async def test_a_lost_connection_is_made_again(broker, quick_answers):
    valve = output(mqtt_on_off.MqttOnOff, broker, state_topic="tank/valve/state")
    await valve.setup()
    try:
        assert broker.connects == 1
        broker.drop_all()
        # The state topic's listener notices; the next publish connects again
        await eventually(lambda: valve._client is None)
        await valve.set(0, "on")
        assert broker.connects == 2 and (await broker.wait_for(1))[-1].payload == "on"
        # And subscribes again: the state topic still works
        broker.say("tank/valve/state", "off")
        await eventually(lambda: valve._said is False)
        # A check of the state connects again too. What was said before isn't known to be so now.
        broker.drop_all()
        await eventually(lambda: valve._client is None)
        assert await valve.get(0) is None
        assert broker.connects == 3
    finally:
        await valve.teardown()


async def test_a_broker_that_isnt_there_or_refuses_the_login():
    async with PlayedBroker() as gone:
        port = gone.port
    valve = create(mqtt_on_off.MqttOnOff, {"host": "127.0.0.1", "port": port, "topic": "t"}, FakeContext())
    with pytest.raises(SetupError, match=f"The MQTT broker at 127.0.0.1:{port} didn't answer"):
        await valve.setup()
    await valve.teardown()
    async with PlayedBroker(login=("mycodo", "right")) as guarded:
        wrong = output(mqtt_on_off.MqttOnOff, guarded, username="mycodo", password="wrong")
        with pytest.raises(SetupError, match="didn't answer"):
            await wrong.setup()
        right = output(mqtt_on_off.MqttOnOff, guarded, username="mycodo", password="right")
        await right.setup()
        await right.set(0, "on")
        assert (await guarded.wait_for(1))[0].payload == "on"
        await right.teardown()


async def test_a_broker_that_goes_away():
    # aiomqtt adds the watch for writing a step after paho asks, and paho closes the socket in between
    # when the broker has gone: without Mycodo's check (_mqtt.client_class) the loop is given a
    # closed socket, and fails on it
    async with PlayedBroker() as broker:
        valve = output(mqtt_on_off.MqttOnOff, broker)
        await valve.setup()
    # Said when it's switched: tried again once, then it's an error. At once, not after the wait for
    # the broker's answer (10 s), which aiomqtt would wait out though the connection is gone
    started = asyncio.get_running_loop().time()
    with pytest.raises(ModuleError, match="The MQTT broker at 127.0.0.1"):
        await valve.set(0, "off")
    assert asyncio.get_running_loop().time() - started < 5
    await valve.teardown()


async def published(broker, module, *switches):
    """What's published for each of these switches."""
    await module.setup()
    before = len(broker.published)
    try:
        for state, amount in switches:
            await module.set(0, state, amount=amount)
        return [one.payload for one in (await broker.wait_for(before + len(switches)))[before:]]
    finally:
        await module.teardown()


async def test_a_duty_cycle_rounded_and_inverted(broker):
    asked = [("on", 33.3), ("on", 66.5), ("on", 0.4), ("off", 0)]
    for options, sent in (
        ({}, ["33.3", "66.5", "0.4", "0"]),
        ({"round": "near"}, ["33", "67", "0", "0"]),
        ({"round": "up"}, ["34", "67", "1", "0"]),
        ({"round": "down"}, ["33", "66", "0", "0"]),
        ({"invert": True}, ["66.7", "33.5", "99.6", "100"]),
        ({"invert": True, "round": "near"}, ["67", "34", "100", "100"]),
    ):
        assert await published(broker, output(mqtt_duty_cycle.MqttDutyCycle, broker, **options), *asked) == sent


async def test_a_rounded_and_inverted_duty_cycle_on_the_state_topic(broker):
    dimmer = output(mqtt_duty_cycle.MqttDutyCycle, broker, round="up", invert=True, state_topic="d/state")
    await dimmer.setup()
    try:
        await dimmer.set(0, "on", amount=33.3)
        assert (await broker.wait_for(1))[0].payload == "67"
        # It says what it was sent: that's what was asked for
        broker.say("d/state", "67")
        assert await dimmer.get(0) == 33.3
        # Changed at the lamp
        broker.say("d/state", "20")
        await eventually(lambda: dimmer._said == 80.0)
    finally:
        await dimmer.teardown()


async def test_a_value_of_its_own_for_off(broker):
    valve = output(mqtt_value.MqttValue, broker, off_value=-1.5, state_topic="v/state")
    await valve.setup()
    try:
        await valve.set(0, "off")
        assert (await broker.wait_for(1))[0].payload == "-1.5"
        broker.say("v/state", "-1.5")
        assert await valve.get(0) is False
        broker.say("v/state", "4")
        await eventually(lambda: valve._said == 4.0)
    finally:
        await valve.teardown()


async def test_the_client_id_and_keep_alive(broker):
    assert await published(broker, output(mqtt_on_off.MqttOnOff, broker), ("on", None)) == ["on"]
    assert broker.keepalive == 60
    chosen = output(mqtt_on_off.MqttOnOff, broker, client_id=" mycodo-1 ", keepalive=0)
    await published(broker, chosen, ("on", None))
    assert (broker.client_id, broker.keepalive) == ("mycodo-1", 0)


async def test_over_websockets():
    async with PlayedBroker(websockets=True) as broker:
        for path, asked in (("/mqtt", "/mqtt"), ("broker/ws", "/broker/ws")):
            plug = output(mqtt_on_off.MqttOnOff, broker, use_websockets=True, websocket_path=path)
            assert await published(broker, plug, ("on", None), ("off", None)) == ["on", "off"]
            assert broker.path == asked


@pytest.fixture
def certificates(tmp_path):
    """A CA's certificate file, and what a broker at 127.0.0.1 with a certificate of that CA uses."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    def made(name, issuer=None, key_of_issuer=None):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
        now = datetime.now(UTC)
        of_ca = issuer is None
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer or subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=of_ca, path_length=None), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key((key_of_issuer or key).public_key()), critical=False
            )
        )
        if of_ca:
            uses = {name: name in ("key_cert_sign", "crl_sign", "digital_signature") for name in _USES}
            certificate = certificate.add_extension(x509.KeyUsage(**uses), critical=True)
        else:
            names = x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))])
            certificate = certificate.add_extension(names, critical=False)
        return certificate.sign(key_of_issuer or key, hashes.SHA256()), key

    pem = serialization.Encoding.PEM
    ca, ca_key = made("The tests' CA")
    own, own_key = made("broker", ca.subject, ca_key)
    (tmp_path / "ca.crt").write_bytes(ca.public_bytes(pem))
    plain = own_key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    (tmp_path / "broker.pem").write_bytes(plain + own.public_bytes(pem))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(tmp_path / "broker.pem")
    return str(tmp_path / "ca.crt"), context


_USES = (
    "digital_signature",
    "content_commitment",
    "key_encipherment",
    "data_encipherment",
    "key_agreement",
    "key_cert_sign",
    "crl_sign",
    "encipher_only",
    "decipher_only",
)


async def test_over_tls(certificates, tmp_path):
    ca, context = certificates
    async with PlayedBroker(tls=context, login=("kyle", "secret")) as broker:
        login = {"use_tls": True, "username": "kyle", "password": "secret"}
        assert await published(broker, output(mqtt_on_off.MqttOnOff, broker, tls_ca=ca, **login), ("on", None)) == [
            "on"
        ]
        # A broker nobody vouches for isn't told the login
        with pytest.raises(SetupError, match="didn't answer: .*certificate"):
            await output(mqtt_on_off.MqttOnOff, broker, **login).setup()
        assert broker.connects == 1
        unchecked = output(mqtt_on_off.MqttOnOff, broker, tls_check=False, **login)
        assert await published(broker, unchecked, ("off", None)) == ["off"]
        with pytest.raises(SetupError, match="The CA certificate at .*none.crt couldn't be read"):
            await output(mqtt_on_off.MqttOnOff, broker, tls_ca=str(tmp_path / "none.crt"), **login).setup()


async def test_a_duty_cycle_and_a_value_are_published(broker):
    dimmer = output(mqtt_duty_cycle.MqttDutyCycle, broker, payload='{"brightness": {duty}}', state_topic="d/state")
    await dimmer.setup()
    try:
        await dimmer.set(0, "on", amount=35)
        await dimmer.set(0, "off", amount=0)
        await dimmer.set(0, "on")
        sent = await broker.wait_for(3)
        assert [one.payload for one in sent] == ['{"brightness": 35}', '{"brightness": 0}', '{"brightness": 100}']
        broker.say("d/state", "40")
        await eventually(lambda: dimmer._said == 40.0)
    finally:
        await dimmer.teardown()
    pump = output(mqtt_value.MqttValue, broker, topic="dose/ml")
    await pump.setup()
    try:
        await pump.set(0, "on", amount=2.5)
        await pump.set(0, "off")
        assert [one.payload for one in (await broker.wait_for(5))[3:]] == ["2.5", "0"]
        with pytest.raises(ModuleError, match="A value is published"):
            await pump.set(0, "on")
    finally:
        await pump.teardown()


def test_what_would_be_sent_as_nothing_has_to_be_filled_in():
    emptied = {"host": "b", "port": 1883, "topic": "t", "keepalive": None, "off_value": None}
    assert missing_required(mqtt_value.MODULE["options"], emptied | {"payload": "{value}"}) == [
        "off_value",
        "keepalive",
    ]
