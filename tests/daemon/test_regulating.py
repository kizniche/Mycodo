# The fixtures of other files are used by name
# ruff: noqa: F811
"""The PID, the bang-bang control and Follow in the daemon, with Outputs, methods and other Functions beside them."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import pytest

from mycodo.daemon.daemon import Daemon
from mycodo.db import DeviceState
from mycodo.module import ModuleError
from mycodo.registry import InvalidOptions
from mycodo.services.devices import RECORDED_KEY

from ..helpers import eventually
from .test_builtin_actions import builtin  # noqa: F401
from .test_functions import system  # noqa: F401
from .test_methods import probe, service, temperature  # noqa: F401
from .test_outputs import add, daemon, recorded, sets, valves  # noqa: F401
from .test_run_program import clock, grow, notes, program, run  # noqa: F401

pytestmark = pytest.mark.anyio


@pytest.fixture
def air(probe, devices, registry):
    """An Input whose temperature a test sets, in °C."""
    cls = registry.find("input", "probe").cls

    def set_to(celsius):
        cls.returns = {} if celsius is None else {0: celsius * 1.8 + 32}

    set_to(20)
    devices.update(probe.id, enabled=True)
    return set_to


def on(channel):
    return {"channel": channel.id}


def made(devices, module, probe, period=0.1, name="", **options):
    options = ({} if module == "follow" else {"measurement": temperature(probe)}) | options
    device = devices.add("function", module, name=name or module, options=options)
    return devices.update(device.id, period=period, enabled=True)


async def shows(daemon, device, *texts):
    def doing():
        status = daemon.status_of(device.id)
        return f"{status.state} {status.message} {status.doing} {status.waiting}"

    with contextlib.suppress(AssertionError):
        await eventually(lambda: all(text in doing() for text in texts))
    assert all(text in doing() for text in texts), doing()


async def goes_to(daemon, channel, state):
    with contextlib.suppress(AssertionError):
        await eventually(lambda: daemon._channel_state(channel.id) == state)
    assert daemon._channel_state(channel.id) == state


async def test_a_pid_with_a_dimmer(daemon, devices, valves, builtin, probe, air):
    dimmer = add(devices, "Heater").channels[2]
    pid = made(devices, "pid", probe, setpoint=24, raise_output=on(dimmer), ki=0)
    await daemon.start()
    await goes_to(daemon, dimmer, 40.0)
    await shows(daemon, pid, "20 °C, setpoint 24 °C, raising at 40 %")
    air(22)
    await goes_to(daemon, dimmer, 20.0)
    air(25)
    await goes_to(daemon, dimmer, "off")
    await shows(daemon, pid, "25 °C, setpoint 24 °C, off")
    # What it recorded: the setpoint in the unit of the measurement, and how much it asked for
    await daemon.writer.flush()
    kinds = {one.channel: (one.kind, one.source_unit, one.enabled) for one in devices.get(pid.id).measurements}
    assert kinds[0][:2] == ("temperature", "celsius") and kinds[1] == ("duty_cycle", "percent", True)
    assert not any(kinds[channel][2] for channel in (3, 4, 5))
    found = {one.channel: one.id for one in devices.get(pid.id).measurements}
    since, until = datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(hours=1)
    assert {point.value for point in await daemon.store.range(found[0], since, until)} == {24.0}
    asked = [point.value for point in await daemon.store.range(found[1], since, until)]
    assert {0.0, 20.0, 40.0} <= {round(value, 6) for value in asked}


async def test_it_ends_by_itself_when_mycodo_doesnt_run_it_any_more(daemon, devices, valves, builtin, probe, air):
    dimmer = add(devices, "Heater").channels[2]
    pid = made(devices, "pid", probe, setpoint=24, raise_output=on(dimmer), ki=0)
    await daemon.start()
    await goes_to(daemon, dimmer, 40.0)
    devices.update(pid.id, enabled=False)
    await daemon.reload(pid.id)
    await goes_to(daemon, dimmer, "off")


async def test_a_sensor_that_stops(daemon, devices, valves, builtin, probe, air):
    tank = add(devices, "Heater", settings={0: {"default": "off"}})
    inlet, dimmer = tank.channels[0], tank.channels[2]
    pid = made(devices, "pid", probe, name="PID", setpoint=24, raise_output=on(dimmer), ki=0, max_age=1)
    control = made(
        devices,
        "bang_bang",
        probe,
        name="Control",
        setpoint=24,
        raise_output=on(inlet),
        below=1,
        above=1,
        max_age=1,
    )
    await daemon.start()
    await goes_to(daemon, dimmer, 40.0)
    await goes_to(daemon, inlet, "on")
    air(None)
    await goes_to(daemon, dimmer, "off")
    await goes_to(daemon, inlet, "off")
    for one in (pid, control):
        await shows(daemon, one, "error", "no measurement that's new enough", "default state")
    air(20)
    await goes_to(daemon, dimmer, 40.0)
    await goes_to(daemon, inlet, "on")
    await shows(daemon, pid, "running")


async def test_paused_a_user_can_switch_it_and_a_restart_leaves_it_paused(
    daemon, devices, database, builtin, store, valves, probe, air, tmp_path
):
    dimmer = add(devices, "Heater").channels[2]
    pid = made(devices, "pid", probe, setpoint=24, raise_output=on(dimmer), ki=0)
    await daemon.start()
    await goes_to(daemon, dimmer, 40.0)
    assert await daemon.command(pid.id, "pause", {}) == "Paused"
    await goes_to(daemon, dimmer, "off")
    await daemon.switch(dimmer.id, amount=70)
    await asyncio.sleep(0.3)
    assert daemon._channel_state(dimmer.id) == 70.0
    await daemon.stop()

    again = Daemon(database, builtin, store, pending_file=tmp_path / "again.jsonl", write_interval=0.02)
    await again.start()
    try:
        await shows(again, pid, "Paused")
        # The Output may still be starting: nothing is known of it until then
        await eventually(lambda: again._channel_state(dimmer.id) is not None)
        assert again._channel_state(dimmer.id) == "off"
        await again.command(pid.id, "resume", {})
        await goes_to(again, dimmer, 40.0)
    finally:
        await again.stop()


async def test_its_setpoint_by_a_command_is_saved(daemon, devices, valves, builtin, probe, air):
    dimmer = add(devices, "Heater").channels[2]
    await daemon.start()
    await eventually(lambda: daemon.status_of(probe.id).last_values)
    pid = made(devices, "pid", probe, period=60, setpoint=24, raise_output=on(dimmer), ki=0)
    await daemon.reload(pid.id)
    await goes_to(daemon, dimmer, 40.0)
    # Taken up at once, with a period of a minute
    assert await daemon.command(pid.id, "set_setpoint", {"to": 26.0}) == "The setpoint is 26 °C"
    await goes_to(daemon, dimmer, 60.0)
    assert devices.get(pid.id).options["setpoint"] == 26.0
    await daemon.command(pid.id, "change_setpoint", {"by": -1.0})
    await goes_to(daemon, dimmer, 50.0)
    said = await daemon.command(pid.id, "convert", {"p": 3, "i": 0.3, "d": 1.5, "period": 30, "use_them": True})
    assert said == "Kp 10, Ki 2, Kd 2.5. Saved, and used from now"
    assert devices.get(pid.id).options["kd"] == 2.5


async def test_its_method_by_a_command(daemon, devices, valves, builtin, probe, air, service, clock, notes):
    dimmer = add(devices, "Heater").channels[2]
    pid = made(devices, "pid", probe, period=60, setpoint=24, raise_output=on(dimmer), ki=0)
    mash = service.add("program", "Mash", {"kind": "temperature"})
    service.set_rows(mash.id, [{"name": "Rest", "length": 3600, "value": 27}])
    lights = service.add("schedule", "Lights", {"on_off": True})
    service.set_rows(lights.id, [{"time": "00:00:00", "value": True}])
    await daemon.start()
    await eventually(lambda: daemon._channel_state(dimmer.id) == 40.0)
    assert "follows it" in await daemon.command(pid.id, "choose_method", {"method": {"method": mash.id}})
    await goes_to(daemon, dimmer, 70.0)
    assert devices.get(pid.id).options["setpoint_source"] == "method"
    # Again later: it begins at its first step, not where it was
    clock.on(hours=2)
    daemon._runners[pid.id].look_again()
    await goes_to(daemon, dimmer, "off")
    await daemon.command(pid.id, "choose_method", {"method": {"method": mash.id}})
    await goes_to(daemon, dimmer, 70.0)
    # A run that's still picked from before, and that the page doesn't show, would count
    tent = run(devices, mash)
    options = devices.get(pid.id).options
    devices.update(pid.id, options=options | {"setpoint_source": "number", "setpoint_run": {"device": tent.id}})
    await daemon.reload(pid.id)
    await goes_to(daemon, dimmer, 40.0)
    with pytest.raises(ModuleError, match='Set "Setpoint from" to a method'):
        await daemon.command(pid.id, "choose_method", {"method": {"method": mash.id}})
    devices.update(pid.id, options=options)
    await daemon.reload(pid.id)
    await goes_to(daemon, dimmer, 70.0)
    # One that doesn't give a temperature isn't taken, and it goes on with the one it has
    with pytest.raises(ModuleError, match="on and off"):
        await daemon.command(pid.id, "choose_method", {"method": {"method": lights.id}})
    assert devices.get(pid.id).options["setpoint_method"] == {"method": mash.id}
    with pytest.raises(ModuleError, match="under Methods"):
        await daemon.command(pid.id, "set_setpoint", {"to": 25.0})


async def test_a_fan_that_something_else_wants_on_doesnt_keep_the_heater_off(
    daemon, devices, valves, builtin, probe, air
):
    tent = add(devices, "Tent")
    fan, heater = tent.channels[0], tent.channels[1]
    both = {"direction": "both", "setpoint": 24, "below": 1, "above": 1}
    control = made(devices, "bang_bang", probe, name="Heat", raise_output=on(heater), lower_output=on(fan), **both)
    await daemon.start()
    await goes_to(daemon, heater, "on")
    await goes_to(daemon, fan, "off")
    air(24)
    await goes_to(daemon, heater, "off")
    # A user has the fan on
    await daemon.override(fan.id, "on", by="kyle")
    air(20)
    await goes_to(daemon, heater, "on")
    await shows(daemon, control, "raising", "overridden by kyle")
    await daemon.give_back(fan.id)
    await goes_to(daemon, fan, "off")
    air(24)
    await goes_to(daemon, heater, "off")
    # Another Function does
    damp = made(
        devices,
        "bang_bang",
        probe,
        name="Damp",
        direction="lower",
        setpoint=10,
        lower_output=on(fan),
        below=1,
        above=1,
    )
    await daemon.reload(damp.id)
    await goes_to(daemon, fan, "on")
    air(20)
    await goes_to(daemon, heater, "on")
    await shows(daemon, control, "raising", "that's what Damp asks for")


async def test_the_heater_waits_for_a_fan_that_cant_be_off_yet(daemon, devices, valves, builtin, probe, air):
    tent = add(devices, "Tent", settings={0: {"min_on": 1}})
    fan, heater = tent.channels[0], tent.channels[1]
    air(28)
    both = {"direction": "both", "setpoint": 24, "below": 1, "above": 1}
    made(devices, "bang_bang", probe, raise_output=on(heater), lower_output=on(fan), **both)
    await daemon.start()
    await goes_to(daemon, fan, "on")
    air(20)
    together = []

    def is_on():
        together.append(daemon._channel_state(fan.id) == daemon._channel_state(heater.id) == "on")
        return daemon._channel_state(heater.id) == "on"

    await eventually(is_on)
    assert not any(together) and daemon._channel_state(fan.id) == "off"


async def test_an_output_isnt_switched_on_again_at_each_value(daemon, devices, valves, builtin, probe, air):
    inlet = add(devices, "Heater").channels[0]
    made(devices, "bang_bang", probe, period=60, setpoint=24, raise_output=on(inlet), below=1, above=1)
    await daemon.start()
    await goes_to(daemon, inlet, "on")
    before = len(sets(valves, 0))
    for celsius in (20.5, 21, 21.5, 22):
        air(celsius)
        await asyncio.sleep(0.15)
    assert daemon._channel_state(inlet.id) == "on" and len(sets(valves, 0)) == before


async def test_two_pids_on_one_fan(daemon, devices, valves, builtin, probe, air):
    fan = add(devices, "Fan").channels[2]
    air(26)
    heat = made(devices, "pid", probe, name="Heat", direction="lower", setpoint=24, lower_output=on(fan), ki=0)
    damp = made(devices, "pid", probe, name="Damp", direction="lower", setpoint=20, lower_output=on(fan), ki=0)
    await daemon.start()
    for one in (heat, damp):
        await shows(daemon, one, "lowering at")
    # One at a time has it, and the other has its say when that one is paused
    first = daemon._channel_state(fan.id)
    assert first in (20.0, 60.0)
    has, waits = (heat, damp) if first == 20.0 else (damp, heat)
    await daemon.command(has.id, "pause", {})
    await goes_to(daemon, fan, 80.0 - first)
    await daemon.command(waits.id, "pause", {})
    await goes_to(daemon, fan, "off")


async def test_it_goes_by_a_run(daemon, devices, valves, builtin, probe, air, notes, clock, grow):
    dimmer = add(devices, "Heater").channels[2]
    tent = run(devices, grow)
    pid = made(
        devices,
        "pid",
        probe,
        setpoint_source="method",
        setpoint_method={"method": grow.id},
        setpoint_run={"device": tent.id},
        raise_output=on(dimmer),
        ki=0,
    )
    air(17)
    clock.on(hours=1)
    await daemon.start()
    # 24 °C in the first step, and 18 in the last
    await goes_to(daemon, dimmer, 70.0)
    await daemon.command(tent.id, "freeze", {})
    clock.on(days=30)
    await asyncio.sleep(0.3)
    await shows(daemon, pid, "setpoint 24 °C")
    await daemon.command(tent.id, "resume", {})
    await daemon.command(tent.id, "at_day", {"day": 6})
    await goes_to(daemon, dimmer, 10.0)


async def test_a_bang_bang_control_acts_on_each_value(daemon, devices, valves, builtin, probe, air):
    inlet = add(devices, "Heater").channels[0]
    control = made(devices, "bang_bang", probe, period=60, setpoint=24, raise_output=on(inlet), below=1, above=0.5)
    await daemon.start()
    await goes_to(daemon, inlet, "on")
    air(24.2)
    await shows(daemon, control, "24.2 °C, setpoint 24 °C, raising")
    air(25)
    await goes_to(daemon, inlet, "off")
    air(24)
    await shows(daemon, control, "24 °C, setpoint 24 °C, off")
    air(22)
    await goes_to(daemon, inlet, "on")


async def test_follow(daemon, devices, valves, builtin, probe, air, service, clock):
    tank = add(devices, "Lamp")
    lamp, dimmer = tank.channels[0], tank.channels[2]
    lights = service.add("schedule", "Lights", {"on_off": True})
    service.set_rows(lights.id, [{"time": "00:00:00", "value": True}])
    by_method = made(devices, "follow", probe, name="Lights", method={"method": lights.id}, output=on(lamp))
    by_air = made(
        devices,
        "follow",
        probe,
        name="Fan",
        source="measurement",
        measurement=temperature(probe),
        from_value=20,
        from_percent=20,
        to_value=30,
        to_percent=100,
        output=on(dimmer),
    )
    await daemon.start()
    await goes_to(daemon, lamp, "on")
    await goes_to(daemon, dimmer, 20.0)
    await shows(daemon, by_method, "On")
    air(25)
    await goes_to(daemon, dimmer, 60.0)
    await shows(daemon, by_air, "60 %, 25 °C")
    assert 60.0 in await recorded(daemon, devices.get(tank.id), 2)
    # A method that gives something else can't be chosen
    heat = service.add("schedule", "Heat", {"kind": "temperature"})
    with pytest.raises(InvalidOptions, match="of the kind Temperature, and percent is needed"):
        devices.update(by_method.id, options={"method": {"method": heat.id}, "output": on(dimmer)})


def test_what_a_setpoint_is_recorded_as_cant_change_kind(devices, valves, builtin, probe):
    dimmer = add(devices, "Heater").channels[2]
    pid = devices.add("function", "pid", options={"measurement": temperature(probe)})
    assert (pid.measurements[0].kind, pid.measurements[0].source_unit) == ("temperature", "celsius")
    # Nothing recorded yet: it goes along with another measurement
    humidity = {"measurement": probe.measurements[1].id}
    pid = devices.update(pid.id, options={"measurement": humidity, "raise_output": on(dimmer)})
    assert (pid.measurements[0].kind, pid.measurements[0].source_unit) == ("humidity", "percent")


LIGHT = """
from mycodo.module import Input

