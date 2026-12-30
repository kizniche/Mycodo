# The fixtures of test_outputs.py are used by name
# ruff: noqa: F811
"""An output that's switched on before each measurement of an Input."""

import asyncio

import pytest

from mycodo.module import ModuleError
from mycodo.registry import Registry
from mycodo.registry.pre_output import OPTIONS

from ..helpers import eventually
from .test_outputs import add, daemon, running, sets, state_of, valves  # noqa: F401

pytestmark = pytest.mark.anyio

# Its value is what the valve is at while it measures
PROBE = """
from mycodo.module import Input, ModuleError

MODULE = {
    "kind": "input",
    "id": "wet_probe",
    "name": "Probe",
    "period": 60,
    "measurements": [{"channel": 0, "kind": "frequency", "unit": "hertz"}],
    "options": [{"id": "valve", "type": "channel", "label": "Valve", "types": ["on_off"]}],
}


class Probe(Input):
    fails = False
    now, most = 0, 0

    async def measure(self):
        import asyncio

        Probe.now += 1
        Probe.most = max(Probe.most, Probe.now)
        await asyncio.sleep(0.05)
        Probe.now -= 1
        if Probe.fails:
            raise ModuleError("No answer")
        return {0: 1.0 if self.outputs.state(self.options.valve) == "on" else 0.0}
"""


@pytest.fixture
def probe(registry, write_module):
    loaded = registry.add_file(write_module(PROBE, "probe.py"), "builtin")
    assert registry.problems == {}
    return loaded.cls


def sensor(devices, valve, seconds=0.05, during=False, name="Probe"):
    options = {"valve": {"channel": valve.id}, "pre_output": {"channel": valve.id}}
    options |= {"pre_output_duration": max(seconds, 0.1), "pre_output_during_measure": during}
    device = devices.add("input", "wet_probe", name=name, options=options)
    # Its own reads aren't due in the test
    return devices.update(device.id, start_offset=50, enabled=True)


async def begin(daemon, *outputs):
    await daemon.start()
    for one in outputs:
        await running(daemon, one)


def switches(valves):
    return [state for number, state, *_ in sets(valves, 0)]


@pytest.mark.parametrize(("during", "value"), [(False, 0.0), (True, 1.0)])
async def test_its_on_before_a_measurement_or_until_its_done(daemon, devices, valves, probe, during, value):
    tank = add(devices)
    device = sensor(devices, tank.channels[0], during=during)
    await begin(daemon, tank)
    valves.calls.clear()
    began = asyncio.get_running_loop().time()
    assert await daemon.measure(device.id) == {0: value}
    assert asyncio.get_running_loop().time() - began >= 0.1
    await eventually(lambda: switches(valves) == ["on", "off"])
    assert state_of(daemon, tank).by != "unknown"


async def test_it_stays_on_for_who_wants_it_on(daemon, devices, valves, probe):
    tank = add(devices)
    device = sensor(devices, tank.channels[0])
    await begin(daemon, tank)
    await daemon.switch(tank.channels[0].id, "on", by="the user kyle")
    valves.calls.clear()
    assert await daemon.measure(device.id) == {0: 1.0}
    await asyncio.sleep(0.1)
    assert switches(valves) == [] and state_of(daemon, tank).state == "on"


async def test_an_action_of_the_input_keeps_what_it_asked_for(daemon, devices, valves, probe):
    tank = add(devices)
    pump = tank.channels[0].id
    device = sensor(devices, tank.channels[0])
    await begin(daemon, tank)
    valves.calls.clear()
    # As the Action "Output" asks, until something switches it
    asked = daemon.sharing.ask(pump, device.id, device.name, True, action=True)
    await eventually(lambda: switches(valves) == ["on"])
    await daemon.measure(device.id)
    await asyncio.sleep(0.1)
    assert switches(valves) == ["on"] and state_of(daemon, tank).state == "on"
    assert daemon.sharing.taken_over(pump, device.id, device.name, asked) == ""


