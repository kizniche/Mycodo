# The fixtures of other files are used by name
# ruff: noqa: F811
"""The Function "Rule" in the daemon, and what it's built on: a channel that's kept off before its Function has run,
one that's on only as long as something is so, and a Function that looks at how another device is doing."""

import asyncio

import pytest

from mycodo.daemon.daemon import Daemon
from mycodo.db import Device
from mycodo.registry import InvalidOptions

from ..helpers import eventually
from .test_actions import told  # noqa: F401
from .test_builtin_actions import add, builtin, on  # noqa: F401
from .test_outputs import running, state_of, valves  # noqa: F401
from .test_sharing import at, wanted

pytestmark = pytest.mark.anyio


def made(devices, kind, module, name, parent=None, which="", **options):
    """An activated device of a module that comes with Mycodo; an Action in one of its Function's lists."""
    device = devices.add(
        kind, module, name=name, parent_id=parent.id if parent else None, options=options, action_list=which
    )
    return devices.update(device.id, enabled=True)


def is_on(channel, **more):
    return {"about": "output", "output": on(channel), "switched": "on"} | more


def is_error(device, **more):
    return {"about": "device", "device": {"device": device.id}} | more


def keep_off(channel):
    return {"output": on(channel), "how": "keep_off"}


def have_on(channel):
    return {"output": on(channel), "how": "on"}


async def test_it_keeps_one_off_while_another_is_on(daemon, devices, valves, builtin):
    tank = add(devices)
    inlet, drain = tank.channels[0], tank.channels[1]
    rule = made(devices, "function", "rule", "Not both", conditions=[is_on(drain)], outputs=[keep_off(inlet)])
    await daemon.start()
    await running(daemon, rule)
    await eventually(lambda: daemon.status_of(rule.id).doing.startswith("Not met: "))
    await daemon.switch(inlet.id, "on", by="the user kyle")
    await at(daemon, tank, "on")
    await daemon.switch(drain.id, "on", by="the user kyle")
    await at(daemon, tank, "off", "Not both, which keeps it off")
    (why,) = wanted(daemon, tank)["kept_off_by"]
    assert why["function"] == rule.id and why["why"].endswith(" is on")
    await eventually(lambda: " is kept off" in daemon.status_of(rule.id).doing)
    await daemon.switch(drain.id, "off", by="the user kyle")
    await eventually(lambda: wanted(daemon, tank)["kept_off_by"] == [])
    # Why is said once
    (line,) = [line["message"] for line in daemon.device_log.lines(rule.id) if "(Met since " in line["message"]]
    assert line.startswith("Not both: Tank: Inlet kept off (Met since ") and line.count("Drain is on") == 1


async def test_one_is_on_with_another_and_its_actions_run(daemon, devices, valves, builtin, told):
    tank = add(devices)
    light, fan = tank.channels[0], tank.channels[1]
    rule = made(devices, "function", "rule", "With the light", conditions=[is_on(light)], outputs=[have_on(fan)])
    made(devices, "action", "log", "Begins", rule, text="{message}", which="begins")
    made(devices, "action", "log", "Ends", rule, text="{message}", which="ends")
    await daemon.start()
    await running(daemon, rule)
    await daemon.switch(light.id, "on", by="the user kyle")
    await at(daemon, tank, "on", "With the light", number=1)
    await daemon.switch(light.id, "off", by="the user kyle")
    await at(daemon, tank, "off", number=1)
    await eventually(lambda: "With the light: Ends: Over: Tank: Inlet is off" in told())
    assert "With the light: Begins: Tank: Inlet is on" in told()


async def test_nothing_is_on_for_a_moment_before_it_has_looked(daemon, devices, valves, builtin):
    """The pump's Startup state is on, and the sensor the rule goes by gives nothing."""
    tank = add(devices, settings={0: {"default": "on"}})
    probe = devices.add("input", "probe", name="Probe")
    level = {"about": "measurement", "measurement": {"measurement": probe.measurements[0].id}, "measured": "below"}
    rule = made(
        devices, "function", "rule", "Dry", conditions=[level | {"limit": 5}], outputs=[keep_off(tank.channels[0])]
    )
    await daemon.start()
    await running(daemon, rule)
    await eventually(lambda: daemon.status_of(rule.id).doing.startswith("Probe: "))
    await at(daemon, tank, "off", "Dry, which keeps it off")
    assert not [call for call in valves.calls if call[0] == 0 and call[1] == "on"]
    assert wanted(daemon, tank)["kept_off_by"][0]["why"].endswith("has no value that still counts")