MODULE = {
    "kind": "input", "id": "light", "name": "Light", "period": 60,
    "measurements": [
        {"channel": 0, "kind": "light", "unit": "lux"},
        {"channel": 1, "kind": "light", "unit": "infrared"},
    ],
}


class Light(Input):
    def measure(self):
        return {}
"""


def test_a_setpoint_in_a_unit_that_doesnt_convert_is_another_one(devices, builtin, write_module, database):
    builtin.add_file(write_module(LIGHT, "light.py"), "builtin")
    lux, infrared = (one.id for one in devices.add("input", "light").measurements)
    pid = devices.add("function", "pid", options={"measurement": {"measurement": lux}})
    assert pid.measurements[0].source_unit == "lux"
    pid = devices.update(pid.id, options={"measurement": {"measurement": infrared}})
    assert (pid.measurements[0].kind, pid.measurements[0].source_unit) == ("light", "infrared")
    with database.write() as session:
        session.add(DeviceState(device_id=pid.id, key=RECORDED_KEY, value=True))
    with pytest.raises(InvalidOptions, match="recorded values in infrared"):
        devices.update(pid.id, options={"measurement": {"measurement": lux}})


def test_a_setpoint_is_shown_in_the_unit_its_measurement_is(devices, valves, builtin, probe):
    pids = [devices.add("function", "pid", options={"measurement": temperature(probe)}) for _ in range(2)]
    # One was given a unit of its own
    devices.update_measurement(pids[1].measurements[0].id, display_unit="kelvin")
    for unit, shown in (("fahrenheit", ["fahrenheit", "kelvin"]), (None, [None, "kelvin"])):
        devices.update_measurement(probe.measurements[0].id, display_unit=unit)
        assert [devices.get(pid.id).measurements[0].display_unit for pid in pids] == shown


async def test_a_setpoints_unit_is_known_as_its_measurements_is_changed(daemon, devices, valves, builtin, probe, air):
    pid = devices.add("function", "pid", options={"measurement": temperature(probe)})
    await daemon.start()
    await daemon.reload(pid.id)
    recorded_as = pid.measurements[0].id
    devices.update_measurement(probe.measurements[0].id, display_unit="fahrenheit")
    await daemon.units_changed(probe.id)
    assert daemon._shown_in[recorded_as] == "fahrenheit"


async def test_a_paused_one_that_gets_a_schedule_while_the_clock_is_wrong_stays_paused(
    daemon, devices, valves, builtin, probe, air, service, system
):
    """It waits for the clock from then on, which the daemon says and not its module: it still has no say."""
    heater = add(devices, "Heater")
    dimmer = heater.channels[2]
    pid = made(devices, "pid", probe, setpoint=24, raise_output=on(dimmer), ki=0)
    day = service.add("schedule", "Day", {"kind": "temperature"})
    service.set_rows(day.id, [{"time": "06:00:00", "value": 24}, {"time": "22:00:00", "value": 18}])
    daemon.clock = system.clock()
    await daemon.start()
    await goes_to(daemon, dimmer, 40.0)
    await daemon.command(pid.id, "pause", {})
    await goes_to(daemon, dimmer, "off")
    await daemon.switch(dimmer.id, amount=70, by="the user kyle")
    await daemon.command(pid.id, "choose_method", {"method": {"method": day.id}})
    await eventually(lambda: daemon.status_of(pid.id).waits_for_clock)
    await asyncio.sleep(0.2)
    # A user can still switch it
    await daemon.switch(dimmer.id, amount=30, by="the user kyle")
    await goes_to(daemon, dimmer, 30.0)