async def test_its_not_measured_once_someone_switched_it_off(daemon, devices, valves, probe):
    tank = add(devices, settings={0: {"default": "keep"}})
    device = sensor(devices, tank.channels[0], seconds=0.5, during=True)
    await begin(daemon, tank)
    asked = asyncio.create_task(daemon.measure(device.id))
    await eventually(lambda: state_of(daemon, tank).state == "on")
    await daemon.switch(tank.channels[0].id, "off", by="the user kyle")
    with pytest.raises(ModuleError, match="switched off before it was done"):
        await asked
    # The next time it's switched on again, and off afterwards, also one that's left as it is
    assert await daemon.measure(device.id) == {0: 1.0}
    await eventually(lambda: state_of(daemon, tank).state == "off")


@pytest.mark.parametrize("lost", [False, True])
async def test_its_not_measured_when_it_isnt_known_whether_its_on(daemon, devices, valves, probe, monkeypatch, lost):
    monkeypatch.setattr(valves, "reads", False)
    tank = add(devices)
    device = sensor(devices, tank.channels[0], seconds=3 if not lost else 0.5, during=True)
    await begin(daemon, tank)
    asked = asyncio.create_task(daemon.measure(device.id))
    await eventually(lambda: state_of(daemon, tank).state == "on")
    if lost:
        state_of(daemon, tank).lost = True
    else:
        devices.update(tank.id, enabled=False)
        await daemon.reload(tank.id)
    with pytest.raises(ModuleError, match="Not measured: its Pre Output isn't"):
        await asked
    assert probe.most == 0


async def test_two_inputs_take_turns(daemon, devices, valves, probe):
    tank = add(devices)
    some = [sensor(devices, tank.channels[0], during=True, name=name) for name in ("One", "Two", "Three")]
    await begin(daemon, tank)
    valves.calls.clear()
    assert await asyncio.gather(*(daemon.measure(one.id) for one in some)) == [{0: 1.0}] * 3
    await eventually(lambda: switches(valves)[-1:] == ["off"])
    assert probe.most == 1


async def test_nothing_is_measured_while_it_cant_be_on(daemon, devices, valves, probe):
    tank = add(devices)
    device = sensor(devices, tank.channels[0])
    await begin(daemon, tank)
    await daemon.sharing.take_over(tank.channels[0].id, False, None, "kyle")
    with pytest.raises(ModuleError, match="Not measured: its Pre Output isn't on. .*kyle"):
        await daemon.measure(device.id)
    assert daemon.status_of(device.id).last_measured_at is None
    await daemon.sharing.give_back(tank.channels[0].id)
    assert await daemon.measure(device.id) == {0: 0.0}
    # Deactivated
    devices.update(tank.id, enabled=False)
    await daemon.reload(tank.id)
    with pytest.raises(ModuleError, match="Not measured: its Pre Output isn't"):
        await daemon.measure(device.id)


async def test_it_goes_off_after_a_failed_read_and_when_the_input_is_stopped(daemon, devices, valves, probe):
    tank = add(devices)
    device = sensor(devices, tank.channels[0], during=True)
    await begin(daemon, tank)
    probe.fails = True
    with pytest.raises(ModuleError, match="No answer"):
        await daemon.measure(device.id)
    await eventually(lambda: state_of(daemon, tank).state == "off")
    probe.fails = False
    devices.update(device.id, options=device.options | {"pre_output_duration": 30})
    await daemon.reload(device.id)
    asked = asyncio.create_task(daemon.measure(device.id))
    await eventually(lambda: state_of(daemon, tank).state == "on")
    devices.update(device.id, enabled=False)
    await daemon.reload(device.id)
    await eventually(lambda: state_of(daemon, tank).state == "off")
    with pytest.raises(ModuleError):
        await asked


def test_which_modules_have_it():
    registry, names = Registry.with_builtin(), {option["id"] for option in OPTIONS}
    has = {one.id for one in registry.all() if names <= {option["id"] for option in one.options}}
    assert has == {one.id for one in registry.all("input") if not one.declaration.get("listens")}
    # The module's own declaration is as it was written
    one = registry.get("input", "system_memory")
    assert "options" not in one.declaration
    # They're off until an output is chosen
    values = one.validate({})
    assert values.pre_output is None
