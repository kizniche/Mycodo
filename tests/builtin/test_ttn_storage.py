"""The Things Network Input, against a played Storage Integration."""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from mycodo.builtin.inputs import ttn_storage
from mycodo.module import ModuleError
from mycodo.module.testing import FakeContext, create

pytestmark = pytest.mark.anyio
KEY = "NNSXS.PLAYED.KEY"


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Storage:
    """Answers as The Things Stack does: a line of JSON for each message, the oldest first."""

    def __init__(self, monkeypatch):
        self.messages, self.asked, self.answer = [], [], None
        # Whether a message at the time that's asked from is sent again
        self.with_the_last = False
        # How the gateways heard each message
        self.heard = None

        def client(key):
            headers = {"Authorization": f"Bearer {key}"}
            return httpx.AsyncClient(headers=headers, transport=httpx.MockTransport(self._answer))

        monkeypatch.setattr(ttn_storage, "client_for", client)

    def _answer(self, request):
        self.asked.append(request)
        if self.answer is not None:
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        after, limit = request.url.params.get("after", ""), int(request.url.params["limit"])
        order = ttn_storage._order
        kept = [
            one for one in self.messages if order(one[0]) > order(after) or (self.with_the_last and one[0] == after)
        ]
        lines = []
        for time, payload in kept[:limit]:
            uplink = {} if payload is None else {"decoded_payload": payload}
            if self.heard is not None and "rx_metadata" in request.url.params["field_mask"]:
                uplink["rx_metadata"] = self.heard
            lines.append(json.dumps({"result": {"received_at": time, "uplink_message": uplink}}))
        return httpx.Response(200, text="\n".join(lines) + ("\n" if lines else ""))


@pytest.fixture
def storage(monkeypatch):
    return Storage(monkeypatch)


def node(*paths, state=None, signal=False, **options):
    """The Input with these values listed, on the channels after the two of the signal."""
    items = [{"id": str(uuid.uuid4()), "path": path, "kind": "temperature", "unit": "celsius"} for path in paths]
    channels = {place: SimpleNamespace(id=item["id"]) for place, item in enumerate(items, 2)}
    if signal:
        channels |= {0: SimpleNamespace(id="signal"), 1: SimpleNamespace(id="noise")}
    context = FakeContext(measurements=channels)
    context.state.update(state or {})
    given = {"network": "nam1", "application": "my-app", "device": "node-1", "key": KEY, "values": items}
    return create(ttn_storage.TtnStorage, given | options, context), context


async def test_each_message_is_recorded_at_its_time_and_asked_for_once(storage):
    storage.messages = [
        ("2026-12-28T10:00:00.123456789Z", {"TempC_SHT": 21.5, "Hum_SHT": "55.1", "other": 1}),
        ("2026-12-28T10:20:00Z", {"TempC_SHT": 22, "Hum_SHT": None}),
    ]
    module, context = node("TempC_SHT", "Hum_SHT")
    await module.setup()
    assert await module.ask_now() == "2 messages"
    assert context.stored == [
        ({2: 21.5, 3: 55.1}, datetime(2026, 12, 28, 10, 0, 0, 123456, UTC)),
        ({2: 22.0}, datetime(2026, 12, 28, 10, 20, tzinfo=UTC)),
    ]
    assert context.problems[-1] == ""
    first = storage.asked[0]
    assert first.url.host == "nam1.cloud.thethings.network" and first.headers["Authorization"] == f"Bearer {KEY}"
    assert first.url.path == "/api/v3/as/applications/my-app/devices/node-1/packages/storage/uplink_message"
    assert dict(first.url.params) == {
        "order": "received_at", "limit": "200", "field_mask": "up.uplink_message.decoded_payload"
    }  # fmt: skip
    # Asked again, a bit from before the last one: what's known isn't recorded once more
    context.stored.clear()
    assert await module.ask_now() == "No new message" and context.stored == []
    assert storage.asked[-1].url.params["after"] == "2026-12-28T10:15:00Z"
    storage.messages.append(("2026-12-28T10:20:00.000000001Z", {"TempC_SHT": 23}))
    assert await module.ask_now() == "1 message" and [one[0] for one in context.stored] == [{2: 23.0}]
    # One the server wrote after a later one is recorded, and isn't new
    storage.messages.insert(2, ("2026-12-28T10:19:00Z", {"TempC_SHT": 21}))
    assert await module.ask_now() == "No new message"
    assert context.stored_late[-1][0] == {2: 21.0} and len(context.stored) == 2
    await module.teardown()


