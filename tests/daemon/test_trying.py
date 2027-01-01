"""Trying an Input before it's added, and what a module finds to choose from."""

import asyncio
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from mycodo.daemon import daemon as limits
from mycodo.daemon import trying
from mycodo.daemon.api import create_app
from mycodo.module import ModuleError
from mycodo.services import DeviceService
from mycodo.web.daemon import DaemonClient, DaemonRefused

from ..hardware.test_i2c import a_system, make_system
from ..helpers import eventually

pytestmark = pytest.mark.anyio

FINDS = """
import time

from mycodo.module import Input, ModuleError

MODULE = {
    "kind": "input",
    "id": "finds",
    "name": "Finds",
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    "options": [
        {"id": "fan", "type": "text", "label": "Fan", "finds": True, "required": True},
        {"id": "other", "type": "text", "label": "Other"},
    ],
}


class Finds(Input):
    fails, takes, many = None, 0, 2

    @classmethod
    def find(cls, option):
        time.sleep(cls.takes)
        if cls.fails:
            raise cls.fails
        return [(f"fan{number}", f"The {option} {number}") for number in range(cls.many)]

    def measure(self):
        self.state["times"] = self.state.get("times", 0) + 1
        return {0: float(self.state["times"])}
"""


@pytest.fixture
def finds(registry, write_module):
    loaded = registry.add_file(write_module(FINDS, "finds.py"), "builtin")
    assert registry.problems == {}
    return loaded.cls


@pytest.fixture
async def line(daemon):
    """The web server's side of the daemon's API."""
    line = DaemonClient("nowhere")
    await line.close()
    line._client = httpx.AsyncClient(transport=httpx.ASGITransport(create_app(daemon)), base_url="http://daemon")
    yield line
    await line.close()


async def test_an_input_is_tried_and_nothing_of_it_stays(daemon, devices, registry, store, line):
    await daemon.start()
    probe = registry.get("input", "probe").cls
    answer = await line.try_input("probe", {"offset": 2})
    assert answer["works"] and answer["said"] == ""
    # Fahrenheit is stored as Celsius. The one that isn't recorded isn't there
    assert [(one["channel"], one["kind"], one["unit"]) for one in answer["values"]][:2] == [
        (0, "temperature", "celsius"),
        (1, "humidity", "percent"),
    ]
    assert probe.calls[0] == "setup" and probe.calls[-1] == "teardown" and probe.calls.count("measure") == 1
    assert devices.all() == [] and daemon._runners == {} and daemon._stuck == {}
    await asyncio.sleep(0.1)
    assert store._series == {}


async def test_what_goes_wrong_is_said(daemon, registry, line):
    await daemon.start()
    probe = registry.get("input", "probe").cls
    probe.fail_measure = OSError("I2C bus error")
    answer = await line.try_input("probe", {})
    assert not answer["works"] and "I2C bus error" in answer["said"] and answer["values"] == []
    assert probe.calls[-1] == "teardown"
    probe.fail_setup = True
    assert not (await line.try_input("probe", {}))["works"]
    with pytest.raises(DaemonRefused, match="aren't right"):
        await line.try_input("probe", {"offset": "many"})
    with pytest.raises(DaemonRefused):
        await line.try_input("unknown", {})


async def test_one_that_listens_is_given_a_moment(daemon, registry, monkeypatch):
    monkeypatch.setattr(trying, "LISTENS_FOR", 0.3)
    await daemon.start()
    listener = registry.get("input", "listener").cls
    tried, _ = await daemon.try_input("listener", {})
    assert tried.works and list(tried.values.values()) == [20.0]
    assert "teardown" in listener.calls
    listener.pause, listener.fail = 0, RuntimeError("no server")
    tried, _ = await daemon.try_input("listener", {})
    assert not tried.works and "no server" in tried.said


async def test_one_that_hears_nothing_is_set_up(daemon, registry, monkeypatch):
    monkeypatch.setattr(trying, "LISTENS_FOR", 0.2)
    await daemon.start()

    def quiet(self):
        while not self.stopping:
            self.sleep(0.01)

    monkeypatch.setattr(registry.get("input", "listener").cls, "listen", quiet)
    tried, _ = await daemon.try_input("listener", {})
    assert tried.works and "no value came in 0.2 seconds" in tried.said


