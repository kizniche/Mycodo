"""Trying an Input before it's added, and what a module finds to choose from."""

import asyncio
import sys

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