async def test_the_last_value_is_known_again_after_a_start(storage):
    times = ["2026-12-28T08:00:00Z", "2026-12-28T09:30:00Z", "2026-12-28T10:20:00Z"]
    storage.messages = [(time, {"t": place}) for place, time in enumerate(times)]
    module, context = node("t")
    await module.setup()
    assert await module.ask_now() == "3 messages"
    again, context = node("t", "u", state=context.state)
    await again.setup()
    assert await again.ask_now() == "No new message"
    assert storage.asked[-2].url.params["after"] == "2026-12-28T09:20:00Z"
    assert [values[2] for values, _ in context.stored] == [1.0, 2.0] and context.stored_late == context.stored
    # What's wrong with its messages is known again as well
    assert context.problems[-1] == "No value is found with u in its messages. They have: t"


async def test_of_several_messages_only_the_newest_is_a_new_value(storage, monkeypatch):
    monkeypatch.setattr(ttn_storage, "PAGE", 2)
    storage.messages = [(f"2026-12-28T1{place}:00:00Z", {"t": place}) for place in range(5)]
    module, context = node("t")
    await module.setup()
    await module.ask_now()
    assert [values[2] for values, _ in context.stored] == [0, 1, 2, 3, 4]
    assert [values[2] for values, _ in context.stored_late] == [0, 1, 2, 3]
    # A network that goes away in the middle, with more to come: the newest there was so far isn't a new one
    storage.messages += [(f"2026-12-28T1{place}:00:00Z", {"t": place}) for place in range(5, 9)]
    context.stored.clear(), context.stored_late.clear()
    page, asked = module._page, []

    async def breaks(after):
        asked.append(after)
        if len(asked) == 2:
            raise ModuleError("away")
        return await page(after)

    monkeypatch.setattr(module, "_page", breaks)
    with pytest.raises(ModuleError, match="away"):
        await module.ask_now()
    assert [values[2] for values, _ in context.stored] == [values[2] for values, _ in context.stored_late] == [5]
    await module.ask_now()
    assert [values[2] for values, _ in context.stored] == [5, 6, 7, 8]
    assert [values[2] for values, _ in context.stored_late] == [5, 6, 7]
    # After an answer that wasn't full there was no more: it's new
    monkeypatch.setattr(ttn_storage, "PAGE", 10)
    storage.messages.append(("2026-12-28T19:00:00Z", {"t": 9}))
    asked.clear()
    with pytest.raises(ModuleError, match="away"):
        await module.ask_now()
    assert context.stored[-1][0] == {2: 9.0} and context.stored_late[-1][0] == {2: 7.0}


async def test_a_message_without_the_listed_values_isnt_the_new_one(storage):
    storage.heard = [{"rssi": -97, "snr": 8}]
    storage.messages = [("2026-12-28T10:00:00Z", {"t": 1}), ("2026-12-28T10:01:00Z", {"version": 2})]
    module, context = node("t", signal=True)
    await module.setup()
    assert await module.ask_now() == "2 messages"
    assert [values for values, _ in context.stored_late] == [{0: -97.0, 1: 8.0}]
    new = next(values for values, time in context.stored if time.minute == 0)
    # What an Action gets as {value} is the first one: not the signal
    assert new == {2: 1.0, 0: -97.0, 1: 8.0} and next(iter(new)) == 2
    # Alone, it's the new one: the signal is
    storage.messages.append(("2026-12-28T10:30:00Z", {"version": 2}))
    await module.ask_now()
    assert len(context.stored) == 3 and len(context.stored_late) == 1


