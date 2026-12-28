# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""What a regulating Function asks of Mycodo besides its outputs: to stand down, to change an option of its own,
and what's known of a channel and a measurement."""

import asyncio
import dataclasses

import pytest

from mycodo.module import About, ModuleError, uptime

from ..conftest import SENSOR
from ..helpers import eventually
from .test_outputs import add, daemon, never_together, sets, valves  # noqa: F401

pytestmark = pytest.mark.anyio

REGULATOR = """
from mycodo.module import Function

MODULE = {
    "kind": "function",
    "id": "regulator",
    "name": "Regulator",
    "period": 0.1,
    "options": [
        {"id": "fan", "type": "channel", "label": "Fan", "controls": True},
        {"id": "level", "type": "measurement", "label": "Level", "live": True},
        {"id": "setpoint", "type": "number", "label": "Setpoint", "default": 20, "max": 30, "live": True},
        {"id": "gain", "type": "number", "label": "Gain", "default": 1},
        {"id": "key", "type": "secret", "label": "Key", "live": True},
    ],
    "commands": [{"id": "command", "label": "Do it"}],
}


class Regulator(Function):
    does = asked = None
    runs = []
    said = []

    def run(self):
        Regulator.runs.append((self.options.setpoint, self.on_time))
        if Regulator.does is not None:
            Regulator.does(self)

    def command(self):
        Regulator.said.append(Regulator.asked(self))
"""


@pytest.fixture
def regulator(registry, write_module):
    found = registry.add_file(write_module(REGULATOR, "regulator.py"), "builtin")
    assert registry.problems == {}
    return found.cls


def function(devices, name="PID", period=0.1, **options):
    device = devices.add("function", "regulator", name=name, options=options)
    return devices.update(device.id, period=period, enabled=True)


def on(channel):
    return {"channel": channel.id}


async def ran(cls, times=2):
    before = len(cls.runs)
    await eventually(lambda: len(cls.runs) >= before + times)


async def test_one_that_stands_down_has_no_say(daemon, devices, valves, regulator):
    fan = add(devices, "Fan")
    channel = fan.channels[0]
    regulator.does = lambda self: self.outputs.set(self.options.fan, "on")
    await daemon.start()
    pid = function(devices, fan=on(channel))
    await daemon.reload(pid.id)
    await eventually(lambda: daemon._channel_state(channel.id) == "on")

    regulator.does = lambda self: self.stand_down("Paused")
    await eventually(lambda: daemon._channel_state(channel.id) == "off")
    await ran(regulator)
    # A user can switch it, and it stays so however often it says that it stands down
    await daemon.switch(channel.id, state="on")
    await ran(regulator)
    assert daemon._channel_state(channel.id) == "on"

    regulator.does = lambda self: self.outputs.off(self.options.fan)
    await eventually(lambda: daemon._channel_state(channel.id) == "off")
    with pytest.raises(ValueError, match="override"):
        daemon.sharing._share(channel.id).demand.switch(None, "a user", 0)


async def test_the_next_function_has_its_say_while_one_stands_down(daemon, devices, valves, regulator):
    fan = add(devices, "Fan")
    channel = fan.channels[0]

    def does(self):
        if self.log.extra["device"] == "First":
            return self.stand_down("Paused")
        return self.outputs.set(self.options.fan, "on")

    regulator.does = does
    await daemon.start()
    for name in ("First", "Second"):
        await daemon.reload(function(devices, name, fan=on(channel)).id)
    await eventually(lambda: daemon._channel_state(channel.id) == "on")
    assert daemon.sharing.about(channel.id) == About("on_off")


async def test_a_paused_one_takes_nothing_over_as_its_started_again(daemon, devices, valves, regulator):
    fan = add(devices, "Fan")
    channel = fan.channels[0]
    regulator.does = lambda self: self.stand_down("Paused")
    await daemon.start()
    pid = function(devices, period=60, fan=on(channel))
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    await daemon.switch(channel.id, state="on")

    before = len(sets(valves))
    regulator.runs.clear()
    devices.update(pid.id, options={"fan": on(channel), "gain": 2})
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    await asyncio.sleep(0.05)
    assert daemon._channel_state(channel.id) == "on"
    assert len(sets(valves)) == before

    # Deactivated, it's forgotten that it was paused
    devices.update(pid.id, enabled=False)
    await daemon.reload(pid.id)
    regulator.does = lambda self: self.waiting("Nothing yet")
    regulator.runs.clear()
    devices.update(pid.id, enabled=True)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    assert daemon.sharing.controlled_by(channel.id) == "PID"


