"""A measurement stored only when it changes holds its last value: other devices read it so, however old."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from ..helpers import eventually

pytestmark = pytest.mark.anyio

# A door contact closed two hours ago, and nothing since
DOOR = """
from datetime import UTC, datetime, timedelta

from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "door",
    "name": "Door",
    "listens": True,
    "measurements": [{"channel": 0, "kind": "gpio_state", "unit": "bool", "on_change": True}],
}


class Door(Input):
    def listen(self):
        self.store({0: 1.0}, datetime.now(UTC) - timedelta(hours=2))
        while not self.stopping:
            self.sleep(0.05)
"""


async def test_a_value_stored_when_it_changes_holds_until_the_next(daemon, devices, registry, write_module):
    assert registry.add_file(write_module(DOOR, "door.py"), "builtin") is not None
    door = devices.update(devices.add("input", "door").id, enabled=True)
    probe = devices.update(devices.add("input", "probe").id, enabled=True)
    relay = devices.add("output", "relay")
    # Which measurements are stored when they change: what the module says, and an Output's state
    assert [one.on_change for one in door.measurements] == [True]
    assert not any(one.on_change for one in probe.measurements)
    assert [one.on_change for one in relay.measurements] == [True]
    contact = door.measurements[0].id
    await daemon.start()
    await eventually(lambda: daemon.writer.latest(contact) is not None)
    await daemon.writer.flush()
    # Another device asks: closed, though the value is two hours old, because the door is running
    reader = daemon._runners[probe.id]._context
    assert reader.latest(contact, max_age=60) == 1.0
    # And its past values start from what it was at the start of the span
    hour_ago = datetime.now(UTC) - timedelta(hours=1)
    history = await asyncio.to_thread(reader.history, contact, hour_ago)
    assert [value for _, value in history] == [1.0] and history[0][0] < hour_ago
    windows = await asyncio.to_thread(reader.history, contact, hour_ago, None, timedelta(minutes=30))
    assert windows and {value for _, value in windows} == {1.0}
    # The door's Input deactivated: what it's at isn't known from then, and that's stored
    devices.update(door.id, enabled=False)
    await daemon.reload(door.id)
    assert reader.latest(contact, max_age=60) is None and reader.latest(contact) is None
    await daemon.writer.flush()
    # Until a moment from now: a clock can say the same time twice, and the end isn't in the span
    soon = datetime.now(UTC) + timedelta(seconds=1)
    history = await asyncio.to_thread(reader.history, contact, hour_ago, soon)
    assert [value for _, value in history] == [1.0, -1.0]
    # A window after it holds nothing: the door was closed until it was deactivated, and then not known
    windows = await asyncio.to_thread(reader.history, contact, hour_ago, None, timedelta(hours=2))
    assert windows and {value for _, value in windows} == {1.0}