async def test_all_is_read_once_more_by_the_loop(storage):
    storage.messages = [(f"2026-12-28T1{place}:00:00Z", {"t": place}) for place in range(3)]
    module, context = node("t")
    await module.setup()
    task = asyncio.create_task(module.listen())
    async with asyncio.timeout(10):
        while len(context.stored) < 3:
            await asyncio.sleep(0.01)
        storage.answer = httpx.ConnectError("away")
        assert "once more" in await module.read_again()
        while not context.problems[-1]:
            await asyncio.sleep(0.01)
        # Not forgotten: at the next time
        storage.answer = None
        storage.messages.append(("2026-12-28T13:00:00Z", {"t": 3}))
        module.soon = True
        while len(context.stored) < 7:
            await asyncio.sleep(0.01)
        context.stopping = True
        await task
    assert [values[2] for values, _ in context.stored[3:]] == [0, 1, 2, 3]
    assert [values[2] for values, _ in context.stored_late[2:]] == [0, 1, 2]
    assert context.state["at"]["received_at"] == "2026-12-28T13:00:00Z"


async def test_a_message_that_cant_be_read_holds_up_no_other(storage, caplog):
    def line(time, payload):
        return json.dumps({"result": {"received_at": time, "uplink_message": {"decoded_payload": payload}}})

    # A formatter that makes text of bytes: the character is the end of a line elsewhere, but not in JSON
    text = line("2026-12-28T10:00:00Z", {"t": 1, "x": "a"}).replace('"a"', '"a\u0085b"')
    lines = [text, '{"result": {"received_at": "yesterday"}}', "<", line("2026-12-28T11:00:00Z", {"t": 2})]
    storage.answer = httpx.Response(200, content="\n".join(lines).encode())
    module, context = node("t")
    await module.setup()
    assert await module.ask_now() == "2 messages"
    assert [values[2] for values, _ in context.stored] == [1.0, 2.0] and context.problems[-1] == ""
    # What came before the server broke off is recorded
    lines = [line("2026-12-28T12:00:00Z", {"t": 3}), '{"error": {"message": "stream reset"}}']
    storage.answer = httpx.Response(200, content="\n".join(lines).encode())
    with pytest.raises(ModuleError, match="broke off: stream reset"):
        await module.ask_now()
    assert context.stored_late[-1][0] == {2: 3.0} and context.state["at"]["received_at"] == "2026-12-28T12:00:00Z"


async def test_a_value_that_isnt_a_number_is_said_to_be_there(storage):
    storage.messages = [("2026-12-28T10:00:00Z", {"Work_mode": "Temperature Sensor", "BatV": None, "t": 1})]
    module, context = node("Work_mode", "BatV", "t", "T")
    await module.setup()
    await module.ask_now()
    assert context.problems[-1] == (
        "Work_mode isn't a number: it's 'Temperature Sensor'. BatV isn't a number: it's empty. "
        "No value is found with T in its messages. They have: BatV, Work_mode, t"
    )


async def test_more_messages_than_one_answer_has(storage, monkeypatch):
    monkeypatch.setattr(ttn_storage, "PAGE", 10)
    storage.with_the_last = True
    start = datetime(2026, 12, 1, tzinfo=UTC)
    times = [(start + timedelta(minutes=place)).strftime("%Y-%m-%dT%H:%M:%SZ") for place in range(35)]
    storage.messages = [(time, {"t": place}) for place, time in enumerate(times)]
    module, context = node("t")
    await module.setup()
    assert await module.ask_now() == "35 messages"
    assert [values[2] for values, _ in context.stored] == list(range(35))