async def test_one_that_cant_run_keeps_it_off_and_says_why(daemon, devices, valves, builtin, registry, monkeypatch):
    tank = add(devices, settings={0: {"default": "on"}})
    cls = registry.find("function", "rule").cls

    def fails(self):
        raise ValueError("no")

    monkeypatch.setattr(cls, "setup", fails)
    rule = made(
        devices, "function", "rule", "Dry", conditions=[is_on(tank.channels[1])], outputs=[keep_off(tank.channels[0])]
    )
    await daemon.start()
    await eventually(lambda: daemon.status_of(rule.id).state == "error")
    await at(daemon, tank, "off", "Dry, which keeps it off")
    assert wanted(daemon, tank)["kept_off_by"][0]["why"] == "It doesn't work: no"
    # And once it isn't active any more it has no say
    devices.update(rule.id, enabled=False)
    await daemon.reload(rule.id)
    await at(daemon, tank, "on")


async def test_one_that_cant_even_be_made_says_why_it_keeps_it_off(daemon, database, devices, valves, builtin):
    """Its settings don't fit its module any more."""
    tank = add(devices, settings={0: {"default": "on"}})
    inlet, drain = tank.channels[0], tank.channels[1]
    rule = made(devices, "function", "rule", "Dry", conditions=[is_on(drain)], outputs=[keep_off(inlet)])
    with database.write() as session:
        session.get(Device, rule.id).options = {"conditions": "x", "outputs": [keep_off(inlet)]}
    await daemon.start()
    await eventually(lambda: daemon.status_of(rule.id).state == "error")
    await at(daemon, tank, "off", "Dry, which keeps it off")
    assert wanted(daemon, tank)["kept_off_by"][0]["why"].startswith("It isn't running: ")


async def test_its_actions_of_the_end_come_after_those_it_runs_again(daemon, devices, valves, builtin, told):
    tank = add(devices)
    light = tank.channels[0]
    rule = made(devices, "function", "rule", "Alarm", conditions=[is_on(light)], again_every=1)
    made(devices, "action", "wait", "Siren", rule, which="begins", seconds=0.6)
    made(devices, "action", "log", "Rang", rule, which="begins", text="done")
    made(devices, "action", "log", "Quiet", rule, which="ends", text="over")
    await daemon.start()
    await running(daemon, rule)
    await daemon.switch(light.id, "on", by="the user kyle")
    await eventually(lambda: told().count("Alarm: Rang: done") == 1)
    began = told().count("Waited")
    # In the middle of the second run, which is beside the line
    await asyncio.sleep(0.7)
    assert told().count("Waited") == began
    await daemon.switch(light.id, "off", by="the user kyle")
    await eventually(lambda: "Alarm: Quiet: over" in told())
    lines = [line for line in told().splitlines() if line.startswith(("Alarm: Rang", "Alarm: Quiet"))]
    assert lines == ["Alarm: Rang: done", "Alarm: Rang: done", "Alarm: Quiet: over"]


