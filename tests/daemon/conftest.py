import threading
import time

import pytest

from mycodo.daemon import Daemon
from mycodo.measurements import MemoryStore
from mycodo.registry import Registry
from mycodo.services import DeviceService

# An Input the tests steer through its class: what it returns, when it fails, when it blocks
PROBE = '''
import threading
import time

from mycodo.module import Input, SetupError

MODULE = {
    "kind": "input",
    "id": "probe",
    "name": "Probe",
    "period": 0.05,
    "measurements": [
        {"channel": 0, "kind": "temperature", "unit": "fahrenheit"},
        {"channel": 1, "kind": "humidity", "unit": "percent"},
        {"channel": 2, "kind": "dewpoint", "unit": "celsius", "enabled": False},
    ],
    "options": [{"id": "offset", "type": "number", "label": "Offset", "default": 0}],
    "channel_options": [{"id": "gain", "type": "integer", "label": "Gain", "default": 1}],
}


class Probe(Input):
    calls = []
    fail_setup = False
    fail_measure = None
    block = None
    returns = None
    setup_takes = 0
    teardown_takes = 0

    def setup(self):
        Probe.calls.append("setup")
        time.sleep(Probe.setup_takes)
        if Probe.fail_setup:
            raise SetupError("No probe at 0x76")

    def measure(self):
        Probe.calls.append("measure")
        if Probe.block is not None:
            Probe.block.wait(10)
        if Probe.fail_measure is not None:
            raise Probe.fail_measure
        if Probe.returns is not None:
            return Probe.returns
        self.state["count"] = self.state.get("count", 0) + 1
        return {0: 212.0 + self.options.offset, 1: 55.0, 2: 10.0}

    def teardown(self):
        Probe.calls.append("teardown")
        time.sleep(Probe.teardown_takes)
'''

ASYNC_PROBE = '''
import asyncio

from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "async_probe",
    "name": "Async probe",
    "period": 0.05,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
}


class AsyncProbe(Input):
    calls = []
    delay = 0

    async def setup(self):
        AsyncProbe.calls.append("setup")

    async def measure(self):
        AsyncProbe.calls.append("measure")
        await asyncio.sleep(AsyncProbe.delay)
        return {0: 21.5}

    async def teardown(self):
        AsyncProbe.calls.append("teardown")
'''

LISTENER = '''
import time

from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "listener",
    "name": "Listener",
    "listens": True,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
}


class Listener(Input):
    calls = []
    give_up = False
    fail = None
    setup_takes = 0
    pause = 0.02

    def setup(self):
        Listener.calls.append("setup")
        time.sleep(Listener.setup_takes)

    def listen(self):
        Listener.calls.append("listen")
        if Listener.fail is not None:
            raise Listener.fail
        if Listener.give_up:
            return
        while not self.stopping:
            self.store({0: 20.0})
            self.sleep(Listener.pause)

    def teardown(self):
        Listener.calls.append("teardown")
'''

THERMOMETER = '''
from mycodo.module import Input

MODULE = {
    "kind": "input",
    "id": "thermometer",
    "name": "Thermometer",
    "interfaces": ["i2c"],
    "period": 0.05,
    "measurements": [{"channel": 0, "kind": "temperature", "unit": "celsius"}],
    "options": [
        {"id": "i2c", "type": "i2c", "addresses": ["0x48", "0x49"], "default": {"address": "0x48"}, "required": True},
    ],
}


class Thermometer(Input):
    calls = []

    def setup(self):
        self.sensor = self.bus.i2c()
        Thermometer.calls.append(f"setup on bus {self.sensor.bus}")

    def measure(self):
        raw = int.from_bytes(self.sensor.read_register(0x00, 2), "big", signed=True)
        return {0: raw / 256}
'''

RELAY = '''
from mycodo.module import Output

MODULE = {"kind": "output", "id": "relay", "name": "Relay", "channels": [{"channel": 0, "type": "on_off"}]}


class Relay(Output):
    def set(self, channel, state=None, amount=None, duration=None):
        pass
'''


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def no_device_threads_left():
    """Every test stops what it started: a device's thread that outlives its test would be taken
    for a call that never returned by the tests of leaving the daemon."""
    before = set(threading.enumerate())
    yield
    until = time.monotonic() + 5
    while time.monotonic() < until:
        left = [thread.name for thread in set(threading.enumerate()) - before if thread.name.startswith("module-")]
        if not left:
            return
        time.sleep(0.01)
    pytest.fail(f"Device threads were left running: {', '.join(left)}")


@pytest.fixture
def registry(write_module):
    """The test modules, each loaded fresh, so what a test sets on a module's class doesn't reach the next test."""
    registry = Registry()
    sources = (
        ("probe", PROBE),
        ("async_probe", ASYNC_PROBE),
        ("listener", LISTENER),
        ("thermometer", THERMOMETER),
        ("relay", RELAY),
    )
    for name, text in sources:
        registry.add_file(write_module(text, f"{name}.py"), "builtin")
    assert registry.problems == {}
    return registry


@pytest.fixture
def devices(database, registry, tmp_path):
    # Not the buses of the machine the tests run on
    return DeviceService(database, registry, sys=tmp_path / "sys")


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
async def daemon(database, registry, store, tmp_path):
    """A daemon that isn't started yet, writing to a store in memory. Stopped after the test."""
    daemon = Daemon(database, registry, store, pending_file=tmp_path / "pending.jsonl", write_interval=0.02)
    yield daemon
    if daemon.started_at is not None:
        await daemon.stop()
