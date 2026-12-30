# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""Outputs that are left as they are, that are sent a command again, and whose duty cycle is recorded inverted."""

import asyncio

import pytest

from mycodo.daemon import demand, outputs
from mycodo.daemon.demand import DEFAULT, Demand, Want
from mycodo.module import ModuleError
from mycodo.registry import Registry
from mycodo.services import DeviceService, ServiceError

from ..helpers import eventually
from .test_linked import link, linked  # noqa: F401
from .test_outputs import VALVES, add, daemon, never_together, recorded, running, sets, state_of, valves  # noqa: F401
from .test_sharing import at, wanted

pytestmark = pytest.mark.anyio

LIGHT = {0: {"default": "keep", "shutdown": "keep"}}


async def test_nothing_is_switched_when_mycodo_starts(daemon, devices, valves):
    valves.hardware = {0: True, 2: 35.0}
    light = add(devices, "Light", settings={**LIGHT, 1: {"default": "on"}, 2: {"default": "keep"}})
    await daemon.start()
    await running(daemon, light)
    await asyncio.sleep(0.1)
    assert sets(valves) == [(1, "on", None, None)]
    # What it's at is what the hardware says
    now = state_of(daemon, light)
    assert (now.state, now.by) == ("on", "startup (left as it was)") and now.since is not None
    assert (state_of(daemon, light, 2).state, state_of(daemon, light, 2).amount) == ("on", 35.0)
    assert await recorded(daemon, light) == [1.0] and await recorded(daemon, light, 2) == [35.0]
    assert wanted(daemon, light)["source"] == "default" and wanted(daemon, light)["state"] == "on"
    # By hand as any other
    await daemon.switch(light.channels[0].id, "off", by="the user kyle")
    assert sets(valves, 0) == [(0, "off", None, None)]