async def test_one_that_takes_too_long_is_given_up(daemon, registry, monkeypatch):
    monkeypatch.setattr(trying, "TRY_TIMEOUT", 0.2)
    await daemon.start()
    registry.get("input", "async_probe").cls.delay = 5
    tried, _ = await daemon.try_input("async_probe", {})
    assert not tried.works and "wasn't done after 0.2 seconds" in tried.said


async def test_whats_missing_is_said_before_its_tried(daemon, finds):
    await daemon.start()
    tried, _ = await daemon.try_input("finds", {})
    assert (tried.works, tried.said) == (False, "Set first: Fan")
    # What it saves is there for as long as it's tried, and no longer
    for _ in range(2):
        tried, _ = await daemon.try_input("finds", {"fan": "fan0"})
        assert list(tried.values.values()) == [1.0]


async def test_a_sensor_thats_in_use_isnt_disturbed(daemon, database, registry, tmp_path):
    system = make_system(tmp_path) if sys.platform != "win32" else a_system(tmp_path)
    daemon.buses, daemon.devices = system, DeviceService(database, registry, sys=system.sys)
    device = daemon.devices.add(
        "input", "thermometer", name="Greenhouse", options={"i2c": {"bus": 3, "address": "0x48"}}
    )
    daemon.devices.update(device.id, enabled=True)
    await daemon.start()
    await eventually(lambda: daemon.status_of(device.id).last_values)
    tried, _ = await daemon.try_input("thermometer", {"i2c": {"bus": 3, "address": "0x48"}})
    assert not tried.works and tried.said == "Greenhouse uses the same sensor or port already"
    tried, _ = await daemon.try_input("thermometer", {"i2c": {"bus": 3, "address": "0x49"}})
    assert tried.works


async def test_mycodo_stops_while_one_is_tried(daemon, registry):
    await daemon.start()
    probe = registry.get("input", "async_probe").cls
    probe.delay = 5
    trial = asyncio.create_task(daemon.try_input("async_probe", {}))
    await eventually(lambda: "measure" in probe.calls)
    await asyncio.wait_for(daemon.stop(), 3)
    tried, _ = await trial
    assert not tried.works and probe.calls[-1] == "teardown"


async def test_what_a_module_finds(daemon, finds, line, monkeypatch):
    await daemon.start()
    assert await line.find("input", "finds", "fan") == [
        {"value": "fan0", "label": "The fan 0"},
        {"value": "fan1", "label": "The fan 1"},
    ]
    finds.many = 500
    assert len(await line.find("input", "finds", "fan")) == 200
    for error, said in ((ModuleError("No fans here"), "No fans here"), (OSError("broken"), "broken")):
        finds.fails = error
        with pytest.raises(DaemonRefused, match=said):
            await line.find("input", "finds", "fan")
    with pytest.raises(DaemonRefused, match="finds nothing"):
        await line.find("input", "finds", "other")
    finds.fails, finds.takes = None, 0.5
    monkeypatch.setattr(limits, "FIND_TIMEOUT", 0.05)
    with pytest.raises(DaemonRefused, match="still looking after 0.05 seconds"):
        await line.find("input", "finds", "fan")


async def test_a_module_that_says_it_finds_has_to(registry, write_module):
    text = FINDS.replace("def find(", "def found(").replace('"id": "finds"', '"id": "found"')
    registry.add_file(write_module(text, "found.py"), "builtin")
    ((problem,),) = registry.problems.values()
    assert "needs a find() method" in str(problem)


