"""The MQTT outputs, with aiomqtt and paho talking to a played broker."""

import asyncio
import sys

import pytest

from mycodo.builtin.outputs import _mqtt, mqtt_duty_cycle, mqtt_on_off, mqtt_value
from mycodo.module import ModuleError, SetupError
from mycodo.module.testing import FakeContext, create
from mycodo.module.values import Values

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
