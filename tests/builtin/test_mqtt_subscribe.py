"""The MQTT Input, with aiomqtt and paho talking to a played broker."""

import asyncio
import json
import logging
import sys
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from mycodo.builtin.inputs import _json, mqtt_subscribe
from mycodo.module import ModuleError
from mycodo.module.testing import FakeContext, create

from .played_broker import PlayedBroker

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    # paho asks the loop to watch its socket, which Windows' default loop can't do. Mycodo runs on Linux.
    if sys.platform == "win32":
        return ("asyncio", {"loop_factory": asyncio.SelectorEventLoop})
    return "asyncio"


def subscriber(port, *items, **options):
    """The Input with these values listed, each a measurement on the channel of its place."""
    items = [{"id": str(uuid.uuid4()), "kind": "temperature", "unit": "celsius"} | item for item in items]
    context = FakeContext(measurements={number: SimpleNamespace(id=item["id"]) for number, item in enumerate(items)})
    module = create(
        mqtt_subscribe.MqttSubscribe, {"host": "127.0.0.1", "port": port, "values": items} | options, context
    )
    return module, context


async def eventually(check, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


async def listening(module, context, broker):
    await module.setup()
    task = asyncio.create_task(module.listen())
    await eventually(lambda: broker.connects >= 1 and broker._clients and broker._clients[0].topics)
    return task


async def stopped(task, context):
    context.stopping = True
    await asyncio.wait_for(task, 5)


def values(context):
    return [stored for stored, _ in context.stored]


async def test_values_from_payloads_and_from_their_json(caplog):
    async with PlayedBroker() as broker:
        module, context = subscriber(
            broker.port,
            {"topic": "tank/temp"},
            {"topic": "house/+/air", "path": "humidity", "kind": "humidity", "unit": "percent"},
            {"topic": "house/+/air", "path": "sensors[1].co2", "kind": "co2", "unit": "ppm"},
        )
        task = await listening(module, context, broker)
        # The two topics are subscribed to once each
        await eventually(lambda: sorted(broker._clients[0].topics) == ["house/+/air", "tank/temp"])
        broker.say("tank/temp", "21.5")
        await eventually(lambda: values(context) == [{0: 21.5}])
        # Two values from one payload, by a topic with a wildcard
        broker.say("house/bedroom/air", '{"humidity": 55, "sensors": [{"co2": 1}, {"co2": 812}]}')
        await eventually(lambda: len(values(context)) == 2)
        assert values(context)[1] == {1: 55.0, 2: 812.0}
        # What isn't a number, or isn't there, is said and not stored
        caplog.set_level(logging.WARNING)
        broker.say("tank/temp", "warm")
        broker.say("house/bedroom/air", '{"humidity": 60}')
        broker.say("house/bedroom/air", "not json")
        await eventually(lambda: "not json" in caplog.text)
        assert values(context)[2:] == [{1: 60.0}]
        assert "Not a number: 'warm'" in caplog.text and "nothing at sensors" in caplog.text
        await stopped(task, context)


def test_a_value_is_found_in_a_payload():
    assert mqtt_subscribe.value_at(" 3.5 ", "") == 3.5
    many = '{"a": {"b": [true, "ON", "12"], "pm-2.5": 7}, "soil-temp": 8, "x.y": 9, '
    many += '"s": [{"id": "in", "t": 1}, {"id": "out", "t": 2}]}'
    for expression, value in (
        ("a.b[0]", 1.0),
        ("a.b[1]", 1.0),
        ("a.b[-1]", 12.0),
        ('a."pm-2.5"', 7.0),
        # A name at the top as it is, whatever is in it
        ("soil-temp", 8.0),
        ("x.y", 9.0),
        ("s[?id=='out'].t | [0]", 2.0),
        ("max(s[].t)", 2.0),
        ("length(s)", 2.0),
    ):
        assert mqtt_subscribe.value_at(many, expression) == value
    for payload, path, said in (
        ('{"a": 1}', "b", "nothing at b"),
        ('{"a": [1]}', "a[3]", r"nothing at a\[3\]"),
        ('{"a": {"b": 1}}', "a", 'Not a number: {"b": 1}'),
        ('{"s": [{"t": 1}]}', "s[].t", r"Not a number: \[1\]"),
        ('{"a": "x"}', "abs(a)", "abs"),
        ("no JSON", "a", "isn't JSON"),
        ("off", "", None),
    ):
        if said is None:
            assert mqtt_subscribe.value_at(payload, path) == 0.0
            continue
        with pytest.raises(ValueError, match=said):
            mqtt_subscribe.value_at(payload, path)


async def test_no_message_for_a_while_is_said_until_the_next(monkeypatch):
    monkeypatch.setattr(mqtt_subscribe, "LOOK_EVERY", 0.05)
    async with PlayedBroker() as broker:
        module, context = subscriber(broker.port, {"topic": "door"}, silence=0.3)
        task = await listening(module, context, broker)
        await eventually(lambda: context.problems)
        assert context.problems[0].startswith("No message on door for")
        # Said once, not again every look
        await asyncio.sleep(0.2)
        assert len(context.problems) == 1
        broker.say("door", "1")
        await eventually(lambda: context.problems[-1] == "")
        await stopped(task, context)


async def test_a_broker_that_isnt_there_or_goes():
    async with PlayedBroker() as gone:
        port = gone.port
    module, context = subscriber(port, {"topic": "t"})
    await module.setup()
    with pytest.raises(ModuleError, match=f"The MQTT broker at 127.0.0.1:{port} didn't answer"):
        await module.listen()
    async with PlayedBroker() as broker:
        module, context = subscriber(broker.port, {"topic": "t"})
        task = await listening(module, context, broker)
        broker.drop_all()
        # The device is started again by the daemon, which connects again
        with pytest.raises(ModuleError, match="Lost the MQTT broker"):
            await asyncio.wait_for(task, 5)


async def test_a_retained_value_is_stored_only_at_the_time_it_says(monkeypatch):
    monkeypatch.setattr(mqtt_subscribe, "LOOK_EVERY", 0.05)
    async with PlayedBroker() as broker:
        # Published retained before the device started, by sensors that have gone quiet since
        broker.keep("door", "1")
        broker.keep("tele/kitchen/SENSOR", '{"Time": "2026-12-20T08:00:00+00:00", "AM2301": {"Temperature": 22.4}}')
        module, context = subscriber(
            broker.port,
            {"topic": "door"},
            {"topic": "tele/+/SENSOR", "path": "AM2301.Temperature", "time_path": "Time"},
            silence=0.3,
        )
        task = await listening(module, context, broker)
        # The one that says when it was measured is stored at that time; the other isn't stored
        await eventually(lambda: context.stored)
        assert context.stored == [({1: 22.4}, datetime(2026, 12, 20, 8, 0, tzinfo=UTC))]
        # Neither is a sign the sensors are there
        await eventually(lambda: context.problems)
        assert len(context.problems) == 1 and context.problems[0].startswith("No message on")
        # A fresh one without a time: stored now
        broker.say("door", "0")
        await eventually(lambda: len(context.stored) == 2)
        assert context.stored[1] == ({0: 0.0}, None) and context.problems[-1] == ""
        await stopped(task, context)


def test_a_time_is_found_in_a_payload():
    at = mqtt_subscribe.time_at
    assert at('{"t": "2026-12-20T08:00:00Z"}', "t") == datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    assert at('{"t": 1797700000}', "t") == datetime.fromtimestamp(1797700000, UTC)
    assert at('{"t": 1797700000123}', "t") == datetime.fromtimestamp(1797700000.123, UTC)
    # Without a zone: this computer's
    naive = datetime(2026, 12, 20, 8, 0)
    assert at('{"t": "2026-12-20T08:00:00"}', "t") == naive.astimezone().astimezone(UTC)
    # A device whose clock isn't set yet, and a time that's still to come: not when it was measured
    future = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    for payload, said in (
        ('{"t": "soon"}', "Not a time"),
        ('{"t": true}', "Not a time"),
        ('{"u": 1}', "nothing at t"),
        ('{"t": "1970-01-01T00:00:15"}', "before its clock was set"),
        ('{"t": 15}', "before its clock was set"),
        (f'{{"t": "{future}"}}', "ahead of this computer's"),
    ):
        with pytest.raises(ValueError, match=said):
            at(payload, "t")


def test_a_topic_that_cant_be_subscribed_to_is_refused():
    for topic in ("a/#/b", "a+/b", ""):
        with pytest.raises(ModuleError, match="isn't a topic to subscribe to"):
            mqtt_subscribe.MqttSubscribe.validate(SimpleNamespace(values=[value("ok/+/fine"), value(topic)]))
    mqtt_subscribe.MqttSubscribe.validate(SimpleNamespace(values=[value("tele/+/SENSOR"), value("#")]))


def value(topic, path=None, time_path=None):
    return SimpleNamespace(topic=topic, path=path, time_path=time_path)


def test_a_number_that_is_too_big_is_left_out_like_any_other():
    for text, path in (("Infinity", "ceil(a)"), ("9" * 400, "a"), ("9" * 400, "ceil(a)")):
        with pytest.raises(ValueError, match="too many digits|ceil"):
            _json.number(_json.at(json.loads(f'{{"a": {text}}}'), path))
    with pytest.raises(ValueError, match="Not a time: 999"):
        mqtt_subscribe.time_at(f'{{"a": {"9" * 400}}}', "a")


def test_an_expression_that_isnt_one_is_refused():
    for path in ("sensors.0.temperature", "a b.c", "a[", "'"):
        with pytest.raises(ModuleError, match="Value 2: .* isn't a JMESPATH expression: "):
            mqtt_subscribe.MqttSubscribe.validate(SimpleNamespace(values=[value("t"), value("t", path)]))
    with pytest.raises(ModuleError, match="The time of value 1: "):
        mqtt_subscribe.MqttSubscribe.validate(SimpleNamespace(values=[value("t", "a", "b..c")]))
    fine = [value("t", path) for path in ("soil-temp", " a ", "a[0].b", "s[?id=='x'].t | [0]", "")]
    mqtt_subscribe.MqttSubscribe.validate(SimpleNamespace(values=fine))