async def test_one_that_hangs_while_it_looks_keeps_no_thread_of_the_daemons(daemon, finds, monkeypatch):
    await daemon.start()
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
    monkeypatch.setattr(limits, "FIND_TIMEOUT", 0.1)
    returns, looks = threading.Event(), []

    def hangs(option):
        looks.append(option)
        returns.wait(10)
        return [("fan0", "The fan 0")]

    monkeypatch.setattr(finds, "find", hangs)
    try:
        for _ in range(3):
            with pytest.raises(ModuleError, match="still looking"):
                await daemon.find("input", "finds", "fan")
        # One thread, and none of those that the daemon writes its files with
        assert looks == ["fan"]
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "written"), 2) == "written"
    finally:
        returns.set()
    monkeypatch.setattr(limits, "FIND_TIMEOUT", 5)
    assert await daemon.find("input", "finds", "fan") == [{"value": "fan0", "label": "The fan 0"}]


@pytest.fixture
def hangs(registry):
    """An Input whose call returns when it's told to."""
    probe = registry.get("input", "probe").cls
    probe.block = threading.Event()
    yield probe
    probe.block.set()
    probe.block = None


async def test_one_that_hangs_isnt_tried_again_until_it_has_returned(daemon, hangs, monkeypatch):
    monkeypatch.setattr(trying, "TRY_TIMEOUT", 0.1)
    daemon._stop_timeout = 0.1
    await daemon.start()
    tried, _ = await daemon.try_input("probe", {})
    assert not tried.works and "wasn't done" in tried.said and hangs.calls == ["setup", "measure"]
    tried, _ = await daemon.try_input("probe", {})
    assert (tried.works, tried.said) == (False, "It still hasn't returned from the last time it was tried")
    assert hangs.calls == ["setup", "measure"] and len(daemon._stuck) == 1
    hangs.block.set()
    await eventually(lambda: not any(one.stuck for one in daemon._stuck.values()))
    tried, _ = await daemon.try_input("probe", {})
    assert tried.works and daemon._stuck == {} and hangs.calls.count("teardown") == 2


async def test_a_try_thats_cut_off_twice_is_still_let_go_of(daemon, hangs):
    daemon._stop_timeout = 0.2
    await daemon.start()
    trial = asyncio.create_task(daemon.try_input("probe", {}))
    await eventually(lambda: "measure" in hangs.calls)
    trial.cancel()
    await asyncio.sleep(0.05)
    trial.cancel()
    with pytest.raises(asyncio.CancelledError):
        await trial
    assert not daemon._one_try.locked()
    await eventually(lambda: daemon._stuck)
    assert daemon._trial is None
    hangs.block.set()
    await eventually(lambda: not any(one.stuck for one in daemon._stuck.values()))
    await daemon.stop()
    assert hangs.calls[-1] == "teardown"


async def test_a_device_that_starts_with_the_same_hardware_comes_first(daemon, database, registry, tmp_path):
    system = make_system(tmp_path) if sys.platform != "win32" else a_system(tmp_path)
    daemon.buses, daemon.devices = system, DeviceService(database, registry, sys=system.sys)
    options = {"i2c": {"bus": 3, "address": "0x48"}}
    device = daemon.devices.add("input", "thermometer", name="Greenhouse", options=options)
    await daemon.start()
    thermometer = registry.get("input", "thermometer").cls
    waits = threading.Event()
    measure, thermometer.measure = thermometer.measure, lambda self: waits.wait(5) and measure(self)
    trial = asyncio.create_task(daemon.try_input("thermometer", options))
    await eventually(lambda: thermometer.calls)
    daemon.devices.update(device.id, enabled=True)
    starts = asyncio.create_task(daemon.reload(device.id))
    await eventually(lambda: daemon._trial is not None and daemon._trial.gives_way_to)
    assert device.id not in daemon._runners
    waits.set()
    tried, _ = await trial
    assert not tried.works and "Greenhouse was started meanwhile" in tried.said
    await starts
    await eventually(lambda: daemon.status_of(device.id).last_values)
    tried, _ = await daemon.try_input("thermometer", options)
    assert tried.said == "Greenhouse uses the same sensor or port already"