async def test_a_paused_one_keeps_nothing_off_over_a_restart(
    daemon, devices, valves, database, builtin, store, tmp_path
):
    tank = add(devices, settings={0: {"default": "on"}})
    other = tank.channels[1]
    never = {"about": "output", "output": on(other), "switched": "off"}
    rule = made(devices, "function", "rule", "Dry", conditions=[never], outputs=[keep_off(tank.channels[0])])
    await daemon.start()
    await at(daemon, tank, "off", "Dry, which keeps it off")
    assert await daemon.command(rule.id, "pause", {}) == "Paused"
    await at(daemon, tank, "on")
    await daemon.stop()
    valves.calls.clear()
    later = Daemon(database, builtin, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    await later.start()
    try:
        await running(later, rule)
        await at(later, tank, "on")
        await asyncio.sleep(0.2)
        assert wanted(later, tank)["kept_off_by"] == []
        # Not for a moment either
        assert [call[1] for call in valves.calls if call[0] == 0 and call[1] in ("on", "off")] == ["on"]
        assert await later.command(rule.id, "resume", {}) == "It goes on"
        await at(later, tank, "off", "Dry, which keeps it off")
    finally:
        await later.stop()


async def test_it_tells_of_a_device_in_error_once(daemon, devices, valves, builtin, told, registry, monkeypatch):
    probe = devices.update(devices.add("input", "probe", name="Probe").id, enabled=True)
    rule = made(devices, "function", "rule", "Watch", conditions=[is_error(probe)])
    made(devices, "action", "log", "Say", rule, text="{message}", which="begins")
    made(devices, "action", "log", "Over", rule, text="{message}", which="ends")
    await daemon.start()
    await running(daemon, rule)
    await running(daemon, probe)
    await eventually(lambda: daemon.status_of(rule.id).doing == "Not met: Probe isn't in error")
    cls = registry.find("input", "probe").cls
    good = cls.setup

    def fails(self):
        raise ValueError("no")

    monkeypatch.setattr(cls, "setup", fails)
    await daemon.reload(probe.id)
    await eventually(lambda: "Watch: Say: Probe is in error" in told())
    assert daemon.how_it_is(probe.id) == "error"
    # Another try isn't another error
    await daemon.reload(probe.id)
    await asyncio.sleep(0.2)
    assert told().count("Watch: Say: Probe is in error") == 1
    monkeypatch.setattr(cls, "setup", good)
    await daemon.reload(probe.id)
    await eventually(lambda: "Watch: Over: Over: Probe isn't in error" in told())


async def test_it_sees_that_a_device_isnt_active_and_not_a_change_of_its_settings(
    daemon, devices, valves, builtin, told
):
    probe = devices.update(devices.add("input", "probe", name="Probe").id, enabled=True)
    rule = made(devices, "function", "rule", "Watch", conditions=[is_error(probe, doing="not_active")])
    made(devices, "action", "log", "Say", rule, text="{message}", which="begins")
    await daemon.start()
    await running(daemon, rule)
    await running(daemon, probe)
    for _ in range(3):
        await daemon.reload(probe.id)
    await running(daemon, probe)
    await asyncio.sleep(0.2)
    assert "Watch: Say" not in told()
    devices.update(probe.id, enabled=False)
    await daemon.reload(probe.id)
    await eventually(lambda: "Watch: Say: Probe isn't active" in told())
    assert daemon.how_it_is(probe.id) == "inactive"


async def test_another_name_is_said_at_once(daemon, devices, valves, builtin):
    tank = add(devices)
    rule = made(devices, "function", "rule", "Watch", conditions=[is_error(tank)])
    await daemon.start()
    await running(daemon, rule)
    await eventually(lambda: daemon.status_of(rule.id).doing == f"Not met: {tank.name} isn't in error")
    devices.update(tank.id, name="Cistern")
    await daemon.reload(tank.id)
    assert await daemon.command(rule.id, "pause", {}) == "Paused"
    assert await daemon.command(rule.id, "resume", {}) == "It goes on"
    await eventually(lambda: daemon.status_of(rule.id).doing == "Not met: Cistern isn't in error")


async def test_its_own_actions_dont_switch_what_it_holds(daemon, devices, valves, builtin):
    tank = add(devices)
    inlet, drain = tank.channels[0], tank.channels[1]
    rule = made(devices, "function", "rule", "Dry", conditions=[is_on(drain)], outputs=[have_on(inlet)])
    with pytest.raises(InvalidOptions):
        made(devices, "action", "output", "Open", rule, channel=on(inlet), do="on", lasts="until", which="begins")


async def test_a_duty_cycle(daemon, devices, valves, builtin):
    tank = add(devices)
    light, dimmer = tank.channels[0], tank.channels[2]
    with_it = {"output": on(dimmer), "how": "duty", "percent": 40}
    first = made(devices, "function", "rule", "With the light", conditions=[is_on(light)], outputs=[with_it])
    bright = is_on(dimmer) | {"switched": "above", "duty": 30}
    second = made(devices, "function", "rule", "Bright", conditions=[bright])
    await daemon.start()
    await running(daemon, first)
    await daemon.switch(light.id, "on", by="the user kyle")
    await at(daemon, tank, "on", "With the light", number=2)
    assert state_of(daemon, tank, 2).amount == 40.0
    await eventually(lambda: "Tank: Dimmer is at 40 %, above 30 %" in daemon.status_of(second.id).doing)
    await daemon.switch(light.id, "off", by="the user kyle")
    await eventually(lambda: daemon.status_of(second.id).doing == "Not met: Tank: Dimmer is at 0 %")


async def test_a_duty_cycle_for_one_that_only_goes_on_and_off_says_so(daemon, devices, valves, builtin):
    tank = add(devices)
    wrong = {"output": on(tank.channels[1]), "how": "duty", "percent": 40}
    rule = made(devices, "function", "rule", "With the light", conditions=[is_on(tank.channels[0])], outputs=[wrong])
    await daemon.start()
    # Before it's met, too
    await eventually(lambda: daemon.status_of(rule.id).state == "error")
    said = 'Tank: Drain can only be on or off. Select "On" for it instead of a duty cycle'
    assert said in daemon.status_of(rule.id).message


async def test_when_a_run_fails_its_kept_off_until_one_works(daemon, devices, valves, builtin, registry, monkeypatch):
    """Also what it hadn't kept off, as its conditions weren't met before."""
    tank = add(devices)
    pump, drain = tank.channels[0], tank.channels[1]
    rule = made(devices, "function", "rule", "Dry", conditions=[is_on(drain)], outputs=[keep_off(pump)])
    await daemon.start()
    await eventually(lambda: daemon.status_of(rule.id).doing.startswith("Not met: "))
    await daemon.switch(pump.id, "on", by="the user kyle")
    await at(daemon, tank, "on")
    module = registry.find("function", "rule").cls

    def fails(self, *given):
        raise ValueError("something in the look")

    with monkeypatch.context() as broken:
        broken.setattr(module, "_look", fails)
        await daemon.switch(drain.id, "on", by="the user kyle")
        await at(daemon, tank, "off", "Dry, which keeps it off")
        (why,) = wanted(daemon, tank)["kept_off_by"]
        assert "It doesn't work: " in why["why"] and "something in the look" in why["why"]
        # The second in a row ends what it asked for, and not this
        await daemon.switch(drain.id, "off", by="the user kyle")
        await eventually(lambda: daemon.status_of(rule.id).errors > 1)
        assert state_of(daemon, tank).state == "off"
    await daemon.switch(drain.id, "on", by="the user kyle")
    await eventually(lambda: "Drain is on" in wanted(daemon, tank)["kept_off_by"][0]["why"])
    await daemon.switch(drain.id, "off", by="the user kyle")
    await eventually(lambda: wanted(daemon, tank)["kept_off_by"] == [])


async def test_one_freed_before_it_failed_is_freed_again(daemon, devices, valves, builtin, registry, monkeypatch):
    tank = add(devices)
    pump, drain = tank.channels[0], tank.channels[1]
    rule = made(devices, "function", "rule", "Dry", conditions=[is_on(drain)], outputs=[keep_off(pump)])
    await daemon.start()
    await eventually(lambda: daemon.status_of(rule.id).doing.startswith("Not met: "))
    module = registry.find("function", "rule").cls
    with monkeypatch.context() as broken:
        broken.setattr(module, "_look", lambda self, *given: 1 / 0)
        await daemon.switch(drain.id, "on", by="the user kyle")
        await eventually(lambda: len(wanted(daemon, tank)["kept_off_by"]) == 1)
        await daemon.switch(drain.id, "off", by="the user kyle")
    await eventually(lambda: wanted(daemon, tank)["kept_off_by"] == [])


@pytest.mark.parametrize("how", ["stopped", "deactivated"])
async def test_its_kept_off_as_its_output_stops(daemon, devices, valves, builtin, how):
    tank = add(devices, settings={0: {"shutdown": "on"}, 1: {"shutdown": "on"}})
    dry = is_on(tank.channels[1], switched="off")
    rule = made(devices, "function", "rule", "Dry", conditions=[dry], outputs=[keep_off(tank.channels[0])])
    await daemon.start()
    await eventually(lambda: " is kept off" in daemon.status_of(rule.id).doing)
    valves.calls.clear()
    if how == "stopped":
        await daemon.stop()
    else:
        devices.update(tank.id, enabled=False)
        await daemon.reload(tank.id)
    switched = [call for call in valves.calls if call[1:2] == ("on",)]
    assert [call[0] for call in switched] == [1]


async def test_its_off_after_a_crash(daemon, devices, valves, builtin, database, store, tmp_path):
    """Nobody knows then whether it would be kept off. Not by one that's paused, or not active."""
    tank = add(devices, settings={number: {"shutdown": "on"} for number in range(2)})
    look = is_error(tank)
    made(devices, "function", "rule", "Dry", conditions=[look], outputs=[keep_off(tank.channels[0])])
    idle = made(devices, "function", "rule", "Idle", conditions=[look], outputs=[keep_off(tank.channels[1])])
    devices.update(idle.id, enabled=False)
    running_file = tmp_path / "running"
    running_file.touch()
    after = Daemon(database, builtin, store, pending_file=tmp_path / "pending.jsonl", running_file=running_file)
    assert await after.stop_outputs()
    assert [call[0] for call in valves.calls if call[1:2] == ("on",)] == [1]


async def test_the_sensor_is_deleted_and_the_rule_is_taken_up_at_once(daemon, devices, valves, builtin):
    tank, other = add(devices), add(devices, name="Other")
    rule = made(
        devices,
        "function",
        "rule",
        "Dry",
        conditions=[is_on(other.channels[0], switched="off")],
        outputs=[keep_off(tank.channels[0]), keep_off(other.channels[1])],
    )
    assert devices.not_kept_off_without(other.id) == [("Dry", ["Tank: Inlet"])]
    await daemon.start()
    await eventually(lambda: " is kept off" in daemon.status_of(rule.id).doing)
    devices.delete(other.id, clear_uses=True)
    await daemon.reload(other.id)
    # Well before the daemon looks at the database by itself
    await eventually(lambda: daemon.status_of(rule.id) is None)
    await eventually(lambda: wanted(daemon, tank)["kept_off_by"] == [])
    assert devices.not_kept_off_without(tank.id) == []


async def test_one_thats_resumed_and_then_fails_keeps_it_off(
    daemon, devices, valves, builtin, registry, monkeypatch, database, store, tmp_path
):
    tank = add(devices, settings={0: {"default": "on"}})
    pump, drain = tank.channels[0], tank.channels[1]
    rule = made(devices, "function", "rule", "Dry", conditions=[is_on(drain)], outputs=[keep_off(pump)])
    await daemon.start()
    await eventually(lambda: daemon.status_of(rule.id).doing.startswith("Not met: "))
    await daemon.command(rule.id, "pause", {})
    await eventually(lambda: daemon.status_of(rule.id).doing == "Paused")
    monkeypatch.setattr(registry.find("function", "rule").cls, "_look", lambda self, *given: 1 / 0)
    assert await daemon.command(rule.id, "resume", {}) == "It goes on"
    await at(daemon, tank, "off", "Dry, which keeps it off")
    await daemon.stop()
    valves.calls.clear()
    # Nor does it come on after a restart, where its first run fails too
    later = Daemon(database, builtin, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    await later.start()
    try:
        await eventually(lambda: later.status_of(rule.id).state == "error")
        await at(later, tank, "off")
        assert [call for call in valves.calls if call[:2] == (0, "on")] == []
    finally:
        await later.stop()