async def test_it_changes_an_option_of_its_own(daemon, devices, regulator, caplog):
    await daemon.start()
    pid = function(devices, period=60, key="hidden")
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)

    def raise_twice(self):
        # It has the new one at once: a second one counts from it
        for _ in range(2):
            self.save_options(setpoint=self.options.setpoint + 1)
        return self.options.setpoint

    regulator.asked = raise_twice
    with caplog.at_level("INFO"):
        await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == 22
    saved = devices.get(pid.id, secrets=True).options
    assert (saved["setpoint"], saved["key"]) == (22, "hidden")
    assert "PID: Setpoint: 21, was 20" in caplog.text
    # It's run with it, and wasn't started again
    await eventually(lambda: regulator.runs[-1] == (22, False))


async def test_the_same_value_isnt_written_again(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    regulator.asked = lambda self: self.save_options(setpoint=20)
    before = devices.get(pid.id).updated_at
    await daemon.command(pid.id, "command", {})
    assert devices.get(pid.id).updated_at == before


async def test_what_it_cant_change_itself(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)

    async def refused(**values):
        regulator.asked = lambda self: self.save_options(**values)
        with pytest.raises(ModuleError) as error:
            await daemon.command(pid.id, "command", {})
        return str(error.value)

    # One that starts it again, one that chooses what it reads, a password, one there isn't, one that's too high
    assert "isn't one that a module can change" in await refused(gain=3)
    assert "isn't one that a module can change" in await refused(level=None)
    assert "isn't one that a module can change" in await refused(key="mine")
    assert "no option 'nothing'" in await refused(nothing=1)
    assert "30" in await refused(setpoint=31)
    assert devices.get(pid.id).options["setpoint"] == 20


async def test_settings_read_before_it_changed_one_dont_put_the_old_one_back(daemon, devices, regulator):
    await daemon.start()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs)
    old = devices.get(pid.id, secrets=True)
    regulator.asked = lambda self: self.save_options(setpoint=25)
    await daemon.command(pid.id, "command", {})

    daemon._runners[pid.id].refresh(old)
    await asyncio.sleep(0.05)
    regulator.asked = lambda self: self.options.setpoint
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == 25


async def test_a_run_that_changes_an_option_isnt_run_again_for_it(daemon, devices, regulator):
    await daemon.start()
    regulator.does = lambda self: self.save_options(setpoint=self.options.setpoint - 1)
    regulator.runs.clear()
    pid = function(devices, period=60)
    await daemon.reload(pid.id)
    await eventually(lambda: devices.get(pid.id).options["setpoint"] == 19)
    await asyncio.sleep(0.1)
    assert regulator.runs == [(20, True)]


async def test_which_runs_are_its_periods(daemon, devices, regulator):
    await daemon.start()
    regulator.runs.clear()
    pid = function(devices, period=0.3)
    await daemon.reload(pid.id)
    await eventually(lambda: regulator.runs == [(20, True)])
    devices.update(pid.id, options={"setpoint": 21})
    await daemon.reload(pid.id)
    await eventually(lambda: len(regulator.runs) >= 3)
    assert regulator.runs[:3] == [(20, True), (21, False), (21, True)]


async def test_what_is_known_of_a_channel(daemon, devices, valves, regulator):
    fan = add(devices, "Fan")
    channel = fan.channels[0]
    await daemon.start()
    pid = function(devices, fan=on(channel))
    await daemon.reload(pid.id)
    regulator.asked = lambda self: self.outputs.about(self.options.fan)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == About("on_off")

    devices.update_channel(channel.id, settings={"min_on": 60, "min_off": 300})
    await daemon.reload(fan.id)
    await daemon.override(channel.id, "on", by="kyle")
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == About("on_off", 60, 300, "kyle")


async def test_a_value_as_its_user_reads_it(daemon, devices, regulator, registry, write_module):
    registry.add_file(write_module(SENSOR, "test_sensor.py"), "builtin")
    sensor = devices.add("input", "test_sensor", name="Sensor")
    measurement = next(one for one in sensor.measurements if one.kind == "temperature")
    devices.update_measurement(measurement.id, display_unit="fahrenheit")
    await daemon.start()
    pid = function(devices, level={"measurement": measurement.id})
    await daemon.reload(pid.id)
    regulator.asked = lambda self: self.with_unit(self.options.level, 22.456)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == "72.42 °F"

    # Another unit is taken up without starting anything again
    devices.update_measurement(measurement.id, display_unit="kelvin")
    await daemon.units_changed(sensor.id)
    await daemon.command(pid.id, "command", {})
    assert regulator.said[-1] == "295.61 K"


def test_a_time_that_counts_from_when_the_computer_started(tmp_path, monkeypatch):
    boot = tmp_path / "boot_id"
    monkeypatch.setattr(uptime, "BOOT_ID", boot)
    # Without one it can't be said
    assert uptime.since(uptime.now().plain()) is None
    boot.write_text("one\n")
    saved = uptime.now()
    before = dataclasses.replace(saved, seconds=saved.seconds - 100).plain()
    assert uptime.since(before) == pytest.approx(100, abs=1)
    boot.write_text("two\n")
    assert uptime.since(before) is None
    assert [uptime.since(one) for one in (None, "one", ["two"], ["two", None], ["two", True])] == [None] * 5