async def test_one_that_waited_for_its_turn_isnt_begun_while_mycodo_stops(daemon, registry, monkeypatch):
    await daemon.start()
    probe = registry.get("input", "async_probe").cls
    probe.delay = 5
    first = asyncio.create_task(daemon.try_input("async_probe", {}))
    await eventually(lambda: "measure" in probe.calls)
    second = asyncio.create_task(daemon.try_input("probe", {}))
    # It's in line, with the usual time to wait
    await eventually(lambda: daemon._one_try._waiters)
    monkeypatch.setattr(trying, "TURN_TIMEOUT", 0.05)
    monkeypatch.setattr(limits, "TURN_TIMEOUT", 0.05)
    tried, _ = await daemon.try_input("probe", {})
    assert "Another Input is being tried" in tried.said
    monkeypatch.setattr(daemon, "_stopped", True)
    # As late in its stop as can be: nothing is read from the database any more
    monkeypatch.setattr(daemon, "_in_database", None)
    first.cancel()
    tried, _ = await second
    assert (tried.works, tried.said) == (False, "Mycodo is stopping")
    assert registry.get("input", "probe").cls.calls == []
    monkeypatch.undo()


@pytest.mark.parametrize("by", ["start", "stop"])
async def test_a_module_is_let_go_of_once_whoever_asks(daemon, database, registry, tmp_path, monkeypatch, by):
    system = make_system(tmp_path) if sys.platform != "win32" else a_system(tmp_path)
    daemon.buses, daemon.devices = system, DeviceService(database, registry, sys=system.sys)
    options = {"i2c": {"bus": 3, "address": "0x48"}}
    device = daemon.devices.add("input", "thermometer", name="Greenhouse", options=options)
    await daemon.start()
    calls, thermometer = [], registry.get("input", "thermometer").cls

    async def measure(self):
        calls.append("measure")
        await asyncio.sleep(5 if len(calls) == 1 else 0)
        return {0: 21.5}

    async def teardown(self):
        calls.append("teardown begins")
        await asyncio.sleep(0.1)
        calls.append("teardown ends")

    monkeypatch.setattr(thermometer, "measure", measure)
    monkeypatch.setattr(thermometer, "teardown", teardown, raising=False)
    trial = asyncio.create_task(daemon.try_input("thermometer", options))
    await eventually(lambda: calls)
    if by == "start":
        daemon.devices.update(device.id, enabled=True)
        await daemon.reload(device.id)
        assert "Greenhouse was started meanwhile" in (await trial)[0].said
    else:
        await daemon.stop()
        assert not (await trial)[0].works
    assert calls[:3] == ["measure", "teardown begins", "teardown ends"] and calls.count("teardown begins") == 1


async def test_a_sensor_whose_device_is_still_stopping_isnt_free(daemon, database, registry, tmp_path, monkeypatch):
    system = make_system(tmp_path) if sys.platform != "win32" else a_system(tmp_path)
    daemon.buses, daemon.devices = system, DeviceService(database, registry, sys=system.sys)
    options = {"i2c": {"bus": 3, "address": "0x48"}}
    device = daemon.devices.add("input", "thermometer", name="Greenhouse", options=options)
    daemon.devices.update(device.id, enabled=True)
    returns, reads = threading.Event(), []
    thermometer = registry.get("input", "thermometer").cls
    monkeypatch.setattr(thermometer, "measure", lambda self: reads.append(1) or returns.wait(5) and {0: 21.5})
    daemon._stop_timeout = 0.3
    await daemon.start()
    await eventually(lambda: reads)
    daemon.devices.update(device.id, enabled=False)
    stops = asyncio.create_task(daemon.reload(device.id))
    await eventually(lambda: device.id in daemon._leaving)
    said = "Greenhouse uses the same sensor or port already"
    assert (await daemon.try_input("thermometer", options))[0].said == said
    await stops
    # And when its call hangs for longer than it's waited for
    assert device.id in daemon._stuck and daemon._leaving == {}
    assert (await daemon.try_input("thermometer", options))[0].said == said and len(reads) == 1
    returns.set()
    await eventually(lambda: not daemon._stuck[device.id].stuck)
    await daemon.reload(device.id)
    assert (await daemon.try_input("thermometer", options))[0].works
