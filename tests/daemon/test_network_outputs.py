"""An output that's an async def module on the daemon's loop: MQTT, through a played broker."""

import asyncio
import sys
from pathlib import Path

import pytest

from mycodo.builtin.outputs import mqtt_on_off
from mycodo.daemon.daemon import Daemon

from ..builtin.played_broker import PlayedBroker
from ..helpers import eventually

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    # paho asks the loop to watch its socket, which Windows' default loop can't do. Mycodo runs on Linux.
    if sys.platform == "win32":
        return ("asyncio", {"loop_factory": asyncio.SelectorEventLoop})
    return "asyncio"


async def test_an_mqtt_output_is_switched_timed_and_stopped_by_the_daemon(database, registry, store, devices, tmp_path):
    assert registry.add_file(Path(mqtt_on_off.__file__), "builtin") is not None
    async with PlayedBroker() as broker:
        device = devices.add(
            "output",
            "mqtt_on_off",
            name="Pump",
            options={
                "host": "127.0.0.1",
                "port": broker.port,
                "topic": "tank/pump",
                "payload_on_for": "on {seconds}",
                "state_topic": "tank/pump/state",
            },
        )
        device = devices.update(device.id, enabled=True)
        channel = device.channels[0]
        daemon = Daemon(
            database, registry, store, pending_file=tmp_path / "pending.jsonl", running_file=tmp_path / "running"
        )
        await daemon.start()
        try:
            # It starts as its startup state says: off, published
            await eventually(
                lambda: daemon.status_of(device.id) is not None and daemon.status_of(device.id).state == "running"
            )
            assert [one.payload for one in await broker.wait_for(1)] == ["off"]
            # On for a time: the device is told the time, and Mycodo's timer sends the off
            state = await daemon.switch(channel.id, "on", duration=0.3, by="the user kyle")
            assert state.state == "on" and state.until is not None
            assert [one.payload for one in await broker.wait_for(3)] == ["off", "on 0.3", "off"]
            # What the device says on its state topic is what it reports, read after a switch
            assert daemon.channel_states()[0].reported is None
            broker.say("tank/pump/state", "off")
            await asyncio.sleep(0.2)
            state = await daemon.switch(channel.id, "off", by="the user kyle")
            assert state.reported is False and state.problem == ""
        finally:
            await daemon.stop()
        # Stopped: its shutdown state, published before the connection is closed
        assert [one.payload for one in broker.published] == ["off", "on 0.3", "off", "off", "off"]
