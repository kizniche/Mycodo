# The fixtures of other files are used by name
# ruff: noqa: F811
"""Regulate pH and EC in the daemon, with a relay and a pump that gives a volume."""

import contextlib
from datetime import UTC, datetime, timedelta

import pytest

from ..helpers import eventually
from .test_builtin_actions import builtin  # noqa: F401
from .test_methods import humidity, probe, service, temperature  # noqa: F401
from .test_outputs import DOSER, add, daemon, valves  # noqa: F401
from .test_regulating import air, goes_to, on, shows  # noqa: F401

pytestmark = pytest.mark.anyio


@pytest.fixture
def doser(registry, devices, write_module):
    """A pump that gives a volume, and says when that's over."""
    cls = registry.add_file(write_module(DOSER, "doser.py"), "builtin").cls
    device = devices.update(devices.add("output", "doser").id, enabled=True)
    return cls, device


def made(devices, probe, period=0.3, **options):
    """What it measures is a temperature here: it goes by any number."""
    # On a slow computer more doses can be given than a test waits for: it isn't stopped after some
    options = {"ph_measurement": temperature(probe), "effect_doses": 0} | options
    device = devices.add("function", "regulate_ph_ec", options=options)
    return devices.update(device.id, period=period, enabled=True)


async def dosed(daemon, devices, device, channel):
    """What was recorded of a solution."""
    await daemon.writer.flush()
    found = next(one for one in devices.get(device.id).measurements if one.channel == channel)
    since, until = datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(hours=1)
    return [round(point.value, 6) for point in await daemon.store.range(found.id, since, until)]


async def test_it_can_be_added_before_anything_is_chosen(devices, builtin):
    assert not devices.add("function", "regulate_ph_ec").enabled


async def test_a_relay_is_on_for_one_dose_at_a_time(daemon, devices, valves, builtin, probe, air):
    relay = add(devices, "Pumps").channels[0]
    air(6.5)
    # Long enough that the relay is seen to be off in between, also on a slow computer
    device = made(devices, probe, period=1.5, ph_lower_output=on(relay), ph_lower_seconds=0.1)
    await daemon.start()
    await goes_to(daemon, relay, "on")
    await goes_to(daemon, relay, "off")

    def switched():
        calls = [call[1] for call in valves.calls if call[0] == 0]
        # Without the "off" that it starts with
        return calls[calls.index("on") :]

    await eventually(lambda: len(switched()) >= 4)
    assert switched()[:4] == ["on", "off", "on", "off"]
    await shows(daemon, device, "pH 6.5 °C (in range from 5.5 to 6.2 °C)", " doses since")
    air(6.0)
    await shows(daemon, device, "pH 6 °C")
    given = await dosed(daemon, devices, device, 7)
    assert len(given) >= 2 and set(given) == {0.1}
    assert daemon.status_of(device.id).state == "running"


async def test_a_volume_is_given_and_the_next_one_waits_until_its_over(
    daemon, devices, valves, builtin, probe, air, doser
):
    cls, pump = doser
    air(6.5)
    device = made(devices, probe, ph_lower_output=on(pump.channels[0]), ph_lower_volume=5)
    await daemon.start()
    await eventually(lambda: cls.left == 5)
    about = daemon.sharing.about(pump.channels[0].id)
    assert about.type == "amount" and about.reports and not about.level
    await shows(daemon, device, "Acid is being given", "5 mL of acid in 1 dose since")
    assert await dosed(daemon, devices, device, 1) == [0.005]
    cls.left = 0
    runner = daemon._runners[pump.id]
    async with runner._turns.turn(0):
        await runner._look(runner.channels[0])
    await eventually(lambda: cls.left == 5)


async def test_an_override_is_left_alone_and_the_dose_is_not_counted(daemon, devices, valves, builtin, probe, air):
    relay = add(devices, "Pumps").channels[0]
    air(6.5)
    device = made(devices, probe, ph_lower_output=on(relay), ph_lower_seconds=0.1)
    await daemon.start()
    await goes_to(daemon, relay, "on")
    await daemon.override(relay.id, "off", by="kyle")
    await shows(daemon, device, "Acid wasn't given")
    before = await dosed(daemon, devices, device, 7)
    with contextlib.suppress(AssertionError):
        await eventually(lambda: daemon._channel_state(relay.id) == "on", 1)
    assert daemon._channel_state(relay.id) == "off"
    assert await dosed(daemon, devices, device, 7) == before


async def test_paused_the_pumps_are_the_users(daemon, devices, valves, builtin, probe, air):
    relay = add(devices, "Pumps").channels[0]
    air(5.9)
    device = made(devices, probe, ph_lower_output=on(relay), ph_lower_seconds=0.1)
    await daemon.start()
    await shows(daemon, device, "pH 5.9")
    assert await daemon.command(device.id, "pause", {}) == "Paused"
    await shows(daemon, device, "Paused")
    await daemon.switch(relay.id, "on", by="kyle")
    await goes_to(daemon, relay, "on")
    assert await daemon.command(device.id, "reset_totals", {"solution": "ph_lower"}) == "Counts from 0 again"
    assert (await daemon.command(device.id, "resume", {})).startswith("It goes on")
    await shows(daemon, device, "pH 5.9")