async def test_another_device_begins_from_the_beginning(storage):
    storage.messages = [("2026-12-28T10:00:00Z", {"t": 1})]
    module, context = node("t")
    await module.setup()
    await module.ask_now()
    other, context = node("t", state=context.state, device="node-2")
    await other.setup()
    await other.ask_now()
    first = next(one for one in storage.asked if "/node-2/" in one.url.path)
    assert "after" not in first.url.params and len(context.stored) == 1


async def test_a_value_inside_another_and_one_with_a_dot_in_its_name(storage):
    storage.messages = [("2026-12-28T10:00:00Z", {"air": {"temperature": 20.5}, "soil.t": 9, "door": "open"})]
    module, context = node("air.temperature", "soil.t", "door")
    await module.setup()
    await module.ask_now()
    assert context.stored[0][0] == {2: 20.5, 3: 9.0, 4: 1.0}


async def test_the_signal_at_the_gateway_that_heard_it_best(storage):
    storage.messages = [("2026-12-28T10:00:00Z", {"t": 1})]
    storage.heard = [{"rssi": -80, "snr": -3.5}, {"rssi": -97.0, "snr": 8.25}, {"snr": 12}, {}, None]
    module, context = node("t", signal=True)
    await module.setup()
    await module.ask_now()
    assert context.stored[0][0] == {0: -97.0, 1: 8.25, 2: 1.0}
    asked = storage.asked[0].url.params["field_mask"]
    assert asked == "up.uplink_message.decoded_payload,up.uplink_message.rx_metadata"
    # A ratio of 0 is left out by the server
    storage.heard = [{"rssi": -110}, {"rssi": -90, "snr": -7}]
    await module._ask(again=True)
    assert context.stored[1][0] == {0: -110.0, 1: 0.0, 2: 1.0}
    # Nobody says how it was heard
    for storage.heard in ([], "none", [{"rssi": "strong"}]):
        await module._ask(again=True)
        assert context.stored[-1][0] == {2: 1.0}


async def test_a_name_no_message_has_is_said_with_those_there_are(storage):
    storage.messages = [("2026-12-28T10:00:00Z", {"TempC_SHT": 21.5, "BatV": 3})]
    module, context = node("TempC_SHT", "Temp")
    await module.setup()
    await module.ask_now()
    assert context.stored[0][0] == {2: 21.5}
    assert context.problems[-1] == "No value is found with Temp in its messages. They have: BatV, TempC_SHT"
    # Still so when nothing new has come
    await module.ask_now()
    assert context.problems[-1].startswith("No value is found with Temp")
    # A device can have messages of several kinds: one that had the value once is right
    storage.messages.append(("2026-12-28T10:20:00Z", {"Temp": 5}))
    storage.messages.append(("2026-12-28T10:40:00Z", {"version": 2}))
    await module.ask_now()
    assert context.problems[-1] == ""


async def test_messages_without_named_values_and_none_at_all(storage):
    module, context = node("t")
    await module.setup()
    await module.ask_now()
    assert (
        context.problems[-1]
        == "nam1.cloud.thethings.network has no message of node-1 yet. If it has sent some, check the End device ID"
    )
    storage.messages = [("2026-12-28T10:00:00Z", None)]
    await module.ask_now()
    assert "payload formatter" in context.problems[-1] and context.stored == []


async def test_a_device_that_has_gone_quiet(storage):
    old = datetime.now(UTC) - timedelta(hours=5)
    storage.messages = [(old.strftime("%Y-%m-%dT%H:%M:%SZ"), {"t": 1})]
    module, context = node("t", silence=3 * 3600)
    await module.setup()
    await module.ask_now()
    assert context.problems[-1] == "No message from node-1 for 5 hours"
    storage.messages.append((datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), {"t": 2}))
    await module.ask_now()
    assert context.problems[-1] == ""