async def test_hardware_that_cant_say_is_not_known_until_it_can(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(valves, "reads", False)
    light = add(devices, "Light", settings=LIGHT)
    await daemon.start()
    await running(daemon, light)
    await asyncio.sleep(0.1)
    assert sets(valves, 0) == [] and state_of(daemon, light).state == "unknown"
    assert await recorded(daemon, light) == [-1.0]
    # Saved settings of its module don't switch it either
    await daemon.reload(light.id)
    devices.update(light.id, options={"address": "2"})
    await daemon.reload(light.id)
    await eventually(lambda: valves.calls.count(("setup",)) == 2)
    await running(daemon, light)
    await asyncio.sleep(0.05)
    assert sets(valves, 0) == [] and state_of(daemon, light).state == "unknown"
    # The next look finds out
    monkeypatch.setattr(valves, "reads", True)
    valves.hardware[0] = True
    runner = daemon._runners[light.id]
    await runner._look_at_each()
    assert state_of(daemon, light).state == "on" and await recorded(daemon, light) == [-1.0, 1.0]
    await runner._look_at_each()
    assert await recorded(daemon, light) == [-1.0, 1.0] and sets(valves, 0) == []


async def test_what_its_never_on_together_with_waits_until_its_known(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(valves, "reads", False)
    tank = add(devices, settings=LIGHT, enabled=False)
    never_together(devices, tank.channels[0], tank.channels[1])
    tank = devices.update(tank.id, enabled=True)
    await daemon.start()
    await running(daemon, tank)
    with pytest.raises(Exception, match="isn't known whether Tank: Inlet is off"):
        await daemon.switch(tank.channels[1].id, "on")
    await daemon.switch(tank.channels[0].id, "off")
    assert (await daemon.switch(tank.channels[1].id, "on")).state == "on"


@pytest.mark.parametrize("how", ["switch", "hold"])
@pytest.mark.parametrize("saved", [False, True])
async def test_an_off_isnt_lost_before_its_known_what_its_at(daemon, devices, valves, monkeypatch, how, saved):
    monkeypatch.setattr(valves, "reads", False)
    heater = add(devices, "Heater", settings=LIGHT)
    await daemon.start()
    await running(daemon, heater)
    channel, runner = heater.channels[0].id, daemon._runners[heater.id]
    valves.fail = ModuleError("The broker is gone")
    with pytest.raises(ModuleError, match="broker"):
        await (daemon.switch(channel, "off", by="kyle") if how == "switch" else daemon.hold(channel, "off", by="kyle"))
    assert state_of(daemon, heater).overdue
    # Its answer comes before the next try
    monkeypatch.setattr(valves, "reads", True)
    valves.hardware[0] = True
    await runner._look_at_each()
    if saved:
        # Started again meanwhile, by other settings
        devices.update(heater.id, options={"address": "2"})
        valves.fail = None
        await daemon.reload(heater.id)
    else:
        assert state_of(daemon, heater).overdue
        valves.fail = None
    held = "off" if how == "hold" else None
    await eventually(lambda: (state_of(daemon, heater).state, state_of(daemon, heater).hold) == ("off", held))
    await eventually(lambda: not state_of(daemon, heater).overdue)
    assert valves.hardware[0] is False
    await asyncio.sleep(0.05)
    assert wanted(daemon, heater)["state"] == "off"


async def test_an_action_leaves_it_on_and_what_controls_it_doesnt(daemon, devices, valves):
    light = add(devices, "Light", settings=LIGHT)
    await daemon.start()
    await running(daemon, light)
    channel, share = light.channels[0].id, daemon.sharing
    share.ask(channel, "s", "Sunset", True, action=True)
    await at(daemon, light, "on", "Sunset")
    # The Function is deactivated: what its Action switched on stays
    share.leave("s")
    await asyncio.sleep(0.05)
    assert state_of(daemon, light).state == "on" and wanted(daemon, light)["source"] == "default"
    # For a time: off afterwards
    share.ask(channel, "s", "Sunset", True, lasts=0.2, action=True)
    await asyncio.sleep(0.05)
    assert state_of(daemon, light).until is not None
    await at(daemon, light, "off")
    await eventually(lambda: wanted(daemon, light)["asking"] == [])
    # A PID that's deactivated or fails leaves nothing on
    for failed in (False, True):
        share.control(channel, "p", "PID")
        share.ask(channel, "p", "PID", True)
        await at(daemon, light, "on", "PID")
        share.leave("p", failed=failed)
        await at(daemon, light, "off", "its default state")
    # By hand it stays
    await daemon.switch(channel, "on", by="the user kyle")
    await asyncio.sleep(0.05)
    assert state_of(daemon, light).state == "on"


async def test_a_function_that_starts_and_never_knows(daemon, devices, valves, monkeypatch):
    monkeypatch.setattr(demand, "LEFT_WAITING", 0.2)
    valves.hardware = {0: True}
    light = add(devices, "Light", settings=LIGHT)
    await daemon.start()
    await running(daemon, light)
    daemon.sharing.control(light.channels[0].id, "p", "PID", knows=False)
    await asyncio.sleep(0.1)
    assert state_of(daemon, light).state == "on" and sets(valves, 0) == []
    await at(daemon, light, "off")


async def test_saving_it_switches_nothing(daemon, devices, valves):
    light = add(devices, "Light", settings={0: {"default": "on"}})
    await daemon.start()
    await running(daemon, light)
    before = sets(valves, 0)
    for default in ("keep", "off", "keep"):
        devices.update_channel(light.channels[0].id, settings={"default": default})
        await daemon.reload(light.id)
        await asyncio.sleep(0.05)
    assert sets(valves, 0) == before and state_of(daemon, light).state == "on"


def test_what_is_left_after_each_that_had_a_say():
    channel = Demand(default=None)
    assert channel.decide(0).stays and channel.decide(0).source == DEFAULT
    channel.is_at = Want(True)
    assert channel.decide(0).want.on and channel.decide(0).stays
    # An override that ends, however it does
    channel.control("p", "PID", 0)
    channel.take_over(Want(True), "kyle", 0, lasts=10)
    channel.leave("p")
    assert channel.decide(5).want.on and channel.decide(5).until == 10
    assert channel.decide(11) == demand.Decision(demand.OFF, DEFAULT)
    channel.forget_ended(11)
    assert not channel.decide(11).stays and not channel.decide(11).want.on
    # Its Output is started again: what was before doesn't count
    channel.ask("a", "A", Want(True), 20, lasts=5, action=True)
    assert channel.decide(26) == demand.Decision(demand.OFF, DEFAULT)
    channel.restarted(26)
    assert channel.decide(26).stays
    # A time that was over before an Action switched it on doesn't end that
    channel.ask("a", "A", Want(True), 30, lasts=5, action=True)
    channel.ask("b", "B", Want(True), 40, action=True)
    channel.leave("b")
    assert channel.decide(41).stays and channel.decide(41).want.on
    # Another output was chosen in a PID's options
    channel.control("p", "PID", 50)
    channel.ask("p", "PID", Want(True), 50)
    channel.lapse("p", 60)
    channel.uncontrol("p")
    assert channel.decide(55).want.on and not channel.decide(61).want.on


async def test_force_command_sends_it_again(daemon, devices, valves):
    light = add(devices, "Light", settings={1: {"force": True}})
    assert [one.settings["force"] for one in light.channels] == [False, True, False]
    await daemon.start()
    await running(daemon, light)
    share = daemon.sharing
    for number, times in ((0, 1), (1, 3)):
        channel = light.channels[number].id
        share.ask(channel, "b", "Button", True, action=True)
        await at(daemon, light, "on", number=number)
        before, since = len(sets(valves, number)), state_of(daemon, light, number).since
        for _ in range(2):
            share.ask(channel, "b", "Button", True, action=True)
            await asyncio.sleep(0.05)
        assert len(sets(valves, number)) - before == times - 1
        assert state_of(daemon, light, number).since == since
        share.ask(channel, "b", "Button", False, action=True)
        await at(daemon, light, "off", number=number)
        before = len(sets(valves, number))
        for _ in range(2):
            share.ask(channel, "b", "Button", False, action=True)
            await asyncio.sleep(0.05)
        assert len(sets(valves, number)) - before == times - 1
        # Nothing new happened to it: that isn't recorded, and it isn't sent by itself
        assert await recorded(daemon, light, number) == [0.0, 1.0, 0.0]
        share.look_again(channel)
        await asyncio.sleep(0.05)
        assert len(sets(valves, number)) - before == times - 1


async def test_force_command_of_linked_outputs(daemon, devices, valves, linked):
    tank = add(devices, "Tank")
    both = link(devices, *tank.channels[:2])
    await daemon.start()
    await at(daemon, both, "off")
    channel, share = both.channels[0].id, daemon.sharing
    for on in (True, False):
        share.ask(channel, "b", "Button", on, action=True)
        await at(daemon, both, "on" if on else "off", "Button")
        before = len(sets(valves))
        # A lamp that missed it gets it once more
        share.ask(channel, "b", "Button", on, action=True)
        await eventually(lambda before=before: len(sets(valves)) == before + 2)
        assert sets(valves)[-1][1] == ("on" if on else "off")


async def test_a_duty_cycle_recorded_inverted(daemon, devices, valves):
    light = add(devices, "Light", settings={2: {"record_inverted": True, "default": 30}})
    await daemon.start()
    await running(daemon, light)
    assert state_of(daemon, light, 2).amount == 30.0 and sets(valves, 2) == [(2, "on", 30.0, None)]
    await daemon.switch(light.channels[2].id, "off")
    assert await recorded(daemon, light, 2) == [70.0, 100.0]
    # Saved for one that isn't switched: from now it reads the other way
    devices.update_channel(light.channels[2].id, settings={"record_inverted": False})
    await daemon.reload(light.id)
    assert await recorded(daemon, light, 2) == [70.0, 100.0, 0.0]
    # Also when it's started again for something else that was saved with it
    devices.update_channel(light.channels[2].id, settings={"record_inverted": True})
    devices.update(light.id, options={"address": "2"})
    await daemon.reload(light.id)
    await running(daemon, light)
    assert await recorded(daemon, light, 2) == [70.0, 100.0, 0.0, 100.0]


def test_what_can_be_set(database):
    registry = Registry.with_builtin()
    devices = DeviceService(database, registry)
    gpio = devices.add("output", "gpio_pwm")
    with pytest.raises(ServiceError, match="can't be left as it is"):
        devices.update_channel(gpio.channels[0].id, settings={"default": "keep"})
    pin, plug = devices.add("output", "gpio_on_off"), devices.add("output", "kasa_plug")
    for one in (pin, plug):
        devices.update_channel(one.channels[0].id, settings={"default": "keep"})
    assert (pin.channels[0].settings["force"], plug.channels[0].settings["force"]) == (False, True)
    linked = devices.add("output", "linked_outputs")
    assert linked.channels[0].settings["force"] is True
    with pytest.raises(ServiceError, match="Only a duty cycle"):
        devices.update_channel(pin.channels[0].id, settings={"record_inverted": True})
    with pytest.raises(ServiceError, match="true or false"):
        devices.update_channel(pin.channels[0].id, settings={"force": "yes"})


async def test_how_often_its_looked_at_is_an_option_of_the_module(daemon, devices, registry, write_module, monkeypatch):
    monkeypatch.setattr(outputs, "LOOK_LEAST", 0.02)
    text = VALVES.replace('"id": "valves"', '"id": "plug"').replace(
        '"name": "Valves",', '"name": "Plug", "look_every": "every",'
    )
    text = text.replace(
        '"options": [', '"options": [{"id": "every", "type": "duration", "label": "Every", "min": 0, "default": 7}, '
    )
    plug = registry.add_file(write_module(text, "plug.py"), "builtin").cls
    device = devices.add("output", "plug", options={"every": 0.01})
    devices.update(device.id, enabled=True)
    await daemon.start()
    await running(daemon, device)
    # Switched by something else: found without anyone asking
    plug.hardware[0] = True
    await eventually(lambda: state_of(daemon, device).state == "on")
    assert daemon._runners[device.id]._looks_every() == 0.02
    # 0: only once it's switched
    devices.update(device.id, options={"every": 0})
    await daemon.reload(device.id)
    await running(daemon, device)
    plug.hardware[0] = not plug.hardware[0]
    before = state_of(daemon, device).state
    await asyncio.sleep(0.2)
    assert state_of(daemon, device).state == before
    # Emptied: as if it had never been filled in
    devices.update(device.id, options={"every": None})
    await daemon.reload(device.id)
    await running(daemon, device)
    assert daemon._runners[device.id]._looks_every() == 7