@pytest.mark.parametrize(
    "answer, said",
    [
        (
            httpx.Response(401, json={"code": 16, "message": "no such key"}),
            "doesn't know the API key \\(no such key\\)",
        ),
        (httpx.Response(403, json={"message": "no rights"}), "no right to read the traffic of my-app"),
        (httpx.Response(404, text="not found"), "no application my-app with a device node-1"),
        (httpx.Response(429), "asked too often"),
        (httpx.Response(502, text="<html>"), "it answered 502"),
        (httpx.Response(200, text="<html>"), "isn't a message"),
        (httpx.Response(200, text='{"result": {"received_at": "yesterday"}}'), "isn't a message"),
        (httpx.Response(200, text='{"error": {"message": "stream reset"}}'), "broke off: stream reset"),
        (httpx.ConnectTimeout(""), "didn't answer within 30 seconds"),
        (httpx.ConnectError("Name or service not known"), "can't be reached: Name or service not known"),
        (httpx.RemoteProtocolError(""), "can't be reached: RemoteProtocolError"),
    ],
)
async def test_what_goes_wrong_is_said_and_never_the_key(storage, answer, said, caplog):
    caplog.set_level(logging.DEBUG)
    storage.answer = answer
    module, context = node("t")
    await module.setup()
    with pytest.raises(ModuleError, match=said) as failed:
        await module.ask_now()
    assert KEY not in str(failed.value) and KEY not in caplog.text
    assert "at" not in context.state


async def test_it_asks_again_after_a_failure_and_stops_when_its_asked_to(storage, monkeypatch):
    storage.answer = httpx.ConnectError("away")
    module, context = node("t", every=60)
    await module.setup()
    waits = asyncio.Queue()

    async def until_the_next_time():
        await waits.get()

    monkeypatch.setattr(module, "_until_the_next_time", until_the_next_time)
    task = asyncio.create_task(module.listen())
    async with asyncio.timeout(5):
        while not context.problems:
            await asyncio.sleep(0.01)
        assert "can't be reached" in context.problems[-1]
        storage.answer, storage.messages = None, [("2026-12-28T10:00:00Z", {"t": 7})]
        waits.put_nowait(None)
        while not context.stored:
            await asyncio.sleep(0.01)
        assert context.problems[-1] == ""
        context.stopping = True
        waits.put_nowait(None)
        await task


async def test_the_wait_ends_when_its_asked_to_stop(storage):
    module, context = node("t", every=43200)
    await module.setup()
    task = asyncio.create_task(module.listen())
    await asyncio.sleep(0.05)
    context.stopping = True
    await asyncio.wait_for(task, 5)


async def test_a_server_of_its_own(storage):
    module, _ = node("t", network="other", host="my-company.eu1.cloud.thethings.industries")
    await module.setup()
    await module.ask_now()
    assert storage.asked[0].url.host == "my-company.eu1.cloud.thethings.industries"
    for wrong in ("https://ttn.example.org", "ttn.example.org/console", "a b"):
        with pytest.raises(ModuleError, match="host name"):
            ttn_storage.TtnStorage.validate(SimpleNamespace(network="other", host=wrong, key=None))
    with pytest.raises(ModuleError, match="not an API key of The Things Network"):
        ttn_storage.TtnStorage.validate(SimpleNamespace(network="eu1", host=None, key="NNSXS.\u2026"))
    # Just added: nothing is set yet
    ttn_storage.TtnStorage.validate(SimpleNamespace(network=None, host=None, key=None))


async def test_an_id_stays_in_its_place_in_the_address(storage):
    module, _ = node("t", device="../other?x=1")
    await module.setup()
    await module.ask_now()
    assert storage.asked[0].url.raw_path.startswith(
        b"/api/v3/as/applications/my-app/devices/..%2Fother%3Fx%3D1/packages/storage/uplink_message?"
    )
